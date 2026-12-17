"""Render the quickstart locally and exercise Helm hooks with a simulated network."""
from pathlib import Path
import subprocess
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


def render(*args):
    return subprocess.check_output(["helm", "template", "maas-user-quota-demo", "./chart", *args],
                                   cwd=ROOT, text=True)


class QuickstartChart(unittest.TestCase):
    def test_plain_yaml_excludes_test_pods(self):
        resources = list(yaml.safe_load_all(render("--no-hooks")))
        self.assertEqual(resources, list(yaml.safe_load_all((ROOT / "openshift/quay.yaml").read_text())))
        self.assertEqual([r["kind"] for r in resources], ["Service"] * 2 + ["Deployment"] * 2 + ["Route"] * 2)

    def test_hook_uses_only_enabled_app_and_discovery_settings(self):
        output = render("--set", "applications.chatbot-mobile.enabled=false",
                        "--set", "applications.chatbot-web.existingSecret=web-settings",
                        "--set", "imagePullSecrets[0].name=private-registry",
                        "--show-only", "templates/test-model-access.yaml")
        pod, = yaml.safe_load_all(output)
        self.assertEqual(pod["metadata"]["annotations"]["helm.sh/hook"], "test")
        spec = pod["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(spec["imagePullSecrets"], [{"name": "private-registry"}])
        container, = spec["containers"]
        self.assertNotIn("envFrom", container)
        env = {item["name"]: item for item in container["env"]}
        self.assertEqual(env.pop("SERVICE")["value"], "chatbot-web")
        self.assertEqual(set(env), {"MAAS_BASE_URL", "NODE_EXTRA_CA_CERTS"})
        for key, entry in env.items():
            self.assertEqual(entry["valueFrom"]["secretKeyRef"],
                             {"name": "web-settings", "key": key, "optional": key == "NODE_EXTRA_CA_CERTS"})
        mock = """
          process.env.SERVICE = 'chatbot-web';
          process.env.MAAS_BASE_URL = 'https://maas.example.test/';
          const urls = ['http://chatbot-web:8080/healthz', 'https://maas.example.test/maas-api/v1/models'];
          globalThis.fetch = async (url, opts) => {
            if (urls.shift() !== url || opts.redirect !== 'manual' || opts.headers) throw Error('unexpected request');
            return new Response(null, {status: urls.length ? 200 : Number(process.argv[1])});
          };
        """
        for code in (200, 401, 403, 302, 503):
            script = mock + container["args"][0] + "\nif (urls.length) throw Error('missing request');"
            result = subprocess.run([*container["command"], script, str(code)], capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, code in (200, 401, 403), result.stderr)


if __name__ == "__main__":
    unittest.main()
