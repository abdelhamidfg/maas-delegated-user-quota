#!/usr/bin/env python3
"""Copy only the three existing OIDC credentials needed by the realm import."""
import argparse
import base64
import json
import subprocess
import sys

def read_client(namespace, app):
    fields = ["CHATBOT_CLIENT_ID", "CHATBOT_CLIENT_SECRET", "MAAS_CLIENT_ID", "MAAS_CLIENT_SECRET"]
    template = "|".join(
        '{{index .data "' + field + '"}}' for field in fields
    )
    output = subprocess.check_output([
        "oc", "get", "secret", app + "-config", "-n", namespace, "-o", "go-template=" + template
    ], text=True)
    encoded = output.strip().split("|")
    if len(encoded) != len(fields) or any(not v or v == "<no value>" for v in encoded):
        raise SystemExit(f"Missing client settings in {app}-config.")
    client_id, client_secret, maas_id, maas_secret = [base64.b64decode(v, validate=True) for v in encoded]
    if client_id != app.encode() or maas_id != b"maas":
        raise SystemExit(f"Unexpected client IDs in {app}-config.")
    for secret in (client_secret, maas_secret):
        if not secret.strip(b"* ") or secret.startswith(b"REPLACE_"):
            raise SystemExit(f"Invalid or masked credential in {app}-config.")
    return encoded[1], encoded[3]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-namespace", default="models-as-a-service")
    parser.add_argument("--keycloak-namespace", default="keycloak")
    parser.add_argument("--secret-name", default="ai-apps-client-secrets")
    parser.add_argument("--dry-run", action="store_true", help="Check source settings without writing a Secret")
    args = parser.parse_args()
    web, maas = read_client(args.app_namespace, "chatbot-web")
    mobile, other_maas = read_client(args.app_namespace, "chatbot-mobile")
    if maas != other_maas:
        raise SystemExit("The two deployments have different MaaS credentials. Resolve this before importing.")
    if args.dry_run:
        print("Both client IDs and all three credentials are present. The MaaS credentials match.")
        return
    obj = {
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": args.secret_name, "namespace": args.keycloak_namespace},
        "data": {
            "CHATBOT_WEB_CLIENT_SECRET": web,
            "CHATBOT_MOBILE_CLIENT_SECRET": mobile,
            "MAAS_CLIENT_SECRET": maas,
        },
    }
    # Create only. Never place credentials in arguments, Helm release state or files.
    result = subprocess.run(
        ["oc", "create", "-n", args.keycloak_namespace, "-f", "-", "-o", "name"],
        input=json.dumps(obj), text=True, stderr=subprocess.PIPE,
    )
    if result.returncode:
        sys.exit("Secret creation failed. Check namespace, permissions and whether the Secret already exists.")


if __name__ == "__main__":
    main()
