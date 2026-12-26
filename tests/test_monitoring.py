import re
import shutil
import unittest
from pathlib import Path

from tests.test_common_egress import render
from tests.test_traefik_policy import parse_yaml_documents


ROOT = Path(__file__).resolve().parents[1]
MONITORING = ROOT / "infrastructure/monitoring"
CONFIG = (MONITORING / "config.alloy").read_text()


class MonitoringTest(unittest.TestCase):
    def test_kubelet_filter_preserves_cadvisor_and_scrape_health(self):
        rules = CONFIG.split('prometheus.relabel "kubelet" {', 1)[1]
        pattern = re.compile(re.search(r'regex\s*=\s*"([^"]+)"', rules)[1])
        for name in ("kubelet;up", "kubelet;scrape_samples_scraped",
                     "kubelet;kubelet_volume_stats_available_bytes",
                     "cadvisor;container_cpu_usage_seconds_total",
                     "cadvisor;container_memory_working_set_bytes", "cadvisor;up"):
            self.assertIsNotNone(pattern.fullmatch(name))
        for name in ("kubelet;apiserver_request_duration_seconds_bucket",
                     "kubelet;etcd_request_duration_seconds_bucket"):
            self.assertIsNone(pattern.fullmatch(name))

    def test_sensitive_lines_are_dropped(self):
        stage = CONFIG.split("stage.drop {", 1)[1].split("drop_counter_reason", 1)[0]
        pattern = re.compile(re.search(r"expression\s*=\s*`([^`]+)`", stage)[1])
        for line in ("Authorization: Bearer dummy", "access_token=dummy",
                     "Cookie: sid=dummy", "SET-COOKIE: sid=dummy", "GET /?key=dummy",
                     "X-Private: dummy", "headers={}", "password=dummy"):
            self.assertRegex(line, pattern)
        self.assertNotRegex("GET /health 200", pattern)
        self.assertIn('values = ["namespace", "pod", "container", "service", "job", "kind"]', CONFIG)

    @unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
    def test_log_access_is_namespaced(self):
        resources = parse_yaml_documents((MONITORING / "alloy.yaml").read_text())
        roles = {r["metadata"]["name"]: r["rules"] for r in resources if r["kind"] == "ClusterRole"}
        self.assertEqual(roles["monitoring-log-reader"], [
            {"apiGroups": [""], "resources": ["pods", "pods/log"], "verbs": ["get"]}
        ])
        for resource in resources:
            if resource["kind"] == "ClusterRoleBinding":
                self.assertNotEqual(resource["roleRef"]["name"], "monitoring-log-reader")
        for rule in roles["monitoring-alloy"]:
            self.assertTrue(set(rule["resources"]) <= {"pods", "namespaces", "nodes/metrics"})
            self.assertTrue(set(rule["verbs"]) <= {"list", "watch", "get"})
        for app in ["deploy-api", "new-app"]:
            result = render(app)
            self.assertEqual(result.returncode, 0, result.stderr)
            binding, = [r for r in parse_yaml_documents(result.stdout) if r["kind"] == "RoleBinding"]
            self.assertEqual(binding["metadata"]["namespace"], app)
            self.assertEqual(binding["roleRef"]["name"], "monitoring-log-reader")
            self.assertEqual(binding["subjects"], [
                {"kind": "ServiceAccount", "name": "alloy", "namespace": "monitoring"}
            ])
        self.assertIn("__meta_kubernetes_namespace_label_simple_k3s_harness_dev_workload", CONFIG)
        self.assertIn("storage-system|central-egress|egress-proxy-canary", CONFIG)
        self.assertIn('"keepequal"', CONFIG)

    @unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
    def test_infra_readers_are_namespaced_and_select_one_port(self):
        resources = parse_yaml_documents((MONITORING / "alloy.yaml").read_text())
        bindings = [r for r in resources if r["kind"] == "RoleBinding"]
        self.assertCountEqual([r["metadata"]["namespace"] for r in bindings],
                              ["central-egress", "kube-system", "argocd", "database-system"])
        for r in bindings:
            self.assertEqual(r["roleRef"]["name"], "monitoring-log-reader")
            self.assertEqual(r["subjects"], [
                {"kind": "ServiceAccount", "name": "alloy", "namespace": "monitoring"}
            ])
        infra = CONFIG.split('discovery.relabel "infra_logs"', 1)[1]
        self.assertIn('central-egress;egress-proxy;gateway;connect;ReplicaSet|'
                      'kube-system;traefik;traefik;metrics;ReplicaSet', infra)
        self.assertIn("forward_to = [loki.process.infra.receiver]", infra)
        self.assertIn('values = ["namespace", "pod", "container", "service", "job", "kind"]', infra)
        self.assertRegex(infra, r'peer\s*=\s*"ClientAddr"')
        self.assertNotRegex(infra, r'peer\s*=\s*"ClientHost"')
        self.assertIn('source = "record"', infra)
        self.assertRegex(infra, r'older_than\s*=\s*"167h59m"')

    @unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
    def test_journal_is_read_only_and_db_labels_are_limited(self):
        resources = parse_yaml_documents((MONITORING / "alloy.yaml").read_text())
        deployment, = [r for r in resources if r["kind"] == "Deployment"]
        spec = deployment["spec"]["template"]["spec"]
        self.assertEqual(spec["securityContext"]["runAsUser"], 65534)
        self.assertEqual(spec["securityContext"]["supplementalGroups"], [999])
        self.assertEqual([v["hostPath"] for v in spec["volumes"] if "hostPath" in v],
                         [{"path": "/var/log/journal", "type": "Directory"}])
        journal, = [m for m in spec["containers"][0]["volumeMounts"] if m["name"] == "journal"]
        self.assertTrue(journal["readOnly"])
        self.assertEqual(journal["recursiveReadOnly"], "Enabled")
        self.assertIn('"__journal__comm"', CONFIG)
        self.assertIn('"sshd(-session|-auth)?|sudo"', CONFIG)
        self.assertIn("loki.relabel.node_auth.rules", CONFIG)
        self.assertIn("record_kind>access|security|audit|general", CONFIG)
        self.assertIn('"up|cnpg_backends_(waiting_)?total"', CONFIG)
        self.assertIn('"__name__|job|instance|datname|state|series|namespace|pod|container|service"', CONFIG)
