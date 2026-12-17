"""Offline stand-ins for the commands that would otherwise reach OpenShift."""
import base64
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlencode, urlsplit

import yaml

tool, *args = sys.argv[1:]
root = Path(os.environ["MOCK_DIR"])
issuer = "https://keycloak-sandbox.apps.test.invalid/realms/ai-apps"
field = "externalOIDC" if os.getenv("LEGACY") else "oidc"


def emit(data):
    print(json.dumps(data))
    sys.exit(0)


if tool == "helm":
    assert args[:2] == ["upgrade", "--install"]
    (root / "helm-values").write_text(sys.stdin.read())
    sys.exit(0)
if tool == "curl":
    url = args[-1]
    if url == issuer + "/.well-known/openid-configuration":
        emit({"issuer": issuer})
    if url.endswith("/auth/login"):
        origin = url.removesuffix("/auth/login")
        print(issuer + "/protocol/openid-connect/auth?" + urlencode({
            "client_id": urlsplit(url).hostname.split(".")[0].removesuffix("-sandbox"),
            "redirect_uri": origin + "/auth/callback"
        }), end="")
    else:
        assert url.endswith("/healthz")
    sys.exit(0)

assert tool == "oc"
override_file = root / "model-override"


def existing_ref():
    ref = json.loads(Path(__file__).with_name("existing-model.json").read_text())
    if os.getenv("REUSE_ENDPOINT"):
        ref["status"]["endpoint"] = os.environ["REUSE_ENDPOINT"]
    if os.getenv("LATE_ENDPOINT"):
        ref["spec"]["modelRef"] = {"kind": "ExternalModel", "name": "granite"}
        if paired:
            ref["status"]["endpoint"] = os.environ["LATE_ENDPOINT"]
        else:
            del ref["status"]["endpoint"]
            ref["status"].update(phase="Pending", conditions=[{"type": "RuntimeReady", "status": "True"}])
    if os.getenv("REUSE_OVERRIDE"):
        ref["spec"]["endpointOverride"] = os.environ["REUSE_OVERRIDE"]
    if override_file.exists():
        ref["spec"]["endpointOverride"] = ref["status"]["endpoint"] = override_file.read_text()
    return ref


if args[:2] == ["-n", "shared"]:
    assert args[2] in ("get", "wait")
    assert "granite" in " ".join(args)
    if args[2] == "get":
        if args[3] == "maasmodelref/granite" and os.getenv("FAIL_WAIT"):
            emit({"status": {"phase": "Pending", "conditions": [
                {"type": "GovernanceAttached", "status": "False", "reason": "NoPairingFound",
                 "message": "Awaiting governance pairing"}]}})
        emit(existing_ref())
    args = args[2:]
elif args[0] == "-n":
    assert args[1] == ("models-as-a-service" if any(
        a.startswith(("maassubscriptions.", "maasauthpolicies.")) for a in args) else "sandbox")
    args = args[2:]
verb, kind = args[:2]
def targets_model(filename):
    path = root / filename
    return path.exists() and json.loads(path.read_text())["spec"]["modelRefs"][0]["name"] == "granite"


paired = targets_model("maassubscription-frontend-apps-subscription") and any(
    targets_model("maasauthpolicy-" + name) for name in ("frontend-apps-sandbox", "qwen-sandbox"))
assert not any(term in " ".join(args).lower() for term in
               ("externalmodel", "llminferenceservice", "inferencepool", "serviceentries.networking.istio.io", "openshift-ai-inference"))
if verb == "whoami":
    print("https://api.test.invalid")
elif verb == "get" and kind == "ingresses.config/cluster":
    print("apps.test.invalid")
elif verb == "get" and kind == "maasmodelrefs.maas.opendatahub.io":
    ref = existing_ref()
    if os.getenv("UNREADY"):
        ref["status"]["phase"] = "Pending"
    if "-A" in args:
        refs = [ref]
        if os.getenv("AMBIGUOUS"):
            refs.append({**ref, "metadata": {"name": "granite", "namespace": "other"}})
        emit({"items": refs})
    assert args[2:5] == ["granite", "-n", "shared"]
    emit(ref)
elif verb == "patch" and kind == "maasmodelrefs.maas.opendatahub.io":
    assert args[2:7] == ["granite", "-n", "shared", "--type=json", "-p"]
    assert not override_file.exists()
    patch = json.loads(args[-1])
    assert patch == [
        {"op": "test", "path": "/metadata/uid", "value": "ref-uid"},
        {"op": "test", "path": "/metadata/resourceVersion", "value": "12"},
        {"op": "add", "path": "/spec/endpointOverride", "value": "https://maas.apps.test.invalid"},
    ]
    override_file.write_text(patch[-1]["value"])
elif verb == "get" and kind == "persesdashboards.perses.dev":
    assert args[3:5] == ["-n", "redhat-ods-monitoring"]
    path = root / ("persesdashboard-" + args[2])
    if path.exists():
        print(path.read_text())
elif verb == "patch" and kind == "secret":
    path = root / ("secret-" + args[2])
    obj = json.loads(path.read_text())
    patch = json.loads(args[-1])
    assert patch["data"] and set(patch["data"]) <= {"OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "MAAS_QUOTA_LOOKUP"}
    obj["data"].update(patch["data"])
    path.write_text(json.dumps(obj))
elif verb == "get" and kind == "gateway.gateway.networking.k8s.io":
    assert args[2:5] == ["maas-default-gateway", "-n", "openshift-ingress"]
    emit({"status": {"addresses": [{"type": "Hostname", "value": "lb.invalid"}]}})
elif verb == "get" and kind == "crd":
    if args[2] == "persesdashboards.perses.dev":
        if os.getenv("NO_PERSES"):
            sys.exit("Missing Perses")
    elif field == "oidc":
        print("crd/aitenants.maas.opendatahub.io")
elif verb == "label":
    assert args[1:3] == ["namespace", "sandbox"]
    assert args[-1] == "--overwrite"
    path = root / "namespace-sandbox"
    namespace = json.loads(path.read_text())
    namespace["metadata"]["labels"].update(arg.split("=", 1) for arg in args[3:-1])
    path.write_text(json.dumps(namespace))
elif kind.startswith(("maassubscriptions.", "maasauthpolicies.")):
    assert args[2:4] == ["-n", "models-as-a-service"]
    path = root / {
        "maassubscriptions.maas.opendatahub.io/frontend-apps-subscription": "maassubscription-frontend-apps-subscription",
        "maasauthpolicies.maas.opendatahub.io/qwen-sandbox": "maasauthpolicy-qwen-sandbox",
        "maasauthpolicies.maas.opendatahub.io/frontend-apps-sandbox": "maasauthpolicy-frontend-apps-sandbox",
    }[kind]
    if verb == "get":
        if path.exists():
            print(path.read_text())
    else:
        assert verb == "delete"
        path.unlink()
elif kind in ("aitenants.maas.opendatahub.io", "tenants.maas.opendatahub.io"):
    assert args[1:5] == (["aitenants.maas.opendatahub.io", "models-as-a-service", "-n", "ai-tenants"]
                         if field == "oidc" else
                         ["tenants.maas.opendatahub.io", "default-tenant", "-n", "models-as-a-service"])
    tenant = root / "tenant"
    if verb == "get":
        if "--ignore-not-found" in args and not tenant.exists():
            sys.exit(0)
        emit({"metadata": {"resourceVersion": "7"}, "spec": json.loads(tenant.read_text()) if tenant.exists() else {}})
    assert verb == "patch"
    test, change = json.loads(args[-1])
    assert test == {"op": "test", "path": "/metadata/resourceVersion", "value": "7"}
    assert change["path"] == "/spec/" + field
    spec = json.loads(tenant.read_text()) if tenant.exists() else {}
    if change["op"] == "remove":
        if os.getenv("PATCH_CONFLICT"):
            sys.exit("Tenant resource version changed")
        del spec[field]
    else:
        assert change["op"] == "add"
        spec[field] = change["value"]
    tenant.write_text(json.dumps(spec))
elif verb == "delete":
    assert args[1:3] == ["namespace", "sandbox"]
    assert "--wait=true" in args
    (root / "namespace-sandbox").unlink()
elif verb == "get" and kind == "routes.route.openshift.io":
    emit({"items": [{"metadata": {"namespace": "other"}, "spec": {"host": "chatbot-web-sandbox.apps.test.invalid"}}]
          if os.getenv("CONFLICT") else []})
elif verb in ("apply", "create"):
    for doc in yaml.safe_load_all(sys.stdin):
        name = doc["metadata"]["name"]
        if doc["kind"] in ("MaaSSubscription", "MaaSAuthPolicy") and os.getenv("MOCK_WEBHOOK"):
            counter = root / ("attempts-" + doc["kind"])
            attempts = int(counter.read_text()) + 1 if counter.exists() else 1
            counter.write_text(str(attempts))
            mode = os.environ["MOCK_WEBHOOK"]
            if mode == "reject":
                sys.exit('admission webhook "vmaassubscription.kb.io" denied the request')
            if mode == "down" or attempts == 1:
                sys.exit(f'failed calling webhook "v{doc["kind"].lower()}.kb.io": failed to call webhook: '
                         'no endpoints available for service "maas-controller-webhook-service"')
        if doc["kind"] in ("MaaSSubscription", "MaaSAuthPolicy"):
            assert args[1:3] == ["-n", "models-as-a-service"]
            ref, = doc["spec"]["modelRefs"]
            assert (ref["namespace"], ref["name"]) == ("shared", "granite")
        if doc["kind"] == "PersesDashboard":
            assert args[1:3] == ["-n", "redhat-ods-monitoring"]
            assert (root / "helm-values").exists()
        path = root / (doc["kind"].lower() + "-" + name)
        assert doc["kind"] not in ("ExternalModel", "ExternalProvider", "MaaSModelRef", "LLMInferenceService",
                                   "InferenceService", "InferencePool", "HTTPRoute", "Gateway")
        if doc["kind"] == "Subscription":
            namespace = json.loads((root / "namespace-sandbox").read_text())
            assert namespace["metadata"]["labels"]["opendatahub.io/dashboard"] == "true"
            assert not any("gateway" in key for key in namespace["metadata"]["labels"])
        assert verb != "create" or not path.exists()
        if doc["kind"] == "Secret":
            doc["data"] = {k: base64.b64encode(v.encode()).decode() for k, v in doc.pop("stringData").items()}
        path.write_text(json.dumps(doc))
elif verb == "get" and kind.startswith("subscription."):
    print("rhbk-operator.v26.6.10-opr.1")
elif verb == "get" and kind in ("namespace", "secret", "pvc", "keycloakrealmimport"):
    path = root / (("persistentvolumeclaim" if kind == "pvc" else kind) + "-" + args[2])
    if path.exists():
        if args[-1] == "name":
            print(args[2])
        elif kind == "keycloakrealmimport":
            emit({"status": {"conditions": [{"type": "Done", "status": "True"},
                                              {"type": "HasErrors", "status": "False"}]}})
        else:
            print(path.read_text())
elif verb in ("wait", "rollout"):
    if "maasmodelref/granite" in args and kind == "--for=jsonpath={.status.phase}=Ready":
        assert paired, "MaaSModelRef cannot be Ready without both grants"
    if kind == "--for=jsonpath={.status.phase}=Active":
        assert paired, "Apply both grants before waiting for either"
    with (root / "waits").open("a") as log:
        print(" ".join(args), file=log)
    if os.getenv("FAIL_WAIT") and os.environ["FAIL_WAIT"] in " ".join(args):
        sys.exit(1)
else:
    raise AssertionError(args)
