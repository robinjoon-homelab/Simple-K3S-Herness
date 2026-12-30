import shutil
import unittest
from pathlib import Path

from tests.test_traefik_policy import parse_yaml_documents


INSTALL = Path(__file__).resolve().parents[1] / "argocd/install"


def read(name):
    document, = parse_yaml_documents((INSTALL / name).read_text())
    return document


@unittest.skipUnless(shutil.which("helm"), "helm CLI is required")
class ArgoCdInstallTest(unittest.TestCase):
    def test_every_setting_is_applied_on_top_of_a_pinned_release(self):
        kustomization = read("kustomization.yaml")
        self.assertEqual(kustomization["namespace"], "argocd")
        source, = kustomization["resources"]
        self.assertRegex(
            source, r"^https://raw\.githubusercontent\.com/argoproj/argo-cd/v\d+\.\d+\.\d+/manifests/install\.yaml$")
        self.assertCountEqual([patch["path"] for patch in kustomization["patches"]],
                              [path.name for path in INSTALL.glob("argocd-*.yaml")])

    def test_server_stays_reachable_behind_traefik(self):
        self.assertEqual(read("argocd-cmd-params-cm.yaml")["data"], {
            "server.insecure": "true", "server.basehref": "/argocd", "server.rootpath": "/argocd",
        })

    def test_only_a_listed_github_id_gets_access_and_the_admin_account_stays(self):
        rbac = read("argocd-rbac-cm.yaml")["data"]
        self.assertEqual(rbac["scopes"], "[github_id]")
        self.assertEqual(rbac["policy.default"], "")
        for line in rbac["policy.csv"].splitlines():
            self.assertRegex(line, r"^g, [1-9]\d*, role:admin$")
        self.assertNotIn("admin.enabled", read("argocd-cm.yaml")["data"])


if __name__ == "__main__":
    unittest.main()
