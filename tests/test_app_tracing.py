import shutil
import unittest

from tests.test_common_egress import render
from tests.test_traefik_policy import parse_yaml_documents


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class AppTracingTest(unittest.TestCase):
    def pod(self, name, **kwargs):
        result = render(name, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = parse_yaml_documents(result.stdout)
        return next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]

    def test_trace_context_and_java_injection(self):
        for name in ("agent-docs", "agent-mailbox", "notion-blog", "scraping-platform", "sms", "deploy-api"):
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

    def test_does_not_instrument_sidecars_new_apps_or_proxy_exceptions(self):
        def add_sidecar(values):
            values["workload"]["containers"].append(
                {"name": "sidecar", "image": {"repository": "example", "tag": "1"}})
        for spec in (self.pod("new-app"), self.pod("sms", excluded={"sms": "test"}),
                     self.pod("sms", override=add_sidecar)):
            container = spec["containers"][-1]
            self.assertNotIn("OTEL_", str(container))
            self.assertNotIn("-javaagent", str(container))

    def test_app_cannot_override_trace_destination(self):
        def override(values):
            values["workload"]["containers"][0].setdefault("env", []).append(
                {"name": "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "value": "example"})
        result = render("deploy-api", override=override)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OTEL_ environment variables", result.stderr)
