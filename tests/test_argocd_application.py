import re
import shutil
import unittest
from pathlib import Path

from tests.test_traefik_policy import parse_yaml_documents


ROOT = Path(__file__).resolve().parents[1]
APPLICATION = ROOT / "argocd/managed/apps/argocd.yaml"
KEEP = {"Prune=false", "Delete=false"}


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class ArgoCDApplicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, = parse_yaml_documents(APPLICATION.read_text())
        cls.values, = parse_yaml_documents(cls.app["spec"]["source"]["helm"]["values"])

    def test_argocd_never_deletes_itself_or_its_crds(self):
        metadata, policy = self.app["metadata"], self.app["spec"]["syncPolicy"]
        self.assertNotIn("finalizers", metadata)
        self.assertLessEqual(KEEP, set(metadata["annotations"]["argocd.argoproj.io/sync-options"].split(",")))
        self.assertEqual(policy["automated"], {"prune": False, "selfHeal": True})
        self.assertLessEqual(KEEP | {"ServerSideApply=true"}, set(policy["syncOptions"]))
        crds = self.values["crds"]
        self.assertNotIn("install", crds)
        self.assertLessEqual(KEEP, set(crds["annotations"]["argocd.argoproj.io/sync-options"].split(",")))
        # 바꿀 수 없는 필드가 달라졌을 때 일부만 적용되는 것을 막는다.
        self.assertEqual(metadata["annotations"]["argocd.argoproj.io/compare-options"], "ServerSideDiff=true")

    def test_secrets_stay_outside_git(self):
        self.assertEqual(self.values["configs"]["secret"], {"createSecret": False})
        self.assertEqual(self.values["notifications"]["secret"], {"create": False})

    def test_login_address_and_recovery_account(self):
        cm, params, rbac = (self.values["configs"][key] for key in ("cm", "params", "rbac"))
        self.assertEqual(cm["url"], "https://homelab.robinjoon.xyz" + params["server.rootpath"])
        self.assertEqual(params["server.basehref"], params["server.rootpath"])
        # TLS는 Traefik이 끝낸다. 끄면 HTTPS로 되돌리기를 반복해 화면이 열리지 않는다.
        self.assertIs(params["server.insecure"], True)
        self.assertEqual(self.app["spec"]["source"]["helm"]["releaseName"], "argocd")
        self.assertEqual(self.values["server"]["ingress"]["path"], params["server.rootpath"])
        self.assertIn('requestedScopes: ["openid"]', cm["oidc.config"])
        # SMS가 멈췄을 때 들어갈 계정이다.
        self.assertNotIn("admin.enabled", cm)
        self.assertEqual((rbac["scopes"], rbac["policy.default"]), ("[github_id]", ""))
        self.assertRegex(rbac["policy.csv"], r"\Ag, \d+, role:admin\n\Z")

    def test_audit_log_is_still_collected(self):
        self.assertEqual(self.values["global"]["logging"]["format"], "json")
        config = (ROOT / "infrastructure/monitoring/config.alloy").read_text()
        rule = re.search(r'discovery\.relabel "audit".*?regex\s*=\s*"([^"]+)"', config, re.S)[1]
        self.assertRegex("argocd;argocd-server;server;8080;", f"^(?:{rule})$")


if __name__ == "__main__":
    unittest.main()
