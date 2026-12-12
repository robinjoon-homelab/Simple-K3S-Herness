import argparse
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_chart import REPOSITORY_ROOT, render_chart
from tests.test_traefik_policy import parse_yaml_documents
from tools import platform


DEFAULTS = {"cpu": "50m", "memory": "512Mi"}


def workload(*containers):
    return {
        "contractVersion": 1,
        "metadata": {"name": "sample", "namespace": "sample"},
        "workload": {"kind": "deployment", "containers": [
            {"name": f"app-{i}", "image": {"repository": "sample", "tag": "1"}, **fields}
            for i, fields in enumerate(containers)
        ]},
    }


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class ResourceRequestsTest(unittest.TestCase):
    def render_pod(self, values):
        result = render_chart(values, values["metadata"]["name"])
        self.assertEqual(result.returncode, 0, result.stderr)
        documents = parse_yaml_documents(result.stdout)
        deployment, = (doc for doc in documents if doc["kind"] == "Deployment")
        return deployment["spec"]["template"]["spec"]

    def test_new_app_inherits_defaults_without_copying_them_into_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(name="sample", kind="deployment", image="sample:1",
                                      db_name=None, file=None)
            with patch.multiple(platform, WORKLOADS_DIR=root / "workloads", ARGOCD_APPS_DIR=root / "apps"):
                platform.app_create(args)
                values = platform.load_json(platform.values_file_for("sample"))
        self.assertNotIn("resources", values["workload"]["containers"][0])
        pod = self.render_pod(values)
        self.assertEqual(pod["containers"][0]["resources"], {"requests": DEFAULTS})
        self.assertEqual(pod["initContainers"][0]["resources"], {
            "requests": {"cpu": "10m", "memory": "32Mi"},
            "limits": {"cpu": "500m", "memory": "256Mi"},
        })

    def test_each_container_inherits_only_its_missing_requests(self):
        pod = self.render_pod(workload(
            {"resources": {"requests": {"cpu": "1m"}}},
            {"resources": {"requests": {"memory": "768Mi"}}},
            {"resources": {"requests": {"cpu": "10m", "memory": "64Mi"}}},
            {},
        ))
        self.assertEqual([c["resources"] for c in pod["containers"]], [
            {"requests": {"cpu": "1m", "memory": "512Mi"}},
            {"requests": {"cpu": "50m", "memory": "768Mi"}},
            {"requests": {"cpu": "10m", "memory": "64Mi"}},
            {"requests": DEFAULTS},
        ])

    def test_platform_supplies_both_defaults_at_render_time(self):
        values = workload({})
        with tempfile.TemporaryDirectory() as directory:
            defaults = Path(directory) / "defaults.json"
            requests = {"cpu": "25m", "memory": "128Mi"}
            with patch("tests.test_chart.PLATFORM_DEFAULTS", defaults):
                defaults.write_text(json.dumps({"platform": {"resourceRequests": requests}}))
                pod = self.render_pod(values)
                self.assertEqual(pod["containers"][0]["resources"], {"requests": requests})
                for invalid in ({"cpu": "25m"}, {"memory": "128Mi"}, {**requests, "cpu": "0m"}):
                    with self.subTest(defaults=invalid):
                        defaults.write_text(json.dumps({"platform": {"resourceRequests": invalid}}))
                        result = render_chart(values)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("resourceRequests", result.stderr)

    def test_all_workloads_render_only_their_requests_and_platform_defaults(self):
        for path in sorted((REPOSITORY_ROOT / "workloads").glob("*/values.json")):
            with self.subTest(app=path.parent.name):
                values = platform.load_json(path)
                platform.ensure_workload_values(values, path.parent.name)
                pod = self.render_pod(values)
                for actual, source in zip(pod["containers"], values["workload"]["containers"], strict=True):
                    overrides = source.get("resources", {}).get("requests", {})
                    self.assertEqual(actual["resources"], {"requests": DEFAULTS | overrides})

    def test_lint_rejects_invalid_requests_and_unsupported_resources(self):
        invalid_requests = [
            {}, {"cpu": 50}, {"cpu": "0m"}, {"cpu": "-1m"}, {"cpu": "0.5m"}, {"cpu": "1"},
            {"memory": None}, {"memory": "0Mi"}, {"memory": "-1Mi"}, {"memory": "512M"},
            {"memory": "512"}, {"cpu": "10m", "ephemeral-storage": "1Gi"},
        ]
        for resources in [
            {}, {"requests": {"cpu": "1m"}, "limits": {"cpu": "100m"}},
            *({"requests": requests} for requests in invalid_requests),
        ]:
            with self.subTest(resources=resources):
                result = platform.lint_values(workload({"resources": resources}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("resources", result.stdout + result.stderr)

    def test_cli_rejects_platform_request_overrides(self):
        values = workload({})
        values["platform"] = {"resourceRequests": {"cpu": "1m", "memory": "1Mi"}}
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            platform.ensure_workload_values(values, "sample")
