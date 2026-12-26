import json
import re
import unittest
from collections import Counter
from pathlib import Path


GRAFANA = Path(__file__).resolve().parents[1] / "monitoring" / "grafana"
DASHBOARDS = {f"homelab-{name}" for name in ("apps", "audit", "infra", "k3s", "requests", "trace")}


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
                self.assertTrue(set(re.findall(r"/d/([\w-]+)/", raw)) <= DASHBOARDS)
                if path.stem in DASHBOARDS:
                    self.assertEqual(data["uid"], path.stem)
                    self.assertTrue(data["panels"])
                    for variable in data.get("templating", {}).get("list", []):
                        self.assertIn(variable["current"]["value"], (".*", "", ["$__all"]))

    def test_alerts(self):
        groups = json.loads((GRAFANA / "alert-groups.json").read_text())
        self.assertCountEqual([(g["title"], g["interval"], len(g["rules"])) for g in groups], [
            ("k3s-health", 30, 7), ("home-observability", 60, 4), ("home-destinations", 600, 1)
        ])
        rules = [r for g in groups for r in g["rules"]]
        self.assertEqual(len({r["uid"] for r in rules}), 12)
        self.assertEqual(Counter(r["labels"].get("notify") for r in rules),
                         {None: 7, "urgent": 2, "quiet": 3})
        for rule in rules:
            self.assertIn(rule["condition"], {q["refId"] for q in rule["data"]})
            for query in rule["data"]:
                self.assertEqual(query["datasourceUid"], query["model"]["datasource"]["uid"])
        template = json.loads((GRAFANA / "message-template.json").read_text())["template"]
        self.assertEqual(template.count("__GRAFANA_ORIGIN__/d/"), 3)
        self.assertEqual(template.count("<!here>"), 1)
        self.assertRegex(template, r'\.Status "firing".*\.CommonLabels "notify"\) "quiet".*{{ else }}.*<!here>')
