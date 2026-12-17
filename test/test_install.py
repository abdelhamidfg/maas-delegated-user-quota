"""Offline tests for install.sh. No cluster access or credentials required."""
import base64
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
ISSUER = "https://keycloak-sandbox.apps.test.invalid/realms/ai-apps"


class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        helm = shlex.quote(shutil.which("helm"))
        stub = shlex.join([sys.executable, str(ROOT / "test/fixtures/setup-cli.py")])
        for tool in ("oc", "helm", "curl", "sleep"):
            path = self.tmp / tool
            script = "#!/bin/sh\n"
            if tool == "helm":
                script += f'if [ "$1" = template ]; then exec {helm} "$@"; fi\n'
            if tool == "sleep":
                script += 'test -n "$MOCK_WEBHOOK" && test "$1" = 10 && exit 0\nexit 9\n'
            path.write_text(script + f'exec {stub} {tool} "$@"\n')
            path.chmod(0o700)
        self.env = dict(os.environ, PATH=str(self.tmp) + os.pathsep + os.environ["PATH"],
                        KUBECONFIG=str(self.tmp / "no-cluster"), MOCK_DIR=str(self.tmp))
        self.env.pop("RHBK_CHANNEL", None)
        self.env.pop("MAAS_TOKENS_PER_MINUTE", None)

    def install(self, *args, success=True):
        result = subprocess.run([ROOT / "install.sh", "sandbox", *args], env=self.env,
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        self.stderr = result.stderr
        return result.stdout

    def read(self, name):
        return json.loads((self.tmp / name).read_text())

    def mock_project(self, owner="maas-chatbot-setup"):
        path = self.tmp / "namespace-sandbox"
        path.write_text(json.dumps({"metadata": {"name": "sandbox",
                                                "labels": {"app.kubernetes.io/managed-by": owner}}}))
        return path

    def test_cleanup_both_apis_and_repeat(self):
        for field in ("oidc", "externalOIDC"):
            with self.subTest(field=field):
                self.env["LEGACY"] = "1" if field == "externalOIDC" else ""
                project = self.mock_project()
                (self.tmp / "tenant").write_text(json.dumps({
                    field: {"issuerUrl": ISSUER, "clientId": "maas"}, "other": "keep"}))
                self.install("--cleanup")
                self.assertFalse(project.exists())
                self.assertEqual(self.read("tenant"), {"other": "keep"})
                self.install("--cleanup")
                self.assertEqual(self.read("tenant"), {"other": "keep"})
                self.assertFalse((self.tmp / "helm-values").exists())

    def test_cleanup_preserves_unrelated_oidc(self):
        for issuer, client in (("https://other.invalid", "maas"), (ISSUER, "different")):
            project = self.mock_project()
            tenant = {"oidc": {"issuerUrl": issuer, "clientId": client}}
            (self.tmp / "tenant").write_text(json.dumps(tenant))
            self.install("--cleanup")
            self.assertFalse(project.exists())
            self.assertEqual(self.read("tenant"), tenant)

    def test_cleanup_stops_on_foreign_project_or_failed_patch(self):
        project = self.mock_project("other")
        tenant = {"oidc": {"issuerUrl": ISSUER, "clientId": "maas"}}
        (self.tmp / "tenant").write_text(json.dumps(tenant))
        self.install("--cleanup", success=False)
        self.assertTrue(project.exists())
        self.assertEqual(self.read("tenant"), tenant)
        self.mock_project()
        self.install("--cleanup", "--replace-oidc", success=False)
        self.install("--preview", "apps.test.invalid", "--cleanup", success=False)
        self.env["PATCH_CONFLICT"] = "1"
        self.install("--cleanup", success=False)
        self.assertTrue(project.exists())
        self.assertEqual(self.read("tenant"), tenant)

    def test_cleanup_partial_install_or_orphaned_issuer(self):
        project = self.mock_project()
        subprocess.run([ROOT / "install.sh", "--cleanup", "sandbox"],
                       env=self.env, capture_output=True, check=True, timeout=20)
        self.assertFalse(project.exists())
        (self.tmp / "tenant").write_text(json.dumps({"oidc": {"issuerUrl": ISSUER, "clientId": "maas"}}))
        self.install("--cleanup")
        self.assertEqual(self.read("tenant"), {})

    def test_preview(self):
        output = self.install("--preview", "apps.test.invalid", "--maas-model", "shared/granite")
        self.assertNotIn("ocp-hamid", output)
        self.assertNotIn("REPLACE_", output)
        docs = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(output)}
        model = "granite"
        for kind, name in docs:
            self.assertNotIn(kind, {"MaaSModelRef", "LLMInferenceService", "InferenceService", "ExternalModel",
                                    "ExternalProvider", "InferencePool", "Gateway", "HTTPRoute"})
            self.assertNotEqual(name, model)
        for kind, name, access in [("MaaSSubscription", "frontend-apps-subscription", "owner"),
                                   ("MaaSAuthPolicy", "frontend-apps-sandbox", "subjects")]:
            doc = docs[kind, name]
            self.assertEqual(doc["metadata"]["namespace"], "models-as-a-service")
            self.assertEqual(doc["spec"][access], {"groups": [{"name": "standard-users"}]})
            link = doc["spec"]["modelRefs"][0]
            self.assertEqual((link["namespace"], link["name"]), ("shared", model))
            if kind == "MaaSSubscription":
                self.assertEqual(link["tokenRateLimits"], [{"limit": 500, "window": "4m"}])
                self.assertEqual(doc["spec"]["tokenMetadata"], {"costCenter": "frontend-apps", "organizationId": "sandbox"})
        self.assertEqual(docs["Subscription", "rhbk-operator"]["spec"]["channel"], "stable-v26.6")
        kc = docs["Keycloak", "keycloak"]
        self.assertEqual(kc["spec"]["hostname"]["hostname"], "keycloak-sandbox.apps.test.invalid")
        self.assertEqual(kc["spec"]["db"]["vendor"], "postgres")
        spec = docs["KeycloakRealmImport", "ai-apps-import"]["spec"]
        self.assertEqual(spec["realm"]["realm"], "ai-apps")
        users = {u["username"]: u for u in spec["realm"]["users"]}
        self.assertEqual(set(users), {"alice", "bob", "service-account-chatbot-mobile", "service-account-chatbot-web"})
        self.assertIn("standard-users", [g["name"] for g in spec["realm"]["groups"]])
        for name in ("alice", "bob"):
            self.assertTrue(users[name]["enabled"])
            self.assertEqual(users[name]["groups"], ["/standard-users"])
            self.assertEqual(users[name]["credentials"], [
                {"type": "password", "value": "${DEMO_USER_PASSWORD}", "temporary": False}])
        self.assertEqual(spec["placeholders"]["DEMO_USER_PASSWORD"]["secret"],
                         {"name": "ai-apps-test-users", "key": "password"})
        clients = {c["clientId"]: c for c in spec["realm"]["clients"]}
        self.assertEqual(clients["maas"]["webOrigins"], ["https://maas.apps.test.invalid"])
        for app in ("chatbot-web", "chatbot-mobile"):
            url = "https://" + app + "-sandbox.apps.test.invalid"
            client = clients[app]
            self.assertEqual(client["rootUrl"], url)
            self.assertEqual(client["baseUrl"], url + "/")
            self.assertEqual(client["webOrigins"], [url])
            self.assertEqual(client["redirectUris"], [url + "/auth/callback"])
            self.assertEqual(client["attributes"]["post.logout.redirect.uris"], url + "/")
            self.assertEqual(docs["Route", app]["spec"]["host"], url[8:])
            settings = docs["Secret", app + "-config"]["stringData"]
            self.assertEqual(settings["MAAS_BASE_URL"], "https://maas.apps.test.invalid")
            self.assertEqual(json.loads(settings["MAAS_QUOTA_LOOKUP"])["routes"],
                             {"shared/granite": "shared/<httpRouteName>"})
            self.assertEqual(settings["CHATBOT_CLIENT_ID"], app)
            self.assertEqual(settings["APP_ORIGIN"], url)
            self.assertEqual(settings["OIDC_ISSUER"], ISSUER)
            self.assertEqual(settings["CHATBOT_CLIENT_SECRET"], "<redacted>")

    def test_preview_honors_model_selection_and_rejects_invalid_options(self):
        output = self.install("--preview", "apps.test.invalid", "--maas-model", "another-project/other-model")
        docs = {d["kind"]: d for d in yaml.safe_load_all(output)}
        for kind in ("MaaSSubscription", "MaaSAuthPolicy"):
            ref, = docs[kind]["spec"]["modelRefs"]
            self.assertEqual((ref["namespace"], ref["name"]), ("another-project", "other-model"))
            self.assertEqual(docs[kind]["metadata"]["annotations"]["maas-chatbot-setup/model-ref"],
                             "another-project/other-model")
        self.assertEqual(docs["PersesDashboard"]["metadata"]["namespace"], "redhat-ods-monitoring")
        self.assertIn("$application", output)
        for model in ("../shared", "a/b/c", "-n", "a/", "bad name", "granite"):
            self.install("--maas-model", model, "--preview", "apps.test.invalid", success=False)
        self.install("--maas-model", success=False)
        self.install("--maas-model", "granite", "--maas-model", "other", success=False)
        self.install("--cleanup", "--maas-model", "granite", success=False)
        self.assertFalse((self.tmp / "namespace-sandbox").exists())

    def test_reuse_gateway_override_requires_opt_in_and_preserves_other_endpoints(self):
        self.install("--set-model-endpoint", success=False)
        self.env["REUSE_ENDPOINT"] = "https://lb.invalid/"
        self.install("--maas-model", "granite", success=False)
        args = ("--maas-model", "shared/granite", "--set-model-endpoint")
        self.env["REUSE_OVERRIDE"] = "https://lb.invalid/"
        self.install(*args, success=False)
        del self.env["REUSE_OVERRIDE"]
        for url in ("https://lb.invalid.evil.example/", "https://lb.invalid/model", "http://lb.invalid"):
            self.env["REUSE_ENDPOINT"] = url
            self.install(*args, success=False)
        self.assertFalse((self.tmp / "model-override").exists())
        self.assertFalse((self.tmp / "namespace-sandbox").exists())

    def test_endpoint_first_published_after_grants(self):
        self.env["LATE_ENDPOINT"] = "https://lb.invalid"
        self.install("--maas-model=shared/granite", "--set-model-endpoint")
        self.assertEqual((self.tmp / "model-override").read_text(), "https://maas.apps.test.invalid")
        waits = (self.tmp / "waits").read_text()
        self.assertLess(waits.index("=Ready maasmodelref/"), waits.index("jsonpath={.status.endpoint}"))
        self.assertTrue((self.tmp / "helm-values").exists())

    def test_late_endpoint_requires_approval_and_can_resume(self):
        self.env["LATE_ENDPOINT"] = "https://lb.invalid"
        self.install("--maas-model=shared/granite", success=False)
        self.assertIn("--set-model-endpoint", self.stderr)
        self.assertIn("https://lb.invalid", self.stderr)
        self.assertFalse((self.tmp / "model-override").exists())
        self.assertFalse((self.tmp / "helm-values").exists())
        self.install("--maas-model", "shared/granite", "--set-model-endpoint")
        self.assertTrue((self.tmp / "helm-values").exists())

    def test_late_unrelated_endpoint_is_never_patched(self):
        self.env["LATE_ENDPOINT"] = "https://lb.invalid.evil.example"
        self.install("--maas-model=shared/granite", "--set-model-endpoint", success=False)
        self.assertIn("unknown host", self.stderr)
        self.assertFalse((self.tmp / "model-override").exists())
        self.assertFalse((self.tmp / "helm-values").exists())

    def test_reuse_gateway_override_rerun_and_cleanup(self):
        self.env["REUSE_ENDPOINT"] = "https://lb.invalid/"
        self.install("--maas-model", "granite", "--set-model-endpoint")
        override = self.tmp / "model-override"
        self.assertEqual(override.read_text(), "https://maas.apps.test.invalid")
        self.assertIn("jsonpath={.status.endpoint}=https://maas.apps.test.invalid", (self.tmp / "waits").read_text())
        self.install("--maas-model", "shared/granite", "--set-model-endpoint")
        self.install("--cleanup")
        self.assertEqual(override.read_text(), "https://maas.apps.test.invalid")

    def test_reuse_model_with_dashboard_upgrade_and_cleanup(self):
        self.env["NO_PERSES"] = "1"
        self.install("--maas-model", "granite", "--skip-dashboard", "--replace-oidc")
        self.assertFalse(list(self.tmp.glob("persesdashboard-*")))
        self.assertFalse(list(self.tmp.glob("llminferenceservice-*")))
        self.assertFalse(list(self.tmp.glob("maasmodelref-*")))
        self.assertFalse((self.tmp / "gateway").exists())
        for grant in ("maassubscription-frontend-apps-subscription", "maasauthpolicy-frontend-apps-sandbox"):
            ref, = self.read(grant)["spec"]["modelRefs"]
            self.assertEqual((ref["namespace"], ref["name"]), ("shared", "granite"))
        endpoint = "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"
        self.assertEqual(self.read("secret-chatbot-web-config")["data"][endpoint], "")
        # Older installations lack the lookup even when the deployed image supports it.
        web = self.read("secret-chatbot-web-config")
        expected_lookup = web["data"].pop("MAAS_QUOTA_LOOKUP")
        (self.tmp / "secret-chatbot-web-config").write_text(json.dumps(web))
        mobile = self.read("secret-chatbot-mobile-config")
        mobile["data"][endpoint] = base64.b64encode(b"https://custom.example.com/v1/metrics").decode()
        (self.tmp / "secret-chatbot-mobile-config").write_text(json.dumps(mobile))
        del self.env["NO_PERSES"]
        self.install("--maas-model", "shared/granite")
        dashboard = self.tmp / "persesdashboard-dashboard-5-maas-application-usage-admin"
        self.assertTrue(dashboard.exists())
        self.assertEqual(self.read("secret-chatbot-mobile-config"), mobile)
        self.assertEqual(self.read("secret-chatbot-web-config")["data"]["MAAS_QUOTA_LOOKUP"], expected_lookup)
        self.assertIn(b"redhat-ods-monitoring.svc:4318/v1/metrics",
                      base64.b64decode(self.read("secret-chatbot-web-config")["data"][endpoint]))
        waits = (self.tmp / "waits").read_text()
        self.assertIn("rollout restart deployment/chatbot-web", waits)
        self.assertNotIn("rollout restart deployment/chatbot-mobile", waits)
        self.install("--cleanup")
        self.assertTrue(dashboard.exists())
        self.assertFalse((self.tmp / "maassubscription-frontend-apps-subscription").exists())

    def test_reuse_rejects_missing_ambiguous_unhealthy_and_missing_dashboard(self):
        self.install("--maas-model", "missing", success=False)
        for setting in ("AMBIGUOUS", "UNREADY", "NO_PERSES"):
            self.env[setting] = "1"
            self.install("--maas-model", "granite", success=False)
            del self.env[setting]
        self.assertFalse((self.tmp / "namespace-sandbox").exists())
        self.assertFalse((self.tmp / "tenant").exists())

    def test_upgrade_quota_lookup_preserves_other_routes_and_custom_service(self):
        args = ("--maas-model", "shared/granite", "--skip-dashboard")
        self.install(*args)
        key = "MAAS_QUOTA_LOOKUP"
        web, mobile = "secret-chatbot-web-config", "secret-chatbot-mobile-config"
        def configure(name, settings):
            secret = self.read(name)
            secret["data"][key] = base64.b64encode(json.dumps(settings).encode()).decode()
            (self.tmp / name).write_text(json.dumps(secret))
            return secret
        lookup = json.loads(base64.b64decode(self.read(web)["data"][key]))
        lookup["routes"] = {"shared/granite": "shared/old", "other/model": "other/route"}
        configure(web, lookup)
        custom = configure(mobile, {**lookup, "baseUrl": "https://custom.example.com"})
        self.install(*args)
        lookup["routes"]["shared/granite"] = "shared/granite-route"
        self.assertEqual(json.loads(base64.b64decode(self.read(web)["data"][key])), lookup)
        self.assertEqual(self.read(mobile), custom)
        waits = (self.tmp / "waits").read_text()
        self.assertIn("rollout restart deployment/chatbot-web", waits)
        self.assertNotIn("rollout restart deployment/chatbot-mobile", waits)

    def test_install_and_rerun(self):
        self.env["MAAS_TOKENS_PER_MINUTE"] = "5000"
        self.install("--maas-model", "shared/granite")
        self.assertTrue((self.tmp / "persesdashboard-dashboard-5-maas-application-usage-admin").exists())
        self.assertFalse(list(self.tmp.glob("maasmodelref-*")))
        labels = self.read("namespace-sandbox")["metadata"]["labels"]
        self.assertEqual(labels["opendatahub.io/dashboard"], "true")
        self.assertFalse(any("gateway" in key for key in labels))
        waits = (self.tmp / "waits").read_text()
        self.assertIn("--for=jsonpath={.status.phase}=Ready maasmodelref/granite", waits)
        self.assertEqual(waits.count("--for=jsonpath={.status.phase}=Active"), 2)
        self.assertIn("maassubscriptions.maas.opendatahub.io/frontend-apps-subscription", waits)
        self.assertIn("maasauthpolicies.maas.opendatahub.io/frontend-apps-sandbox", waits)
        self.assertLess(waits.rindex("=Active"), waits.index("=Ready maasmodelref/"))
        model_ref = self.read("maassubscription-frontend-apps-subscription")["spec"]["modelRefs"][0]
        self.assertEqual(model_ref["tokenRateLimits"][0]["limit"], 5000)
        subscription = self.read("subscription-rhbk-operator")["spec"]
        self.assertEqual(subscription["channel"], "stable-v26.6")
        self.assertEqual(subscription["source"], "redhat-operators")
        self.assertEqual(self.read("tenant")["oidc"], {"clientId": "maas", "issuerUrl": ISSUER, "ttl": 300})
        initial = {f.name: f.read_bytes() for f in self.tmp.glob("secret-*")}
        self.assertEqual(len(initial), 5)
        password = self.read("secret-ai-apps-test-users")["data"]["password"]
        self.assertEqual(base64.b64decode(password), b"openshift")
        source = self.read("secret-ai-apps-client-secrets")["data"]
        self.assertEqual(len(set(source.values())), 3)
        for name in ("chatbot-web", "chatbot-mobile"):
            data = self.read("secret-" + name + "-config")["data"]
            self.assertTrue(source["MAAS_CLIENT_SECRET"] == data["MAAS_CLIENT_SECRET"])
            self.assertTrue(source[name.upper().replace("-", "_") + "_CLIENT_SECRET"] == data["CHATBOT_CLIENT_SECRET"])
            url = "https://" + self.read("helm-values")["applications"][name]["host"]
            self.assertEqual(url, f"https://{name}-sandbox.apps.test.invalid")
            self.assertEqual(base64.b64decode(data["APP_ORIGIN"]).decode(), url)
            settings = {k: base64.b64decode(v).decode() for k, v in data.items()}
            self.assertEqual(json.loads(settings["MAAS_QUOTA_LOOKUP"]), {
                "baseUrl": "http://limitador-limitador.kuadrant-system.svc:8080",
                "subscriptionNamespace": "models-as-a-service",
                "routes": {"shared/granite": "shared/granite-route"}})
            self.assertTrue(settings["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"].endswith(":4318/v1/metrics"))
            subprocess.run(["node", "--input-type=module", "-e",
                            "import {configFromEnv} from './maas-playground-app/config.js'; import fs from 'node:fs'; "
                            "configFromEnv(JSON.parse(fs.readFileSync(0, 'utf8')))"],
                           cwd=ROOT, input=json.dumps(settings), text=True, check=True)
        project = self.read("namespace-sandbox")
        project["metadata"]["labels"]["opendatahub.io/dashboard"] = "false"
        (self.tmp / "namespace-sandbox").write_text(json.dumps(project))
        self.install("--maas-model", "shared/granite")
        self.assertEqual(self.read("namespace-sandbox")["metadata"]["labels"]["opendatahub.io/dashboard"], "true")
        self.assertTrue(all((self.tmp / f).read_bytes() == contents for f, contents in initial.items()))
        unrelated = self.tmp / "maassubscription-other"
        unrelated.write_text("{}")
        self.install("--cleanup")
        self.assertFalse((self.tmp / "maassubscription-frontend-apps-subscription").exists())
        self.assertFalse((self.tmp / "maasauthpolicy-frontend-apps-sandbox").exists())
        self.assertTrue(unrelated.exists())

    def test_governance_timeout_and_invalid_endpoint_stop_chatbots(self):
        self.env["FAIL_WAIT"] = "=Ready maasmodelref/"
        result = subprocess.run([ROOT / "install.sh", "sandbox", "--maas-model", "shared/granite"], env=self.env,
                                text=True, capture_output=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GovernanceAttached=False (NoPairingFound)", result.stderr)
        self.assertTrue((self.tmp / "maassubscription-frontend-apps-subscription").exists())
        self.assertTrue((self.tmp / "maasauthpolicy-frontend-apps-sandbox").exists())
        self.assertFalse((self.tmp / "helm-values").exists())
        del self.env["FAIL_WAIT"]
        self.env["REUSE_ENDPOINT"] = "https://unrelated.invalid/"
        self.install("--maas-model", "shared/granite", success=False)
        self.assertFalse((self.tmp / "helm-values").exists())

    def test_webhook_recovers_for_each_maas_resource(self):
        self.env["MOCK_WEBHOOK"] = "recover"
        self.install("--maas-model", "shared/granite")
        for kind in ("MaaSSubscription", "MaaSAuthPolicy"):
            self.assertEqual(self.read("attempts-" + kind), 2)
        self.assertTrue((self.tmp / "helm-values").exists())

    def test_webhook_outage_is_bounded(self):
        self.env["MOCK_WEBHOOK"] = "down"
        self.install("--maas-model", "shared/granite", success=False)
        self.assertEqual(self.read("attempts-MaaSSubscription"), 13)
        self.assertFalse((self.tmp / "helm-values").exists())

    def test_webhook_denial_is_final(self):
        self.env["MOCK_WEBHOOK"] = "reject"
        self.install("--maas-model", "shared/granite", success=False)
        self.assertEqual(self.read("attempts-MaaSSubscription"), 1)
        self.assertFalse((self.tmp / "helm-values").exists())

    def test_existing_grants_move_only_after_replacement_ready(self):
        self.mock_project()
        grants = ["maassubscription-frontend-apps-subscription", "maasauthpolicy-qwen-sandbox"]
        old = {"metadata": {"labels": {"app.kubernetes.io/managed-by": "maas-chatbot-setup",
                                       "app.kubernetes.io/instance": "sandbox"}},
               "spec": {"modelRefs": [{"name": "qwen25-05b-vllm", "namespace": "sandbox"}]}}
        for name in grants:
            (self.tmp / name).write_text(json.dumps(old))
        self.env["UNREADY"] = "1"
        self.install("--maas-model", "shared/granite", success=False)
        for name in grants:
            self.assertEqual(self.read(name), old)
        del self.env["UNREADY"]
        self.install("--maas-model", "shared/granite")
        for name in grants:
            self.assertEqual(self.read(name)["spec"]["modelRefs"][0]["name"], "granite")

        self.assertFalse((self.tmp / "maasauthpolicy-frontend-apps-sandbox").exists())
        self.install("--cleanup")
        self.assertFalse((self.tmp / "maasauthpolicy-qwen-sandbox").exists())

    def test_refuse_subscription_owned_by_another_project(self):
        project = self.mock_project()
        path = self.tmp / "maassubscription-frontend-apps-subscription"
        other = {"metadata": {"labels": {"app.kubernetes.io/managed-by": "maas-chatbot-setup",
                                         "app.kubernetes.io/instance": "other"}},
                 "spec": {"modelRefs": [{"name": "granite", "namespace": "other"}]}}
        path.write_text(json.dumps(other))
        tenant = {"oidc": {"issuerUrl": ISSUER, "clientId": "maas"}}
        (self.tmp / "tenant").write_text(json.dumps(tenant))
        self.install("--maas-model", "shared/granite", success=False)
        self.install("--cleanup", success=False)
        self.assertEqual(self.read(path.name), other)
        self.assertEqual(self.read("tenant"), tenant)
        self.assertTrue(project.exists())

    def test_refuse_foreign_policy_and_invalid_quota(self):
        self.env["MAAS_TOKENS_PER_MINUTE"] = "0"
        self.install("--preview", "apps.test.invalid", "--maas-model", "shared/granite", success=False)
        del self.env["MAAS_TOKENS_PER_MINUTE"]
        project = self.mock_project()
        (self.tmp / "maasauthpolicy-qwen-sandbox").write_text('{"metadata":{"labels":{}}}')
        self.install("--maas-model", "shared/granite", success=False)
        self.install("--cleanup", success=False)
        self.assertTrue(project.exists())
        self.assertFalse((self.tmp / "tenant").exists())

    def test_project_length_and_standalone_defaults(self):
        for size in (48, 49):
            result = subprocess.run([ROOT / "install.sh", "a" * size, "--maas-model", "shared/granite", "--preview", "apps.test.invalid"],
                                    env=self.env, capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, size == 48)
        standalone = subprocess.check_output(["helm", "template", "ai-apps-import", ROOT / "openshift/ai-apps-realm"],
                                             env=self.env, text=True)
        spec = yaml.safe_load(standalone)["spec"]
        self.assertNotIn("DEMO_USER_PASSWORD", spec["placeholders"])
        self.assertEqual(len(spec["realm"]["users"]), 2)

    def test_conflicts_and_legacy_api(self):
        self.env["CONFLICT"] = "1"
        self.install("--maas-model", "shared/granite", success=False)
        del self.env["CONFLICT"]
        self.env["LEGACY"] = "1"
        (self.tmp / "tenant").write_text('{"externalOIDC":{"issuerUrl":"https://other.invalid","clientId":"other"}}')
        self.install("--maas-model", "shared/granite", success=False)
        self.assertFalse((self.tmp / "namespace-sandbox").exists())
        self.install("--replace-oidc", "--maas-model", "shared/granite")
        self.assertEqual(self.read("subscription-rhbk-operator")["spec"]["channel"], "stable-v26.6")
        self.assertEqual(self.read("tenant")["externalOIDC"], {"clientId": "maas", "issuerUrl": ISSUER})


if __name__ == "__main__":
    unittest.main()
