import json
import sys
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from deploy_api.main import create_app, HttpGitHubClient, instrument

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infrastructure/monitoring"))
from app_traces import records, LABELS


class TracingTest(unittest.TestCase):
    def test_trace_chain_and_projection(self):
        sent = []
        def upstream(request):
            sent.append(request.headers["traceparent"])
            return httpx.Response(200, json={})

        exporter = InMemorySpanExporter()
        provider = TracerProvider(sampler=ALWAYS_ON, resource=Resource({
            "service.name": "deploy-api", "k8s.pod.name": "deploy-api-698b6bbd68-lxbf2",
        }))
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        http = httpx.Client(transport=httpx.MockTransport(upstream))
        app = create_app(HttpGitHubClient(http), "https://example.org")
        instrument(app, http, provider)
        parent = "00-" + "1" * 32 + "-" + "2" * 16 + "-00"
        with TestClient(app) as client:
            response = client.get("/v1/schema", headers={"traceparent": parent})
        self.assertEqual(response.status_code, 200)
        batch = encode_spans(exporter.get_finished_spans())
        child, server = records(batch.SerializeToString())
        self.assertEqual(server["TraceId"], "1" * 32)
        self.assertEqual(server["ParentSpanId"], "2" * 16)
        self.assertEqual(child["ParentSpanId"], server["SpanId"])
        self.assertEqual(child["Peer"], "raw.githubusercontent.com")
        self.assertEqual(sent, [f"00-{server['TraceId']}-{child['SpanId']}-01"])
        self.assertEqual(server["Operation"], "GET")
        self.assertEqual(server["HttpStatus"], 200)
        self.assertEqual(LABELS, {"job": "app-traces", "cluster": "k3s"})
        self.assertNotIn("/", json.dumps([server, child]))

        scope = batch.resource_spans[0].scope_spans[0]
        span = scope.spans[0]
        span.name = span.status.message = "private-marker"
        span.events.add(name="private-marker")
        span.start_time_unix_nano = 1700000000123456789
        span.end_time_unix_nano = span.start_time_unix_nano + 3210000
        for key in ("url.full", "http.request.header", "db.statement", "db.query.text", "db.collection.name",
                    "server.address", "http.request.method", "db.operation.name"):
            span.attributes.add(key=key).value.string_value = "private-marker"
        row = next(records(batch.SerializeToString()))
        self.assertNotIn("private-marker", json.dumps(row))
        self.assertEqual(row["DbOperation"], "DB")
        span.attributes[-1].value.string_value = "SELECT"
        row = next(records(batch.SerializeToString()))
        self.assertEqual(row["DbOperation"], "SELECT")
        self.assertEqual(row["StartedAt"], "2023-11-14T22:13:20.123456789Z")
        self.assertEqual(row["DurationMs"], 3.21)
        self.assertAlmostEqual(row["StartMs"], 1700000000123.4568, places=3)
        span.trace_id = b""
        self.assertEqual(len(list(records(batch.SerializeToString()))), 1)
