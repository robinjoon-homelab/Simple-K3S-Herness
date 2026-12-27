import json
import re
import unittest
from collections import Counter
from pathlib import Path


GRAFANA = Path(__file__).resolve().parents[1] / "monitoring" / "grafana"
DASHBOARDS = {f"homelab-{name}" for name in ("apps", "requests", "trace")}


class MonitoringTest(unittest.TestCase):
    def test_public_files(self):
        expected = DASHBOARDS | {"alert-groups", "message-template"}
        self.assertEqual({p.name for p in GRAFANA.iterdir()}, {f"{s}.json" for s in expected})

        def check_fields(obj):
            if "datasource" in obj:
                source = obj["datasource"]
                self.assertIn((source["type"], source["uid"]), {
                    ("prometheus", "homelab-vm"), ("loki", "homelab-loki"), ("__expr__", "__expr__")
                })
            self.assertFalse(set(obj) & {"password", "token", "secureJsonData", "contactPoints", "snapshotData"})
            return obj

        for path in GRAFANA.glob("*.json"):
            with self.subTest(file=path.name):
                data = json.loads(path.read_text(), object_hook=check_fields)
                raw = json.dumps(data, ensure_ascii=False)
                for pattern in (r"://", r"@(?!kubernetes)", r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
                                r"/(?:Users|home|private|tmp)/", r"(?i)bearer\s+"):
                    if re.search(pattern, raw):
                        self.fail(f"공개 전 확인 필요: {path.name}")
                self.assertNotRegex(raw, r"homelab-(?:audit|infra|k3s)\b")
                self.assertNotRegex(raw, r"(?i)\b[a-f0-9]{32}\b")
                self.assertTrue(set(re.findall(r"/d/([\w-]+)/", raw)) <= DASHBOARDS)
                if path.stem in DASHBOARDS:
                    self.assertEqual(data["uid"], path.stem)
                    self.assertTrue(data["panels"])
                    for variable in data.get("templating", {}).get("list", []):
                        if variable["name"] == "entry":
                            self.assertEqual(variable["current"]["value"], "web|websecure")
                        else:
                            self.assertIn(variable["current"]["value"], (".*", "", ["$__all"]))

    def test_integrated_panels(self):
        def walk(panels):
            for panel in panels:
                yield panel
                if panel["type"] == "row":
                    self.assertTrue(panel["collapsed"])
                    self.assertTrue(panel["panels"])
                    yield from walk(panel["panels"])

        for name, rows, links in (("apps", 5, 1), ("requests", 4, 5), ("trace", 0, 0)):
            dashboard = json.loads((GRAFANA / f"homelab-{name}.json").read_text())
            panels = list(walk(dashboard["panels"]))
            self.assertEqual(sum(p["type"] == "row" for p in panels), rows)
            self.assertEqual(len({p["id"] for p in panels}), len(panels))
            fields = set()
            trace_links = []
            for panel in panels:
                for transform in panel.get("transformations", []):
                    if transform["id"] == "filterFieldsByName":
                        fields.update(transform["options"]["include"]["names"])
                for override in panel.get("fieldConfig", {}).get("overrides", []):
                    for prop in override["properties"]:
                        if prop["id"] == "links":
                            trace_links.extend((override["matcher"]["options"], link["url"])
                                               for link in prop["value"])
            prefix = "/d/homelab-trace/trace?var-trace="
            suffix = "&from=${__from}&to=${__to}"
            expected = [("TraceId", prefix + "${__value.raw}" + suffix)] * links
            if name == "requests":
                expected.append(("Reason", prefix + '${__data.fields["TraceId"]}' + suffix))
                self.assertTrue({"Path", "MatchIn", "Outcome", "RequestPath"} <= fields)
                self.assertTrue(any(".RequestPath" in t.get("expr", "")
                                    for p in panels for t in p.get("targets", [])))
            if name == "trace":
                self.assertTrue({"RequestPath", "PathSegment", "ResponseBody"} <= fields)
            self.assertCountEqual(trace_links, expected)

    def test_alerts(self):
        groups = json.loads((GRAFANA / "alert-groups.json").read_text())
        self.assertCountEqual([(g["title"], g["interval"], len(g["rules"])) for g in groups], [
            ("k3s-health", 30, 7), ("home-observability", 60, 2), ("home-destinations", 600, 1),
            ("home-ip-block", 60, 1), ("home-ip-blocked", 30, 1),
            ("home-service", 30, 3), ("home-upkeep", 60, 6),
        ])
        rules = [r for g in groups for r in g["rules"]]
        self.assertEqual(len({r["uid"] for r in rules}), 21)
        self.assertEqual(Counter(r["labels"].get("notify") for r in rules),
                         {None: 7, "urgent": 5, "quiet": 9})
        # k3s-health는 NAS의 파일로 고정돼 고칠 수 없다. 정책이 보는 라벨이 없어야 Slack으로 가지 않는다.
        for rule in next(g["rules"] for g in groups if g["title"] == "k3s-health"):
            self.assertEqual(rule["labels"], {"system": "homelab"})
        self.assertEqual({r["uid"] for r in rules if r["labels"].get("notify") == "urgent"}, {
            "hl-service-down", "hl-service-errors", "hl-collect-stopped", "hl-disk-critical", "hl-sensitive-2xx"})
        # action은 차단 웹훅, event는 복구 메시지가 없는 Slack 연락 지점으로 보내는 라벨이다.
        self.assertEqual({r["uid"] for r in rules if r["labels"].get("action") == "ip-block"},
                         {"hl-ip-block", "hl-auth-burst"})
        self.assertEqual({r["uid"]: r["labels"]["event"] for r in rules if "event" in r["labels"]}, {
            "hl-ip-blocked": "ip-blocked", "hl-sensitive-2xx": "exposure", "hl-egress-new": "new-egress"})
        for rule in rules:
            self.assertFalse({"action", "event"} <= set(rule["labels"]))
            if {"action", "event"} & set(rule["labels"]):
                # 조회 오류를 차단이나 노출로 알리지 않는다.
                self.assertEqual((rule["noDataState"], rule["execErrState"]), ("OK", "KeepLast"))
        for rule in rules:
            self.assertIn(rule["condition"], {q["refId"] for q in rule["data"]})
            for query in rule["data"]:
                self.assertEqual(query["datasourceUid"], query["model"]["datasource"]["uid"])

    def test_symptom_alerts(self):
        groups = {g["title"]: g["rules"] for g in json.loads((GRAFANA / "alert-groups.json").read_text())}
        rules = {r["uid"]: r for title in ("home-service", "home-upkeep") for r in groups[title]}
        for uid, rule in rules.items():
            with self.subTest(uid):
                self.assertEqual(set(rule["labels"]), {"notify", "system"})
                self.assertTrue({"summary", "action"} <= set(rule["annotations"]) <= {
                    "summary", "action", "target", "query_error"})
                if rule["labels"]["notify"] == "urgent":
                    # 수집이 끊겼다고 멘션하거나, 복구되지 않았는데 복구됐다고 알리지 않는다.
                    self.assertEqual((rule["noDataState"], rule["execErrState"]), ("KeepLast", "KeepLast"))
        # 저장소가 오래 죽으면 모든 규칙이 조용히 멈춘다. 이 규칙 하나만 조회 오류를 알린다.
        self.assertEqual([uid for uid, r in rules.items() if r["execErrState"] != "KeepLast"], ["hl-collect-broken"])
        broken = rules["hl-collect-broken"]
        self.assertEqual((broken["execErrState"], broken["for"]), ("Alerting", "15m"))
        self.assertEqual({q["datasourceUid"] for q in broken["data"]}, {"homelab-loki", "homelab-vm", "__expr__"})
        # 오류는 접속 불가가 확정될 시간을 준 뒤에 센다.
        errors = {q["refId"]: q["model"].get("expr", "") for q in rules["hl-service-errors"]["data"]}
        for expr in (errors["A"], errors["C"]):
            self.assertEqual(set(re.findall(r"traefik_service_requests_total(?:{[^}]*})?(\[\S+\] offset \S+?)\)", expr)),
                             {"[10m] offset 5m"})
        self.assertIn("unless on (service) count_over_time(", errors["A"])
        # 접속 확인 대상이 아닌 앱은 Pod로 판단한다. 두 조건에 모두 걸리는 앱도 한 번만 알린다.
        down = rules["hl-service-down"]["data"][0]["model"]["expr"]
        self.assertIn("unless on (service) count_over_time(probe_success[1h])", down)
        self.assertIn('kube_pod_container_resource_requests{container="app"}', down)
        self.assertIn("min_over_time(kube_deployment_spec_replicas[5m])) > 0", down)
        self.assertIn("eq $values.A.Value 2.0", rules["hl-service-down"]["annotations"]["summary"])
        self.assertIn("max by (cn)", rules["hl-cert-expiring"]["data"][0]["model"]["expr"])

    def test_dashboards_do_not_list_apps(self):
        for name in DASHBOARDS:
            for app in ("agent-docs", "notion-blog", "scraping-platform"):
                self.assertNotIn(app, (GRAFANA / f"{name}.json").read_text())

    def test_message(self):
        template = json.loads((GRAFANA / "message-template.json").read_text())["template"]
        self.assertCountEqual(re.findall(r"__GRAFANA_ORIGIN__/d/([\w-]+)/", template),
                              ["homelab-requests", "homelab-apps"])
        mentions = [line for line in template.splitlines() if "<!here>" in line]
        self.assertEqual(len(mentions), 2)
        self.assertIn('eq $level "urgent"', mentions[1])
        # 사건 알림에는 복구를 적지 않는다.
        event, state = template.split("{{ else if and (not $kind) $level -}}\n{{ $links")
        self.assertNotIn("Resolved", event)
        self.assertIn('"🟢 *복구됨*', state)
