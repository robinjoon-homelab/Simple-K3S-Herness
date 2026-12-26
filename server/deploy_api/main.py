import os

import httpx

from .app import create_app
from .github import HttpGitHubClient


def instrument(app, http, provider):
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.propagate import set_global_textmap
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    set_global_textmap(TraceContextTextMapPropagator())
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, exclude_spans=["receive", "send"])
    HTTPXClientInstrumentor.instrument_client(
        http, tracer_provider=provider,
        request_hook=lambda span, request: span.set_attribute("server.address", request.url.host),
    )


http = httpx.Client(timeout=10.0)
app = create_app(HttpGitHubClient(http), os.environ.get("DEPLOY_API_BASE_URL", "https://deploy.homelab.robinjoon.xyz"))
if os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    provider = TracerProvider(sampler=ALWAYS_ON)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=4)))
    instrument(app, http, provider)
