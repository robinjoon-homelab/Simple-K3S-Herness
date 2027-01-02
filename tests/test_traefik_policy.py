"""Offline policy checks; opt into real-chart rendering with TRAEFIK_POLICY_TEST_CHART."""

import hashlib
import ipaddress
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "infrastructure/traefik/resources.yaml"
APPLICATION = ROOT / "argocd/managed/apps/traefik-policy.yaml"


def parse_yaml_documents(source):
    """Use Helm's YAML parser without Python dependencies or cluster discovery."""
    with tempfile.TemporaryDirectory() as directory:
        chart = Path(directory)
        (chart / "templates").mkdir()
        (chart / "Chart.yaml").write_text("apiVersion: v2\nname: policy-parser\nversion: 0.1.0\n")
        (chart / "input.yaml").write_text(source)
        (chart / "templates/result.yaml").write_text(
            'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: parsed\ndata:\n  parsed: |-\n'
            '{{ range splitList "\\n---\\n" (.Files.Get "input.yaml") }}'
            '{{ if trim . }}\n    {{ printf "%s\\n" . | fromYaml | toJson }}{{ end }}{{ end }}\n'
        )
        result = subprocess.run(
            ["helm", "template", "policy-parser", str(chart)],
            capture_output=True, text=True, check=True,
        )
    return [json.loads(line.strip()) for line in result.stdout.splitlines()
            if line.startswith("    {")]


def render_infrastructure(name, path=None):
    result = subprocess.run(
        ["helm", "template", name, str(path or ROOT / "infrastructure" / name), "--namespace", name],
        capture_output=True, text=True, check=True,
    )
    return parse_yaml_documents(result.stdout)


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class TraefikPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resources = parse_yaml_documents(RESOURCES.read_text())
        cls.middleware = cls.resource("Middleware", "platform-https-headers")
        cls.config = next(r for r in cls.resources if r["kind"] == "HelmChartConfig")
        cls.values = parse_yaml_documents(cls.config["spec"]["valuesContent"])[0]
        cls.application, = parse_yaml_documents(APPLICATION.read_text())

    @classmethod
    def resource(cls, kind, name):
        found, = [r for r in cls.resources if r["kind"] == kind and r["metadata"]["name"] == name]
        return found

    def test_policy_owns_only_shared_traefik_resources(self):
        self.assertCountEqual([(r["kind"], r["metadata"]["name"]) for r in self.resources], [
            ("Middleware", "platform-https-headers"), ("HelmChartConfig", "traefik"),
            ("Middleware", "platform-deny-all"), ("IngressRoute", "platform-blocked-clients"),
        ])
        for resource in self.resources:
            self.assertEqual(resource["metadata"]["namespace"], "kube-system")
        self.assertEqual(self.config["apiVersion"], "helm.cattle.io/v1")
        self.assertEqual(self.config["metadata"]["name"], "traefik")
        self.assertEqual(self.middleware["apiVersion"], "traefik.io/v1alpha1")

    def test_http_permanently_redirects_to_https_entrypoint(self):
        self.assertEqual(self.values["ports"]["web"]["http"]["redirections"], {
            "entryPoint": {"to": "websecure", "scheme": "https", "permanent": True},
        })

    def test_https_uses_public_port_tls_and_shared_middleware(self):
        websecure = self.values["ports"]["websecure"]
        self.assertEqual(websecure["exposedPort"], 443)
        self.assertIs(websecure["http"]["tls"]["enabled"], True)
        metadata = self.middleware["metadata"]
        reference = f'{metadata["namespace"]}-{metadata["name"]}@kubernetescrd'
        self.assertEqual(websecure["http"]["middlewares"], ["security-observation@file", reference])

    def test_access_log_keeps_only_request_and_response_metadata(self):
        fields = ("RequestCount StartUTC ClientAddr RequestMethod RequestHost RequestProtocol RequestContentSize "
                  "DownstreamStatus DownstreamContentSize OriginStatus Duration RouterName "
                  "ServiceName entryPointName").split()
        self.assertEqual(self.values["logs"]["access"], {
            "enabled": True, "format": "json", "addInternals": True,
            "fields": {
                "general": {"defaultmode": "drop", "names": dict.fromkeys(fields, "keep")},
                "headers": {"defaultmode": "drop", "names": {"observer/trace": "keep"}},
            },
        })

    def test_hsts_lasts_one_year_and_no_app_clears_the_cookies_of_others(self):
        self.assertEqual(self.middleware["spec"], {"headers": {
            "stsSeconds": 31536000, "stsIncludeSubdomains": False, "stsPreload": False,
            "customResponseHeaders": {"Clear-Site-Data": ""},
        }})

    def test_block_route_denies_only_reviewed_client_addresses(self):
        # 차단 주소를 바꿀 때 이 목록도 함께 고쳐 의도한 주소만 막는지 확인한다.
        blocked = ["93.123.109.10"]
        spec = self.resource("IngressRoute", "platform-blocked-clients")["spec"]
        self.assertEqual(set(spec), {"entryPoints", "routes"})
        self.assertEqual(spec["entryPoints"], ["websecure"])
        route, = spec["routes"]
        self.assertEqual(route["match"], " || ".join(f"ClientIP(`{ip}`)" for ip in blocked))
        for ip in blocked:
            self.assertEqual(str(ipaddress.ip_address(ip)), ip)
        # 호스트 라우터의 기본 우선순위는 규칙 길이다. 상한은 Traefik의 예약 구간보다 낮다.
        self.assertGreaterEqual(route["priority"], 1000000)
        self.assertLess(route["priority"], 2**31)
        self.assertEqual(route["middlewares"], [{"name": "platform-deny-all"}])
        self.assertEqual(route["services"], [{"kind": "TraefikService", "name": "noop@internal"}])
        self.assertEqual(self.resource("Middleware", "platform-deny-all")["spec"], {"ipAllowList": {
            "sourceRange": ["255.255.255.255/32"], "rejectStatusCode": 403,
        }})

    def test_middleware_precedes_configuration_and_survives_pruning(self):
        for resource in self.resources:
            if resource["kind"] == "Middleware":
                annotations = resource["metadata"]["annotations"]
                self.assertEqual(annotations["argocd.argoproj.io/sync-wave"], "-5")
        config_annotations = self.config["metadata"]["annotations"]
        self.assertLess(-5, int(config_annotations.get("argocd.argoproj.io/sync-wave", "0")))
        for resource in self.resources:
            options = resource["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
            self.assertTrue({"Prune=false", "Delete=false"}.issubset(options.split(",")))

    def test_application_syncs_only_policy_with_self_heal_without_pruning(self):
        self.assertEqual(self.application["kind"], "Application")
        self.assertEqual(self.application["metadata"]["name"], "traefik-policy")
        spec = self.application["spec"]
        self.assertEqual(spec["project"], "default")
        self.assertEqual(spec["source"]["path"], "infrastructure/traefik")
        self.assertEqual(spec["source"]["directory"], {"include": "resources.yaml"})
        self.assertEqual(spec["destination"], {
            "namespace": "kube-system", "server": "https://kubernetes.default.svc",
        })
        self.assertEqual(spec["syncPolicy"]["automated"], {
            "enabled": True, "selfHeal": True, "prune": False,
        })
        self.assertIn("ServerSideApply=true", spec["syncPolicy"]["syncOptions"])
        self.assertIn("FailOnSharedResource=true", spec["syncPolicy"]["syncOptions"])

    def test_override_preserves_k3s_chart_image_providers_and_other_ports(self):
        # A narrow values overlay must not replace packaged arguments or providers.
        self.assertEqual(set(self.config["spec"]), {"valuesContent"})
        self.assertEqual(set(self.values), {"ports", "logs", "service", "experimental", "providers", "deployment"})
        self.assertEqual(set(self.values["deployment"]), {"podAnnotations"})
        self.assertEqual(set(self.values["deployment"]["podAnnotations"]), {"checksum/observer"})
        self.assertEqual(self.values["service"], {"spec": {"externalTrafficPolicy": "Local"}})
        self.assertEqual(set(self.values["logs"]), {"access"})
        self.assertEqual(set(self.values["ports"]), {"web", "websecure"})
        self.assertEqual(set(self.values["ports"]["web"]), {"http"})
        self.assertEqual(self.values["ports"]["web"]["http"]["middlewares"], ["security-observation@file"])
        self.assertEqual(set(self.values["providers"]), {"file"})
        provider = self.values["providers"]["file"]
        self.assertTrue(provider["enabled"])
        self.assertEqual(parse_yaml_documents(provider["content"]), [
            {"http": {"middlewares": {"security-observation": {"plugin": {"observe": {"enabled": True}}}}}}
        ])
        experimental = self.values["experimental"]
        self.assertTrue(experimental["abortOnPluginFailure"])
        self.assertEqual(set(experimental["localPlugins"]), {"observe"})
        plugin = experimental["localPlugins"]["observe"]
        self.assertEqual(plugin["type"], "inlinePlugin")
        self.assertEqual(plugin["mountPath"], "/plugins-local/src/" + plugin["moduleName"])
        self.assertEqual(set(plugin["source"]), {".traefik.yml", "go.mod", "observe.go"})
        self.assertEqual(set(self.values["ports"]["websecure"]), {"exposedPort", "http"})

    @unittest.skipUnless(os.environ.get("TRAEFIK_POLICY_TEST_CHART"),
                         "set TRAEFIK_POLICY_TEST_CHART to a local Traefik chart")
    def test_real_chart_renders_https_443_and_entrypoint_policies(self):
        chart = Path(os.environ["TRAEFIK_POLICY_TEST_CHART"])
        self.assertTrue(chart.exists(), f"Local chart does not exist: {chart}")
        with tempfile.TemporaryDirectory() as directory:
            values_path = Path(directory) / "values.yaml"
            values_path.write_text(self.config["spec"]["valuesContent"])
            result = subprocess.run(
                ["helm", "template", "traefik", str(chart), "--namespace", "kube-system",
                 "--values", str(values_path), "--show-only", "templates/deployment.yaml"],
                capture_output=True, text=True, check=True,
            )
            service = subprocess.run(
                ["helm", "template", "traefik", str(chart), "--namespace", "kube-system",
                 "--values", str(values_path), "--show-only", "templates/service.yaml"],
                capture_output=True, text=True, check=True,
            )
        external, = parse_yaml_documents(service.stdout)
        self.assertEqual(external["spec"]["type"], "LoadBalancer")
        self.assertEqual(external["spec"]["externalTrafficPolicy"], "Local")
        self.assertCountEqual([p["port"] for p in external["spec"]["ports"]], [80, 443])
        deployment, = parse_yaml_documents(result.stdout)
        code = self.values["experimental"]["localPlugins"]["observe"]["source"]["observe.go"]
        self.assertEqual(deployment["spec"]["template"]["metadata"]["annotations"]["checksum/observer"],
                         hashlib.sha256(code.encode()).hexdigest())
        args = deployment["spec"]["template"]["spec"]["containers"][0]["args"]
        access = [a for a in args if a.startswith("--accesslog")]
        for arg in ("--accesslog.addinternals", "--accesslog=true", "--accesslog.format=json", "--accesslog.fields.defaultmode=drop",
                    "--accesslog.fields.headers.defaultmode=drop"):
            self.assertIn(arg, access)
        names = self.values["logs"]["access"]["fields"]["general"]["names"]
        self.assertCountEqual([a for a in access if ".names." in a],
                              [f"--accesslog.fields.names.{name}=keep" for name in names]
                              + ["--accesslog.fields.headers.names.observer/trace=keep"])
        expected = {
            "--entryPoints.web.http.redirections.entryPoint.to=:443",
            "--entryPoints.web.http.redirections.entryPoint.scheme=https",
            "--entryPoints.web.http.redirections.entryPoint.permanent=true",
            "--entryPoints.websecure.http.tls=true",
            "--experimental.localPlugins.observe.moduleName=homelab.local/observe",
            "--experimental.abortonpluginfailure=true",
            "--entryPoints.web.http.middlewares=security-observation@file",
            "--entryPoints.websecure.http.middlewares=security-observation@file,kube-system-platform-https-headers@kubernetescrd",
        }
        self.assertTrue(expected.issubset(args), f"Missing arguments: {expected - set(args)}")
        redirect_targets = [arg for arg in args if ".redirections.entrypoint.to=" in arg.lower()]
        self.assertEqual(redirect_targets, ["--entryPoints.web.http.redirections.entryPoint.to=:443"])


if __name__ == "__main__":
    unittest.main()
