import contextlib
import copy
import hashlib
import hmac
import http.client
import io
import json
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.test_traefik_policy import parse_yaml_documents, render_infrastructure

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "infrastructure/ip-block"
sys.path[:0] = [str(SOURCE), str(ROOT / "tools")]
import blocklist
import ip_block
import receiver

NOW = datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc)
# 문서용 대역은 is_global이 거짓이라 차단 대상으로 쓸 수 없다.
ATTACKER, OTHER, HOME_IP = "93.123.109.20", "93.123.109.21", "93.123.109.50"
PATH_RULE, AUTH_RULE = receiver.RULES
ALERTS = {rule["uid"]: rule for group in json.loads((ROOT / "grafana/alert-groups.json").read_text())
          for rule in group["rules"]}
KEY = b"k" * 40


class FakeStore:
    """resourceVersion을 비교하는 API 서버 대역."""

    def __init__(self):
        self.obj, self.writes, self.race, self.fixed_ips, self.middleware = None, 0, [], [], True

    def read(self):
        return copy.deepcopy(self.obj)

    def write(self, obj):
        if self.race:
            self.race.pop()(self)
        current = self.obj and self.obj["metadata"]["resourceVersion"]
        if obj["metadata"].get("resourceVersion") != current:
            raise blocklist.Conflict
        self.obj = copy.deepcopy(obj)
        self.obj["metadata"]["resourceVersion"] = str(int(current or 0) + 1)
        self.writes += 1

    def fixed(self):
        return self.fixed_ips

    def denies(self):
        return self.middleware

    @property
    def state(self):
        return blocklist.load(self.obj)

    @property
    def blocked(self):
        return sorted(self.state["blocks"])


def answers(*ips):
    return lambda *args, **kwargs: [(0, 0, 0, "", (ip, 443)) for ip in ips]


def unreachable(*args, **kwargs):
    raise socket.gaierror


def alert(ip=ATTACKER, count=3, status="firing", name=PATH_RULE):
    return {"status": status, "labels": {"alertname": name, "ClientHost": ip}, "values": {"A": count, "B": 1}}


class IpBlockTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.home = receiver.Home(answers(HOME_IP))
        output = contextlib.redirect_stdout(io.StringIO())
        self.output = output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def send(self, *alerts, now=NOW):
        return receiver.handle({"alerts": list(alerts)}, self.store, self.home, now)

    def cli(self, *args):
        """(종료 코드, 출력)을 돌려준다."""
        out, code = io.StringIO(), 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                ip_block.main(list(args), self.store)
            except SystemExit as error:
                code = error.code
        return code, out.getvalue()


class BlockTest(IpBlockTest):
    def test_blocks_each_suspect_for_seven_days(self):
        self.assertEqual(self.send(alert(count=5), alert("2a01:4f8::1")),
                         [("blocked", ATTACKER), ("blocked", "2a01:4f8::1")])
        self.assertEqual(self.store.state["blocks"][ATTACKER], {
            "reason": "의심 경로 5건/10분", "at": "2026-12-27T09:00:00Z", "until": "2027-01-03T09:00:00Z",
        })
        route, = self.store.obj["spec"]["routes"]
        self.assertEqual(route["match"], "ClientIP(`2a01:4f8::1`) || ClientIP(`93.123.109.20`)")
        self.assertEqual(route["middlewares"], [{"name": "deny-all"}])

    def test_never_blocks_protected_addresses(self):
        for ip in ("192.168.0.10", "10.42.0.7", "10.43.0.1", "172.16.3.4", "127.0.0.1", "169.254.1.1",
                   "100.64.0.1", "100.127.255.254", "0.0.0.0", "224.0.0.1", "255.255.255.255", HOME_IP,
                   "::1", "fe80::1", "fd00::1", "ff02::1", "::ffff:192.168.0.10", f"::ffff:{HOME_IP}"):
            with self.subTest(ip=ip):
                self.assertEqual([event for event, _ in self.send(alert(ip))], ["protected"])
        self.assertEqual(self.store.blocked, [])

    def test_home_ipv6_prefix_is_protected(self):
        self.home = receiver.Home(answers("2a01:4f8:1:2::5"))
        self.assertEqual(self.send(alert("2a01:4f8:1:2:ffff::9"), alert("2a01:4f8:1:3::9")),
                         [("protected", "2a01:4f8:1:2:ffff::9"), ("blocked", "2a01:4f8:1:3::9")])

    def test_mapped_ipv4_is_stored_as_ipv4(self):
        self.send(alert(f"::ffff:{ATTACKER}"))
        self.assertEqual(self.store.blocked, [ATTACKER])

    def test_home_lookup_failure_uses_last_value_or_blocks_nothing(self):
        for resolve in (unreachable, answers("192.168.0.195")):
            with self.subTest(resolve=resolve):
                self.home = receiver.Home(resolve)
                self.assertEqual(self.send(alert()), [("home_unknown", ATTACKER)])
        self.home = receiver.Home(answers(HOME_IP))
        self.home.refresh()
        self.home.resolve = unreachable
        self.assertEqual(self.send(alert(HOME_IP), alert()), [("protected", HOME_IP), ("blocked", ATTACKER)])

    def test_releases_address_that_became_home(self):
        self.send(alert(), alert(OTHER))
        self.home.resolve = answers(ATTACKER)
        receiver.reconcile(self.store, self.home, NOW)
        self.assertEqual(self.store.blocked, [OTHER])

    def test_limit_stops_new_blocks_and_logs(self):
        for i in range(blocklist.MAX_BLOCKS):
            self.send(alert(f"93.123.{i // 200}.{i % 200 + 1}"))
        self.assertEqual(self.send(alert("93.124.0.1")), [("limit_reached", "93.124.0.1")])
        self.assertEqual(len(self.store.blocked), blocklist.MAX_BLOCKS)
        self.assertIn('{"event": "limit_reached", "ip": "93.124.0.1"}', self.output.getvalue())
        # 기한이 지난 항목은 상한을 세기 전에 뺀다.
        self.assertIn(("blocked", "93.124.0.1"), self.send(alert("93.124.0.1"), now=NOW + timedelta(days=8)))

    def test_repeated_alert_keeps_the_original_expiry_without_writing(self):
        self.send(alert())
        before = self.store.state
        self.assertEqual(self.send(alert(count=9), now=NOW + timedelta(hours=1)), [("already_blocked", ATTACKER)])
        self.assertEqual((self.store.state, self.store.writes), (before, 1))

    def test_block_expires(self):
        self.send(alert())
        receiver.reconcile(self.store, self.home, NOW + timedelta(days=7, seconds=-1))
        self.assertEqual(self.store.blocked, [ATTACKER])
        receiver.reconcile(self.store, self.home, NOW + timedelta(days=7))
        self.assertEqual(self.store.blocked, [])
        self.assertEqual(self.store.obj["spec"]["routes"], [])

    def test_ignores_alerts_that_do_not_prove_the_threshold(self):
        broken = alert()
        broken["values"] = None
        # 조회 오류 경보는 원래 규칙의 ClientHost 라벨을 달고 올 수 있다.
        self.assertEqual(self.send(alert(status="resolved"), alert(name="DatasourceError"), alert(count=2),
                                   broken, alert("93.123.109.0/24"), alert("fe80::1%eth0"), alert("")), [])
        self.assertIsNone(self.store.obj)

    def test_each_rule_has_its_own_threshold_and_reason(self):
        self.assertEqual(self.send(alert(count=19, name=AUTH_RULE)), [])
        self.assertEqual(self.send(alert(HOME_IP, count=50, name=AUTH_RULE), alert(count=20, name=AUTH_RULE)),
                         [("protected", HOME_IP), ("blocked", ATTACKER)])
        self.assertEqual(self.store.state["blocks"][ATTACKER]["reason"], "인증 실패 20건/10분")
        self.assertEqual(self.send(alert()), [("already_blocked", ATTACKER)])

    def test_concurrent_change_is_reapplied_to_the_new_list(self):
        self.send(alert(OTHER))
        self.store.race = [lambda store: ip_block.main(["unblock", OTHER], store)]
        self.send(alert())
        self.assertEqual(self.store.blocked, [ATTACKER])
        self.assertEqual(list(self.store.state["exempt"]), [OTHER])

    def test_concurrent_creation_and_endless_conflict(self):
        self.store.race = [lambda store: self.send(alert(OTHER))]
        self.send(alert())
        self.assertEqual(self.store.blocked, [ATTACKER, OTHER])
        with mock.patch.object(self.store, "write", side_effect=blocklist.Conflict) as write, \
                mock.patch.object(blocklist.time, "sleep"):
            with self.assertRaises(blocklist.Conflict):
                self.send(alert("93.123.109.22"))
        self.assertEqual(write.call_count, 5)

    def test_unreadable_list_is_never_overwritten(self):
        self.send(alert())
        for value in ("{", "[]", '{"blocks":{}}', '{"blocks":{"x`) || Host(`a":{}},"exempt":{}}'):
            self.store.obj["metadata"]["annotations"][blocklist.ANNOTATION] = value
            with self.subTest(value=value), self.assertRaises(blocklist.StateError):
                self.send(alert(OTHER))
        self.assertEqual(self.store.writes, 1)

    def test_reconcile_repairs_routes_and_reports_missing_middleware(self):
        self.send(alert())
        self.store.obj["spec"]["routes"] = []
        self.store.middleware = False
        receiver.reconcile(self.store, self.home, NOW)
        self.assertEqual(len(self.store.obj["spec"]["routes"]), 1)
        self.assertIn("middleware_missing", self.output.getvalue())


class CliTest(IpBlockTest):
    def test_unblock_survives_alerts_until_the_exemption_ends(self):
        now = datetime.now(timezone.utc)
        self.send(alert(), now=now)
        code, output = self.cli("unblock", ATTACKER)
        self.assertEqual(code, 0)
        self.assertIn("자동 차단 목록에서 뺐습니다. 24시간 동안", output)
        self.assertEqual(self.store.obj["spec"]["routes"], [])
        self.assertEqual(self.send(alert(), now=now + timedelta(hours=23)), [("exempt", ATTACKER)])
        self.assertEqual(self.send(alert(), now=now + timedelta(hours=25)),
                         [("exemption_expired", ATTACKER), ("blocked", ATTACKER)])

    def test_permanent_exemption_and_cancel(self):
        self.cli("unblock", ATTACKER, "--forever")
        self.assertEqual(self.send(alert(), now=NOW + timedelta(days=4000)), [("exempt", ATTACKER)])
        self.assertIn("계속", self.cli("list")[1])
        self.assertIn("제외를 취소했습니다", self.cli("unexempt", ATTACKER)[1])
        self.assertEqual(self.send(alert()), [("blocked", ATTACKER)])
        self.assertIn("제외 목록에 없습니다", self.cli("unexempt", ATTACKER)[1])

    def test_list_separates_fixed_and_automatic_blocks(self):
        self.store.fixed_ips = ["93.123.109.10"]
        self.assertIn("없음", self.cli("list")[1])
        self.send(alert(), now=datetime.now(timezone.utc))
        self.cli("unblock", OTHER, "--hours", "3")
        code, output = self.cli("list")
        self.assertEqual(code, 0)
        self.assertRegex(output, r"93\.123\.109\.10 +고정\(Git\)")
        self.assertRegex(output, r"93\.123\.109\.20 +자동 +의심 경로 3건/10분 +20\d\d-.+ 20\d\d-")
        self.assertRegex(output.split("자동 차단 제외")[1], r"93\.123\.109\.21 +20\d\d-")
        self.store.middleware = False
        code, output = self.cli("list")
        self.assertEqual(code, 1)
        self.assertIn("자동 차단이 적용되지 않습니다", output)

    def test_fixed_block_is_not_reported_as_released(self):
        self.store.fixed_ips = ["93.123.109.10"]
        code, output = self.cli("unblock", "93.123.109.10")
        self.assertEqual(code, 1)
        self.assertIn("아직 막혀 있습니다", output)
        self.assertIn("PR", output)
        self.assertIsNone(self.store.obj)
        # 자동 목록에도 있으면 그쪽만 정리하고 아직 막혀 있다고 알린다.
        self.send(alert("93.123.109.10"), now=datetime.now(timezone.utc))
        code, output = self.cli("unblock", "93.123.109.10")
        self.assertEqual((code, self.store.blocked), (1, []))
        self.assertIn("아직 막혀 있습니다", output)

    def test_rejects_ranges_and_bad_durations(self):
        for args in (("unblock", "93.123.109.0/24"), ("unblock", "x"), ("unblock", ATTACKER, "--hours", "0"),
                     ("unblock", ATTACKER, "--hours", "1", "--forever")):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args)[0], 2)
        self.assertIsNone(self.store.obj)

    def test_kubectl_store_reads_fixed_routes_and_detects_conflicts(self):
        store, calls = ip_block.KubectlStore("test"), []

        def run(command, input, **kwargs):
            calls.append(command)
            if "replace" in command:
                return mock.Mock(returncode=1, stderr="Error from server (Conflict): modified", stdout="")
            return mock.Mock(returncode=0, stderr="", stdout=json.dumps({"spec": {"routes": [
                {"match": "ClientIP(`93.123.109.10`) || ClientIP(`255.255.255.255`)"}]}}))

        with mock.patch("subprocess.run", side_effect=run):
            self.assertEqual(store.fixed(), ["93.123.109.10"])
            with self.assertRaises(blocklist.Conflict):
                store.write({"metadata": {"resourceVersion": "1"}})
        self.assertTrue(all(c[:3] == ["kubectl", "--context", "test"] for c in calls))
        self.assertIn("kube-system", calls[0])


class ServerTest(IpBlockTest):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.key_file = Path(directory.name) / "key"
        self.key_file.write_bytes(KEY + b"\n")
        patch = mock.patch.object(receiver, "KEY_FILE", self.key_file)
        patch.start()
        self.addCleanup(patch.stop)

    def serve(self, handler):
        server = receiver.Server(("127.0.0.1", 0), handler, self.store, self.home)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address


class WebhookTest(ServerTest):
    def setUp(self):
        super().setUp()
        self.address = self.serve(receiver.Receiver)

    def request(self, method="POST", path=receiver.PATH, body=None, key=KEY, age=0, headers=None):
        body = json.dumps({"alerts": [alert()]}).encode() if body is None else body
        stamp = str(int(time.time()) - age)
        signature = hmac.new(key, stamp.encode() + b":" + body, hashlib.sha256).hexdigest()
        conn = http.client.HTTPConnection(*self.address, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, body, {
            receiver.TIMESTAMP_HEADER: stamp, receiver.SIGNATURE_HEADER: signature, **(headers or {})})
        reply = conn.getresponse()
        return reply.status, reply.read()

    def test_signed_alert_blocks(self):
        self.assertEqual(self.request(), (204, b""))
        self.assertEqual(self.store.blocked, [ATTACKER])

    def test_rejects_bad_signature_and_stale_or_missing_time(self):
        for case in ({"key": b"x" * 40}, {"age": 301}, {"age": -400},
                     {"headers": {receiver.TIMESTAMP_HEADER: ""}}, {"headers": {receiver.TIMESTAMP_HEADER: "x"}},
                     {"headers": {receiver.SIGNATURE_HEADER: ""}}, {"headers": {receiver.SIGNATURE_HEADER: "é"}}):
            with self.subTest(case=case):
                self.assertEqual(self.request(**case)[0], 401)
        self.assertIsNone(self.store.obj)

    def test_unusable_key_never_verifies(self):
        for key in (b"", b"short"):
            self.key_file.write_bytes(key)
            self.assertEqual(self.request(key=key)[0], 503)
        self.key_file.unlink()
        self.assertEqual(self.request(key=b"")[0], 503)
        self.assertIsNone(self.store.obj)

    def test_rejects_malformed_and_oversized_bodies(self):
        for body in (b"{", b"[]", b"{}", b'{"alerts":[1]}'):
            with self.subTest(body=body):
                self.assertEqual(self.request(body=body)[0], 400)
        self.assertEqual(self.request(body=b"", headers={"Content-Length": str(receiver.MAX_BODY + 1)})[0], 413)

    def test_failed_update_asks_grafana_to_retry(self):
        with mock.patch.object(self.store, "read", side_effect=OSError):
            self.assertEqual(self.request()[0], 503)

    def test_port_cannot_list_or_release_blocks(self):
        self.request()
        before = self.store.state
        body = json.dumps({"ip": ATTACKER, "alerts": [alert(status="resolved")]}).encode()
        for method in ("GET", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS"):
            with self.subTest(method=method):
                self.assertEqual(self.request(method, body=body)[0], 501)
        for path in ("/", "/list", "/metrics", "/unblock", "/exempt", f"/grafana/{ATTACKER}", "/grafana?unblock=1"):
            with self.subTest(path=path):
                status, reply = self.request(path=path, body=body)
                self.assertEqual(status, 404)
                self.assertNotIn(ATTACKER.encode(), reply)
        self.assertEqual(self.request(body=body), (204, b""))
        self.assertEqual(self.store.state, before)
        # 수신 서비스 코드는 해제 함수를 부르지 않는다.
        self.assertNotRegex((SOURCE / "receiver.py").read_text(), r"unblock|exempt\b")


class MetricsTest(ServerTest):
    def setUp(self):
        super().setUp()
        self.address = self.serve(receiver.Metrics)
        receiver.reconcile(self.store, self.home, NOW)

    def scrape(self, method="GET", path="/metrics", body=None):
        conn = http.client.HTTPConnection(*self.address, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, body)
        reply = conn.getresponse()
        return reply.status, reply.read().decode()

    def samples(self):
        status, text = self.scrape()
        self.assertEqual(status, 200)
        return [line for line in text.splitlines() if not line.startswith("#")]

    def test_reports_only_addresses_that_are_really_blocked(self):
        self.assertEqual(self.samples(), [])
        self.cli("unblock", OTHER)
        self.send(alert(count=5), alert(OTHER), alert(HOME_IP), alert("192.168.0.10"))
        expected = ['ip_block_blocked_timestamp_seconds{ip="93.123.109.20",reason="의심 경로 5건/10분",'
                    'until="2027-01-03 18:00 KST"} 1798362000']
        self.assertEqual(self.samples(), expected)
        # 같은 IP의 경보가 다시 와도 시각과 라벨이 그대로라 새 알림이 되지 않는다.
        self.send(alert(count=9), now=NOW + timedelta(hours=1))
        self.assertEqual(self.samples(), expected)

    def test_address_over_the_limit_is_not_reported(self):
        with mock.patch.object(blocklist, "MAX_BLOCKS", 1):
            self.assertEqual([event for event, _ in self.send(alert(), alert(OTHER))], ["blocked", "limit_reached"])
        self.assertEqual(len(self.samples()), 1)

    def test_release_and_expiry_remove_the_address(self):
        self.send(alert(), alert(OTHER), now=datetime.now(timezone.utc))
        self.cli("unblock", ATTACKER)
        line, = self.samples()
        self.assertIn(OTHER, line)
        receiver.reconcile(self.store, self.home, datetime.now(timezone.utc) + timedelta(days=8))
        self.assertEqual(self.samples(), [])

    def test_scrape_fails_when_blocking_does_not_work(self):
        self.send(alert())
        self.store.middleware = False
        self.assertEqual(self.scrape()[0], 503)
        self.store.middleware = True
        self.key_file.write_bytes(b"short")
        self.assertEqual(self.scrape()[0], 503)
        receiver.reconcile(self.store, self.home, NOW)
        self.assertIn("key_unusable", self.output.getvalue())
        self.key_file.write_bytes(KEY)
        with mock.patch.object(self.store, "read", side_effect=OSError):
            self.assertEqual(self.scrape()[0], 503)
        with mock.patch.object(self.home, "networks", None):
            self.assertEqual(self.scrape()[0], 503)
        routes, self.store.obj["spec"]["routes"] = self.store.obj["spec"]["routes"], []
        self.assertEqual(self.scrape()[0], 503)
        self.store.obj["spec"]["routes"] = routes
        self.assertEqual(len(self.samples()), 1)
        self.store.obj["metadata"]["annotations"][blocklist.ANNOTATION] = "{"
        self.assertEqual(self.scrape()[0], 503)

    def test_metrics_port_is_read_only(self):
        self.send(alert())
        before = self.store.state
        body = json.dumps({"alerts": [alert(OTHER)]})
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                self.assertEqual(self.scrape(method, body=body)[0], 501)
        for path in ("/", receiver.PATH, "/unblock", "/metrics/x"):
            self.assertEqual(self.scrape(path=path)[0], 404)
        self.assertEqual(self.store.state, before)

    def test_label_values_are_escaped(self):
        self.assertEqual(receiver.escape('a"b\\c\nd'), 'a\\"b\\\\c\\nd')


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class ManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        docs = render_infrastructure("ip-block")
        cls.docs = {doc["kind"]: doc for doc in docs if doc["metadata"]["name"] != "ip-block-metrics"}
        cls.metrics, = [doc for doc in docs if doc["metadata"]["name"] == "ip-block-metrics"]
        cls.count = len(docs)
        cls.application, = parse_yaml_documents((ROOT / "argocd/managed/apps/ip-block.yaml").read_text())

    def test_not_published_and_list_is_left_to_the_service(self):
        # Ingress와 IngressRoute를 여기에 두지 않는다. 공개 입구에도, self-heal 대상에도 없어야 한다.
        self.assertEqual(self.count, len(self.docs) + 1)
        self.assertEqual(set(self.docs), {"Middleware", "ServiceAccount", "Role", "RoleBinding", "Service",
                                          "NetworkPolicy", "ConfigMap", "Deployment"})
        for doc in self.docs.values():
            self.assertEqual(doc["metadata"]["namespace"], blocklist.NAMESPACE)
        self.assertEqual(self.application["spec"]["source"]["path"], "infrastructure/ip-block")
        self.assertEqual(self.application["spec"]["destination"]["namespace"], blocklist.NAMESPACE)

    def test_middleware_always_rejects_and_outlives_pruning(self):
        middleware = self.docs["Middleware"]
        self.assertEqual(middleware["metadata"]["name"], blocklist.MIDDLEWARE)
        self.assertEqual(middleware["spec"], {"ipAllowList": {
            "sourceRange": ["255.255.255.255/32"], "rejectStatusCode": 403}})
        self.assertEqual(middleware["metadata"]["annotations"]["argocd.argoproj.io/sync-options"],
                         "Prune=false,Delete=false")

    def test_only_the_nas_reaches_the_webhook_and_only_alloy_reaches_the_metrics(self):
        service, policy = self.docs["Service"]["spec"], self.docs["NetworkPolicy"]["spec"]
        self.assertEqual(service["externalTrafficPolicy"], "Local")
        self.assertEqual([p["nodePort"] for p in service["ports"]], [30922])
        self.assertEqual(policy["podSelector"], {})
        self.assertEqual(policy["ingress"], [
            {"from": [{"ipBlock": {"cidr": "192.168.0.222/32"}}], "ports": [{"protocol": "TCP", "port": 8080}]},
            {"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}},
                       "podSelector": {"matchLabels": {"app": "alloy"}}}],
             "ports": [{"protocol": "TCP", "port": 9090}]},
        ])
        # 메트릭 서비스는 ClusterIP라 노드 포트가 생기지 않는다.
        self.assertEqual(self.metrics["spec"], {"selector": {"app": "ip-block"}, "ports": [
            {"name": "metrics", "port": 9090, "targetPort": "metrics"}]})
        config = (ROOT / "infrastructure/monitoring/config.alloy").read_text()
        self.assertIn('[{"__address__" = "ip-block-metrics.ip-block.svc:9090"}]', config)
        self.assertEqual([[p["port"] for p in rule["ports"]] for rule in policy["egress"]], [[53, 53], [6443]])

    def test_role_is_limited_to_its_own_objects(self):
        role = self.docs["Role"]
        self.assertEqual([(r["resources"], r.get("resourceNames"), r["verbs"]) for r in role["rules"]], [
            (["ingressroutes"], [blocklist.NAME], ["get", "update"]),
            (["ingressroutes"], None, ["create"]),
            (["middlewares"], [blocklist.MIDDLEWARE], ["get"]),
        ])
        self.assertEqual(self.docs["RoleBinding"]["roleRef"]["kind"], "Role")

    def test_pod_only_references_the_signing_key(self):
        spec = self.docs["Deployment"]["spec"]["template"]["spec"]
        volume, = [v for v in spec["volumes"] if "secret" in v]
        self.assertEqual(volume["secret"], {"secretName": "grafana-webhook", "items": [
            {"key": "hmac-secret", "path": receiver.KEY_FILE.name}]})
        mounts = {m["name"]: m["mountPath"] for m in spec["containers"][0]["volumeMounts"]}
        self.assertEqual(mounts[volume["name"]], str(receiver.KEY_FILE.parent))


class AlertRuleTest(unittest.TestCase):
    def parts(self, uid):
        query, threshold = (item["model"] for item in ALERTS[uid]["data"])
        self.assertEqual((query["refId"], query["instant"]), ("A", True))
        return query["expr"], threshold["conditions"][0]["evaluator"]

    def test_block_rules_match_what_the_receiver_expects(self):
        self.assertEqual({ALERTS[uid]["title"] for uid in ("hl-ip-block", "hl-auth-burst")}, set(receiver.RULES))
        for uid in ("hl-ip-block", "hl-auth-burst"):
            with self.subTest(uid=uid):
                expr, limit = self.parts(uid)
                self.assertEqual(limit, {"params": [receiver.RULES[ALERTS[uid]["title"]][0]], "type": "gte"})
                suspects, rejected = expr.split(" unless on (ClientHost) ")
                for part in (suspects, rejected):
                    self.assertTrue(part.startswith("sum by (ClientHost) (count_over_time("))
                    self.assertTrue(part.endswith("[10m]))"))
                routers = re.search(r'router=~"([^"]+)"', rejected)[1]
                for name in ("kube-system-platform-blocked-clients", f"{blocklist.NAMESPACE}-{blocklist.NAME}"):
                    self.assertRegex(f"{name}-abc7ae9bb62bb86856dd@kubernetescrd", f"^(?:{routers})$")
                self.assertNotRegex("ip-block-web-ip-block@kubernetes", f"^(?:{routers})$")

    def test_suspicious_conditions(self):
        path, _ = self.parts("hl-ip-block")
        self.assertIn('path=~"sensitive|traversal"', path)
        self.assertNotIn("RequestBody", path)
        auth, _ = self.parts("hl-auth-burst")
        # 성공한 인증과, 응답 코드를 남기지 않는 스트림은 세지 않는다.
        self.assertIn('| method="POST" | path="auth" or body="credential" | status=~"[345].." |', auth)

    def test_notice_fires_once_per_real_block(self):
        expr, limit = self.parts("hl-ip-blocked")
        # 조회 범위와 임계값이 같아야 한 번 수집한 차단이 끊기지 않고 한 시간 뒤에 끝난다.
        self.assertEqual(expr, "time() - max by (ip,reason,until) "
                               f"(last_over_time({receiver.METRIC}[1h]))")
        self.assertEqual(limit, {"params": [3600], "type": "lt"})

    def test_exposure_needs_a_sensitive_path_and_a_success_response(self):
        expr, limit = self.parts("hl-sensitive-2xx")
        self.assertTrue(expr.startswith("sum by (host,path) "))
        self.assertIn('| status=~"2.." | class=~"sensitive|traversal" | content!="html" |', expr)
        self.assertIn('content="ContentClass"', expr)
        for field in ("RequestBody", "QueryClass"):
            self.assertNotIn(field, expr)
        self.assertEqual(limit, {"params": [0], "type": "gt"})
        self.assertEqual(ALERTS["hl-sensitive-2xx"]["labels"]["notify"], "urgent")

    def test_new_egress_keeps_app_and_destination(self):
        expr, limit = self.parts("hl-egress-new")
        self.assertTrue(expr.startswith("(sum by (source,dest) "))
        self.assertNotIn("vector(0)", expr)
        self.assertEqual((expr.count("[7d] offset 10m"), expr.count("[10m]")), (2, 1))
        self.assertEqual(expr.count('source!~"unknown|scraping-platform"'), 3)
        # GitHub Actions 결과 저장소는 요청마다 번호가 바뀌므로 한 목적지로 본다. 비교하는 세 곳이 같아야 한다.
        self.assertEqual(expr.count('{{regexReplaceAll "^productionresultssa[0-9]{1,2}[.]" .dest "productionresultssaN."}}'), 3)
        self.assertEqual(limit, {"params": [0], "type": "gt"})

    def test_event_message(self):
        template = json.loads((ROOT / "grafana/message-template.json").read_text())["template"]
        for text in ("tools/ip_block.py unblock", ".Labels.reason", ".Labels.until", "할 일: 파일 접근을 막고"):
            self.assertIn(text, template)
        # 밖에서 온 값은 허용한 문자만 남기고 코드 표시로 감싼다.
        for field in ("host", "path", "source", "dest"):
            clean = re.compile(r'reReplaceAll "([^"]+)" "\?" \.Labels\.' + field)
            pattern, = clean.findall(template)
            for line in clean.sub("", template).splitlines():
                if line.startswith("{{ $body"):
                    self.assertNotIn(".Labels." + field, line)
            dirty = "/.env/<!here>`*_~|@channel http://evil.test?x=1&y"
            cleaned = re.sub(pattern.replace("[^][", r"[^\]\["), "?", dirty)
            self.assertNotRegex(cleaned, r"[<>`*~|@&! ]")


if __name__ == "__main__":
    unittest.main()
