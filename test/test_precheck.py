"""Offline precheck tests. A private PATH excludes the real oc and curl binaries."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class Precheck(unittest.TestCase):
    def invoke(self, *args, code=0, **settings):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            log = tmp / "calls"
            stub = shlex.join([sys.executable, str(ROOT / "test/fixtures/precheck-cli.py")])
            for tool in ("oc", "curl", "helm", "envsubst", "openssl"):
                path = tmp / tool
                path.write_text(f'#!/bin/sh\nexec {stub} {tool} "$@"\n')
                path.chmod(0o700)
            (tmp / "jq").symlink_to(shutil.which("jq"))
            for binary in ("/bin/bash", "/usr/bin/dirname", sys.executable):
                (tmp / ("python3" if binary == sys.executable else Path(binary).name)).symlink_to(binary)
            env = dict(PATH=directory, KUBECONFIG=os.devnull, PRECHECK_LOG=str(log), **settings)
            result = subprocess.run([ROOT / "install.sh", *args], env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
            calls = log.read_text().splitlines() if log.exists() else []
            for call in calls:
                self.assertTrue(call.startswith(("oc whoami", "oc get ", "oc auth can-i ", "curl -q ")), call)
            return result.stdout + result.stderr, calls

    def test_required_model_before_cluster_access(self):
        for args in [(), ("--replace-oidc",), ("--precheck",), ("--preview", "apps.test.invalid")]:
            output, calls = self.invoke("sandbox", *args, code=1)
            self.assertIn("Missing required --maas-model", output)
            self.assertFalse(calls)

    def test_ready(self):
        output, calls = self.invoke("sandbox", "--maas-model", "shared/granite", "--precheck")
        self.assertIn("[PASS] PersesDashboard API", output)
        self.assertIn("[PASS] OTLP HTTP collector", output)
        self.assertIn("Automated checks passed", output)
        self.assertIn("[PASS] MaaS payload processor", output)
        for term in ("llminferenceservices.", "inferencepools.", "externalmodels.", "serviceentries.", "openshift-ai-inference"):
            self.assertNotIn(term, (output + " ".join(calls)).lower())
        self.assertIn("redhat-ai-gateway-infra", output)
        self.assertIn("aigateway.modelsAsAService", output)
        self.assertIn("[PASS] maassubscriptions.maas.opendatahub.io/frontend-apps-subscription", output)
        self.assertIn("[PASS] MaaSAuthPolicy — frontend-apps-sandbox", output)
        self.assertTrue(any("aitenants.maas.opendatahub.io" in c for c in calls))

    def test_existing_model_and_dashboard_precheck(self):
        for model in ("granite", "shared/granite"):
            output, calls = self.invoke("sandbox", "--maas-model", model, "--precheck",
                                        "--skip-dashboard", NO_PERSES="1")
            self.assertIn("[PASS] Existing MaaSModelRef — shared/granite", output)
            for check in ("llminferenceservices", "Managed KServe", "amd64", "HTTPRoute attachment", "PersesDashboard"):
                self.assertNotIn(check, output)
            self.assertFalse(any(c.startswith("oc get nodes") for c in calls))
        output, _ = self.invoke("--precheck", "--maas-model", "shared/granite", "sandbox", NO_PERSES="1", code=1)
        self.assertIn("[FAIL] PersesDashboard API", output)

    def test_existing_model_gateway_override_is_read_only(self):
        args = ("sandbox", "--maas-model", "shared/granite", "--precheck")
        output, _ = self.invoke(*args, MODEL_LB="1", code=1)
        self.assertIn("--set-model-endpoint", output)
        output, calls = self.invoke(*args, "--set-model-endpoint", MODEL_LB="1")
        self.assertIn("installation will publish https://maas.apps.test.invalid for all clients", output)
        self.assertTrue(any("auth can-i patch maasmodelrefs.maas.opendatahub.io/granite" in c for c in calls))

    def test_pending_endpoint_and_legacy_policy(self):
        output, calls = self.invoke("sandbox", "--maas-model=shared/granite", "--precheck",
                                    "--set-model-endpoint", PENDING_ENDPOINT="1", OLD_POLICY="1")
        self.assertIn("endpoint pending", output)
        self.assertIn("[PASS] MaaSAuthPolicy — qwen-sandbox", output)
        self.assertTrue(any("auth can-i patch maasmodelrefs.maas.opendatahub.io/granite" in c for c in calls))

    def test_multiple_failures(self):
        output, _ = self.invoke("--precheck", "--maas-model", "shared/granite", "sandbox", BROKEN="1", code=1)
        for label in ("OpenShift 4.19.9+", "Managed MaaS", "Kuadrant Ready",
                      "MaaS database", "MaaS DNS", "Shared OIDC",
                      "Application and Keycloak hosts", "Installer privileges",
                      "maassubscriptions.maas.opendatahub.io/frontend-apps-subscription"):
            self.assertIn("[FAIL] " + label, output)
        self.assertIn("create maassubscriptions.maas.opendatahub.io", output)
        self.assertIn("Summary", output)

    def test_unverified_secret(self):
        output, _ = self.invoke("sandbox", "--maas-model", "shared/granite", "--precheck", DENIED="1", code=1)
        self.assertIn("[UNKNOWN] MaaS database configuration", output)
        self.assertIn("access denied", output)
        self.assertNotIn("fake-database-password", output)

    def test_legacy_layout_without_project(self):
        output, calls = self.invoke("--precheck", "--maas-model", "shared/granite", LEGACY="1")
        self.assertIn("kserve.modelsAsService", output)
        self.assertIn("redhat-ods-applications", output)
        self.assertIn("[WARN] No project supplied", output)
        self.assertFalse(any("routes.route.openshift.io" in cmd for cmd in calls))

    def test_no_login_or_combined_modes(self):
        output, calls = self.invoke("--precheck", "--maas-model", "shared/granite", NO_LOGIN="1", code=1)
        self.assertIn("[UNKNOWN] OpenShift connection", output)
        self.assertTrue(all(c.startswith("oc whoami") for c in calls))
        for args in [("sandbox", "--precheck", "--cleanup"), ("--precheck", "--replace-oidc")]:
            _, calls = self.invoke(*args, code=1)
            self.assertFalse(calls)


if __name__ == "__main__":
    unittest.main()
