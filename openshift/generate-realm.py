#!/usr/bin/env python3
"""Render matching Keycloak and chatbot manifests for a new environment, offline."""
import argparse
import os
from pathlib import Path
import re
import secrets
import subprocess
from urllib.parse import urlsplit

try:
    import yaml
except ImportError:
    raise SystemExit("Install PyYAML in your Python environment with python3 -m pip install PyYAML")


ROOT = Path(__file__).resolve().parents[1]
APPS = ("chatbot-web", "chatbot-mobile")


def origin(url, suffix=""):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path != suffix or parsed.query or parsed.fragment
            or "*" in url or "\\" in url or any(c.isspace() for c in url)):
        raise SystemExit(f"Expected an HTTPS origin ending in '{suffix}'. Check the target URLs.")
    return f"https://{parsed.netloc}"


def secret(name, namespace, values):
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": name, "namespace": namespace}, "stringData": values}


def render(args):
    raw = subprocess.check_output([
        "helm", "template", "ai-apps-import", str(ROOT / "openshift/ai-apps-realm"),
        "--namespace", args.keycloak_namespace, "-f", str(args.values),
    ])
    realm = yaml.safe_load(raw)
    realm["metadata"]["labels"].pop("app.kubernetes.io/managed-by")
    spec = realm["spec"]
    clients = {c["clientId"]: c for c in spec["realm"]["clients"]}
    issuer = args.issuer.rstrip("/")
    origin(issuer, urlsplit(issuer).path)
    if not issuer.endswith("/realms/ai-apps"):
        raise SystemExit("Use the target HTTPS issuer ending in /realms/ai-apps.")
    maas = clients["maas"]["webOrigins"]
    if len(maas) != 1:
        raise SystemExit("Set exactly one HTTPS web origin for maas in the values file.")
    maas_url = origin(maas[0])
    defaults = dict(line.split("=", 1) for line in
                    (ROOT / "openshift/.env.example").read_text().splitlines()
                    if line and not line.startswith("#"))
    credentials = {name: secrets.token_hex(32) for name in (*APPS, "maas")}
    kc_secrets = {}
    for name, value in credentials.items():
        client = clients[name]
        placeholder = client["secret"]
        ref = spec["placeholders"][placeholder[2:-1]]["secret"]
        if args.inline:
            client["secret"] = value
            del spec["placeholders"][placeholder[2:-1]]
        else:
            fields = kc_secrets.setdefault(ref["name"], {})
            if ref["key"] in fields:
                raise SystemExit("Each Keycloak client requires a distinct Secret key.")
            fields[ref["key"]] = value
    if not spec["placeholders"]:
        del spec["placeholders"]

    app_secrets = []
    for app in APPS:
        client = clients[app]
        redirects = client["redirectUris"]
        if len(redirects) != 1:
            raise SystemExit(f"Set one /auth/callback URL for {app}.")
        url = origin(redirects[0], "/auth/callback")
        if client["attributes"]["post.logout.redirect.uris"] != url + "/":
            raise SystemExit(f"Set the logout URI for {app} to its origin with a trailing slash.")
        settings = dict(defaults, APP_NAME=app, APP_ORIGIN=url, OIDC_ISSUER=issuer,
                        CHATBOT_CLIENT_ID=app, CHATBOT_CLIENT_SECRET=credentials[app],
                        MAAS_BASE_URL=maas_url, MAAS_CLIENT_ID="maas",
                        MAAS_CLIENT_SECRET=credentials["maas"])
        app_secrets.append(secret(app + "-config", args.app_namespace, settings))
    if app_secrets[0]["stringData"]["APP_ORIGIN"] == app_secrets[1]["stringData"]["APP_ORIGIN"]:
        raise SystemExit("The two chatbot Routes must be distinct.")
    files = {"realm-import.yaml": [realm], "app-secrets.yaml": app_secrets}
    if kc_secrets:
        files["realm-secrets.yaml"] = [secret(name, args.keycloak_namespace, fields)
                                       for name, fields in kc_secrets.items()]
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", required=True, help="New directory under .generated/")
    parser.add_argument("--values", required=True, type=Path, help="Target realm Helm values")
    parser.add_argument("--issuer", required=True, help="HTTPS Keycloak issuer for ai-apps")
    parser.add_argument("--app-namespace", default="models-as-a-service")
    parser.add_argument("--keycloak-namespace", default="keycloak")
    parser.add_argument("--inline", action="store_true",
                        help="Demo only. Write literal credentials into the import CR.")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", args.environment):
        parser.error("Use an environment name with letters, numbers, underscores or hyphens.")
    output = ROOT / ".generated" / args.environment
    os.umask(0o077)
    if output.parent.is_symlink():
        parser.error("The .generated directory cannot be a symbolic link.")
    if output.exists():
        parser.error("Environment already exists. Reuse the original files to avoid rotating secrets.")
    files = render(args)
    output.mkdir(parents=True, exist_ok=False)
    for filename, documents in files.items():
        with (output / filename).open("x", encoding="utf-8") as handle:
            yaml.safe_dump_all(documents, handle, sort_keys=False)
    if args.inline:
        print("Warning: anyone with read access to the import CR can see the client secrets.")
    print(f"Created private files under {output}. No cluster changes made.")


if __name__ == "__main__":
    main()
