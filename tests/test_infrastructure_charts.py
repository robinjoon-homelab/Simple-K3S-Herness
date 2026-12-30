import shutil
import tempfile
import unittest
from pathlib import Path

from tests.test_traefik_policy import render_infrastructure


ROOT = Path(__file__).resolve().parents[1]
# 차트: {ConfigMap: (쓰는 Deployment, 담는 파일)}
BUNDLES = {
    "monitoring": {
        "alloy-config": ("alloy", ["config.alloy", "nas-ca.crt"]),
        "app-traces-config": ("app-traces", ["app_traces.py", "db_shape.py", "nas-ca.crt"]),
    },
    "ip-block": {"ip-block-code": ("ip-block", ["blocklist.py", "receiver.py"])},
}


def checksums(docs):
    return {d["metadata"]["name"]: d["spec"]["template"]["metadata"].get("annotations", {}).get("checksum/config")
            for d in docs if d["kind"] == "Deployment"}


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class InfrastructureChartTest(unittest.TestCase):
    def test_config_maps_carry_the_files_unchanged(self):
        for chart, bundles in BUNDLES.items():
            docs = render_infrastructure(chart)
            maps = {d["metadata"]["name"]: d["data"] for d in docs if d["kind"] == "ConfigMap"}
            self.assertEqual(maps, {name: {f: (ROOT / "infrastructure" / chart / f).read_text() for f in files}
                                    for name, (_, files) in bundles.items()})
            pods = {d["metadata"]["name"]: d["spec"]["template"]["spec"] for d in docs if d["kind"] == "Deployment"}
            for name, (deployment, _) in bundles.items():
                self.assertIn({"name": name}, [v.get("configMap") for v in pods[deployment]["volumes"]])

    def test_only_the_pods_that_use_a_changed_file_restart(self):
        for chart, bundles in BUNDLES.items():
            before = checksums(render_infrastructure(chart))
            for file in {f for _, files in bundles.values() for f in files}:
                with self.subTest(chart=chart, file=file), tempfile.TemporaryDirectory() as directory:
                    copy = Path(directory) / chart
                    shutil.copytree(ROOT / "infrastructure" / chart, copy)
                    with (copy / file).open("a") as stream:
                        stream.write("\n# changed\n")
                    after = checksums(render_infrastructure(chart, copy))
                    self.assertEqual({name for name in before if before[name] != after[name]},
                                     {deployment for deployment, files in bundles.values() if file in files})


if __name__ == "__main__":
    unittest.main()
