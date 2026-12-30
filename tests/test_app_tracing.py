import importlib.util
import shutil
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.test_common_egress import render
from tests.test_traefik_policy import parse_yaml_documents, render_infrastructure


ROOT = Path(__file__).resolve().parents[1]
MONITORING = ROOT / "infrastructure/monitoring"


class TraceReceiverTest(unittest.TestCase):
    def setUp(self):
        # protobuf는 클러스터의 초기화 컨테이너만 제공하므로 이름 검사에 필요 없는 모듈은 대역으로 바꾼다.
        names = ("google.protobuf.message", "opentelemetry.proto.collector.trace.v1.trace_service_pb2")
        stubs = {name: types.ModuleType(name) for full in names
                 for name in (full[:i] for i in range(1, len(full) + 1) if full[i:i + 1] in (".", ""))}
        stubs[names[0]].DecodeError = ValueError
        stubs[names[1]].ExportTraceServiceRequest = None
        spec = importlib.util.spec_from_file_location("app_traces", MONITORING / "app_traces.py")
        self.traces = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, stubs), mock.patch.object(sys, "path", [str(MONITORING), *sys.path]):
            spec.loader.exec_module(self.traces)

    def test_any_app_is_accepted_by_name_format(self):
        for service, pod in (("sms", "sms-676697478c-jdmzp"), ("toss-trading", "toss-trading-5dd6c65f9d-lzs6j")):
            self.assertTrue(self.traces.from_app(service, pod))
        for service, pod in (("sms", "agent-docs-755b5cf47-967h7"), ("docs", "agent-docs-755b5cf47-967h7"),
                             ("SMS secret", "SMS secret-676697478c-jdmzp"), (".*", "sms-676697478c-jdmzp"),
                             ("sms", None), (None, "sms-676697478c-jdmzp"), (None, None)):
            self.assertFalse(self.traces.from_app(service, pod), (service, pod))

    def test_only_known_peers_are_recorded(self):
        for peer in ("api.github.com", "toss-trading-web.toss-trading.svc", "sms-web.sms.svc.cluster.local",
                     "blog.homelab.robinjoon.xyz"):
            self.assertTrue(self.traces.allowed_peer(peer), peer)
        for peer in ("example.com", "sms-web.other.svc", "a.b.homelab.robinjoon.xyz", "homelab.robinjoon.xyz.evil.test",
                     "token@blog.homelab.robinjoon.xyz", "", None, 443):
            self.assertFalse(self.traces.allowed_peer(peer), peer)

    @unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
    def test_receiver_accepts_every_workload_namespace(self):
        policy, = [d for d in render_infrastructure("monitoring")
                   if (d["kind"], d["metadata"]["name"]) == ("NetworkPolicy", "app-traces")]
        label = {"simple-k3s-harness.dev/workload": "true"}
        self.assertEqual(policy["spec"]["ingress"][0]["from"], [{"namespaceSelector": {"matchLabels": label}}])


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class AppTracingTest(unittest.TestCase):
    def pod(self, name, **kwargs):
        result = render(name, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = parse_yaml_documents(result.stdout)
        return next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]

    def test_trace_context_and_java_injection(self):
        for name in sorted(p.parent.name for p in (ROOT / "workloads").glob("*/values.json")):
            with self.subTest(name=name):
                spec = self.pod(name)
                app, = spec["containers"]
                env = {entry["name"]: entry.get("value") for entry in app["env"]}
                self.assertEqual(len(env), len(app["env"]))
                self.assertEqual(env["OTEL_SERVICE_NAME"], name)
                self.assertEqual(env["OTEL_RESOURCE_ATTRIBUTES"], "k8s.pod.name=$(OTEL_POD_NAME)")
                self.assertEqual(env["OTEL_TRACES_SAMPLER"], "always_on")
                self.assertEqual(env["OTEL_PROPAGATORS"], "tracecontext")
                self.assertEqual(env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"],
                                 "http://app-traces.monitoring.svc.cluster.local:4318/v1/traces")
                for signal in ("LOGS", "METRICS"):
                    self.assertEqual(env[f"OTEL_{signal}_EXPORTER"], "none")
                self.assertEqual(app["readinessProbe"]["tcpSocket"]["port"], "http")
                self.assertIn("-Dhttps.proxyHost=", env["JAVA_TOOL_OPTIONS"])
                self.assertIn("-Djavax.net.ssl.trustStore=", env["JAVA_TOOL_OPTIONS"])
                if name == "deploy-api":
                    self.assertNotIn("-javaagent", env["JAVA_TOOL_OPTIONS"])
                    self.assertEqual(len(spec["initContainers"]), 1)
                    continue
                trust, agent = spec["initContainers"]
                self.assertEqual(trust["name"], "platform-egress-trust")
                self.assertRegex(agent["image"], r"autoinstrumentation-java:2\.34\.0-2@sha256:[a-f0-9]{64}$")
                mount, = [m for m in app["volumeMounts"] if m["name"] == agent["name"]]
                self.assertTrue(mount["readOnly"])
                self.assertIn("-javaagent:" + mount["mountPath"] + "/javaagent.jar", env["JAVA_TOOL_OPTIONS"])

    def test_new_app_gets_tracing_and_readiness_by_default(self):
        def add_port(values):
            values["workload"]["containers"][0]["ports"] = [{"name": "http", "containerPort": 8080}]
        container, = self.pod("new-app", override=add_port)["containers"]
        self.assertIn("-javaagent", str(container["env"]))
        self.assertEqual(container["readinessProbe"], {"tcpSocket": {"port": "http"}, "periodSeconds": 3})
        self.assertNotIn("readinessProbe", self.pod("new-app")["containers"][0])

    def test_does_not_instrument_sidecars_excluded_apps_or_proxy_exceptions(self):
        def add_sidecar(values):
            values["workload"]["containers"].append(
                {"name": "sidecar", "image": {"repository": "example", "tag": "1"}})

        def exclude(values):
            values["platform"] = {"tracing": {"excludedApps": {"sms": "test"}}}
        proxy_exception = self.pod("sms", excluded={"sms": "test"})
        excluded = self.pod("sms", override=exclude)
        for spec in (proxy_exception, excluded, self.pod("sms", override=add_sidecar)):
            container = spec["containers"][-1]
            self.assertNotIn("OTEL_", str(container))
            self.assertNotIn("-javaagent", str(container))
        # 추적을 꺼도 준비 확인은 남는다.
        for spec in (proxy_exception, excluded):
            self.assertIn("readinessProbe", spec["containers"][0])
            self.assertNotIn("platform-java-agent", str(spec))

    def test_app_cannot_override_trace_destination(self):
        def override(values):
            values["workload"]["containers"][0].setdefault("env", []).append(
                {"name": "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "value": "example"})
        result = render("deploy-api", override=override)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OTEL_ environment variables", result.stderr)
