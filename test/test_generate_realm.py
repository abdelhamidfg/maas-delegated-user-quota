"""Run with python3 test/test_generate_realm.py from a checkout with Helm and PyYAML."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


class RealmGeneration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / "openshift/ai-apps-realm", self.root / "openshift/ai-apps-realm")
        for name in (".env.example", "generate-realm.py"):
            shutil.copy(ROOT / "openshift" / name, self.root / "openshift")
        maas = "https://maas.apps.example.com"
        clients = {"maas": {"rootUrl": maas, "redirectUris": [maas + "/*"], "webOrigins": [maas]}}
        for name in ("chatbot-web", "chatbot-mobile"):
            origin = f"https://{name}-demo.apps.example.com"
            clients[name] = {
                "rootUrl": origin,
                "baseUrl": origin + "/",
                "redirectUris": [origin + "/auth/callback"],
                "webOrigins": [origin],
                "attributes": {"post.logout.redirect.uris": origin + "/"},
            }
        values = self.root / "realm-values.yaml"
        values.write_text(yaml.safe_dump({"clients": clients}), encoding="utf-8")
        self.command = [
            sys.executable, "openshift/generate-realm.py",
            "--values", str(values),
            "--issuer", "https://keycloak.apps.example.com/realms/ai-apps",
            "--app-namespace", "demo", "--keycloak-namespace", "kc",
        ]

    def test_generated_credentials(self):
        previous = set()
        for mode in ("inline", "references"):
            command = self.command + ["--environment", mode]
            if mode == "inline":
                command.append("--inline")
            log = subprocess.check_output(command, cwd=self.root, text=True)
            directory = self.root / ".generated" / mode
            for path in [directory, *directory.iterdir()]:
                self.assertEqual(path.stat().st_mode & 0o077, 0)
            realm = yaml.safe_load((directory / "realm-import.yaml").read_text())
            self.assertEqual(realm["metadata"]["namespace"], "kc")
            spec = realm["spec"]
            credentials = {c["clientId"]: c["secret"] for c in spec["realm"]["clients"] if "secret" in c}
            kc_file = directory / "realm-secrets.yaml"
            if mode == "inline":
                self.assertNotIn("placeholders", spec)
                self.assertFalse(kc_file.exists())
            else:
                kc = yaml.safe_load(kc_file.read_text())
                for name, placeholder in credentials.items():
                    ref = spec["placeholders"][placeholder[2:-1]]["secret"]
                    self.assertEqual(kc["metadata"]["name"], ref["name"])
                    credentials[name] = kc["stringData"][ref["key"]]
            self.assertEqual(len(set(credentials.values())), 3)
            for value in credentials.values():
                self.assertTrue(len(value) == 64 and value not in previous and value not in log)
                previous.add(value)
            app_file = directory / "app-secrets.yaml"
            original = app_file.read_bytes()
            apps = list(yaml.safe_load_all(original))
            self.assertEqual(len(apps), 2)
            for app in apps:
                settings = app["stringData"]
                name = settings["APP_NAME"]
                self.assertEqual(app["metadata"], {"name": name + "-config", "namespace": "demo"})
                self.assertEqual(settings["APP_ORIGIN"], f"https://{name}-demo.apps.example.com")
                self.assertEqual(settings["MAAS_BASE_URL"], "https://maas.apps.example.com")
                self.assertTrue(settings["CHATBOT_CLIENT_SECRET"] == credentials[name])
                self.assertTrue(settings["MAAS_CLIENT_SECRET"] == credentials["maas"])
                subprocess.run(["node", "--input-type=module", "-e",
                    "import {configFromEnv} from './maas-playground-app/config.js'; import fs from 'node:fs'; "
                    "configFromEnv(JSON.parse(fs.readFileSync(0, 'utf8')))"],
                    input=json.dumps(settings), text=True, cwd=ROOT, check=True)
            retry = subprocess.run(command, cwd=self.root, capture_output=True)
            self.assertNotEqual(retry.returncode, 0)
            self.assertTrue(original == app_file.read_bytes())


if __name__ == "__main__":
    unittest.main()
