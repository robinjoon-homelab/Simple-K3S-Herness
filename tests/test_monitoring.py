import re
import shutil
import unittest
from pathlib import Path

from tests.test_traefik_policy import parse_yaml_documents


ROOT = Path(__file__).resolve().parents[1]
MONITORING = ROOT / "infrastructure/monitoring"
CONFIG = (MONITORING / "config.alloy").read_text()


class MonitoringTest(unittest.TestCase):
    def test_sensitive_lines_are_dropped(self):
        stage = CONFIG.split("stage.drop {", 1)[1].split("}", 1)[0]
        pattern = re.compile(re.search(r"expression\s*=\s*`([^`]+)`", stage)[1])
        for line in ("Authorization: Bearer dummy", "access_token=dummy",
                     "Cookie: sid=dummy", "SET-COOKIE: sid=dummy", "GET /?key=dummy"):
            self.assertRegex(line, pattern)
        self.assertNotRegex("GET /health 200", pattern)
        self.assertIn('values = ["namespace", "pod", "container", "service", "job"]', CONFIG)

    @unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
    def test_log_access_is_namespaced(self):
        resources = parse_yaml_documents((MONITORING / "alloy.yaml").read_text())
        role, = [r for r in resources if r["kind"] == "Role"]
        self.assertEqual(role["metadata"]["namespace"], "deploy-api")
        self.assertIn("pods/log", role["rules"][0]["resources"])
        for resource in resources:
            if resource["kind"] == "ClusterRole":
                for rule in resource["rules"]:
                    self.assertTrue(set(rule["resources"]) <= {"pods", "namespaces", "nodes/metrics"})
                    self.assertTrue(set(rule["verbs"]) <= {"list", "watch", "get"})
        self.assertIn("__meta_kubernetes_namespace_label_simple_k3s_harness_dev_workload", CONFIG)
        self.assertIn("deploy-api;deploy-api;app", CONFIG)
