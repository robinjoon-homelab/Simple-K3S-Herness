import shutil
import unittest

from tests.test_common_egress import render
from tests.test_traefik_policy import parse_yaml_documents


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class MetricsNetworkPolicyTest(unittest.TestCase):
    def test_only_alloy_can_scrape_the_blog(self):
        result = render("notion-blog")
        self.assertEqual(result.returncode, 0, result.stderr)
        resources = parse_yaml_documents(result.stdout)
        policies = {r["metadata"]["name"]: r["spec"] for r in resources if r["kind"] == "NetworkPolicy"}
        self.assertEqual(policies["platform-egress"]["policyTypes"], ["Egress"])
        metrics = policies["platform-metrics"]
        self.assertEqual(metrics["policyTypes"], ["Ingress"])
        self.assertEqual(metrics["podSelector"]["matchLabels"], {"app.kubernetes.io/name": "notion-blog"})
        other, restricted = metrics["ingress"]
        self.assertEqual(other, {"ports": [
            {"protocol": "TCP", "port": 1, "endPort": 9090},
            {"protocol": "TCP", "port": 9092, "endPort": 65535},
            {"protocol": "UDP"}, {"protocol": "SCTP"},
        ]})
        self.assertEqual(restricted, {
            "from": [{
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}},
                "podSelector": {"matchLabels": {"app": "alloy"}},
            }],
            "ports": [{"protocol": "TCP", "port": 9091}],
        })
        for resource in resources:
            if resource["kind"] in ("Service", "Ingress"):
                self.assertNotIn("9091", str(resource["spec"]))
                self.assertNotIn("metrics", str(resource["spec"]))

    def test_no_policy_without_metrics_and_valid_port_boundaries(self):
        for port in (None, 1, 65535):
            with self.subTest(port=port):
                def configure(values):
                    if port:
                        values["workload"]["containers"][0]["ports"] = [
                            {"name": "metrics", "containerPort": port}
                        ]
                result = render("sample", override=configure)
                self.assertEqual(result.returncode, 0, result.stderr)
                policies = [r for r in parse_yaml_documents(result.stdout)
                            if r["metadata"]["name"] == "platform-metrics"]
                if port is None:
                    self.assertFalse(policies)
                    continue
                other, restricted = policies[0]["spec"]["ingress"]
                self.assertEqual(restricted["ports"][0]["port"], port)
                ranges = [(p["port"], p["endPort"]) for p in other["ports"] if p["protocol"] == "TCP"]
                self.assertEqual(ranges, [(2, 65535)] if port == 1 else [(1, 65534)])
