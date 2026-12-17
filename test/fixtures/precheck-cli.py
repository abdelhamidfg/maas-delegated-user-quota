"""Only local read operations are implemented. Record every request for assertions."""
import json
import os
from pathlib import Path
import sys

tool, *args = sys.argv[1:]
with Path(os.environ["PRECHECK_LOG"]).open("a") as log:
    print(tool, *args, file=log)
broken = os.getenv("BROKEN")
legacy = os.getenv("LEGACY")
ready = {"conditions": [{"type": "Ready", "status": "True"}]}
available = {"availableReplicas": 1, "conditions": [{"type": "Available", "status": "True"}]}
managed = {"managementState": "Managed"}


def emit(data):
    print(json.dumps(data) if isinstance(data, dict) else data)
    sys.exit(0)


def collection(*items):
    emit({"items": items})


def deployment(name):
    return {"metadata": {"name": name}, "status": available}


if tool == "curl":
    assert args[-1] == "https://maas.apps.test.invalid/maas-api/v1/models"
    assert "-k" not in args and "-L" not in args
    emit("503" if broken else "401")
assert tool == "oc"
if args[0] == "whoami":
    if os.getenv("NO_LOGIN"):
        sys.exit("Unauthorized")
    emit("https://api.test.invalid" if "--show-server" in args else "fake-user")
if args[:2] == ["auth", "can-i"]:
    if broken and (args[2] == "*" or args[2:4] == ["create", "maassubscriptions.maas.opendatahub.io"]):
        print("no")
        sys.exit(1)
    emit("yes")
assert args[0] == "get"
kind = args[1]
name = args[2] if not args[2].startswith("-") else ""
ns = args[args.index("-n") + 1] if "-n" in args else ""
api_ns = "redhat-ods-applications" if legacy else "redhat-ai-gateway-infra"
if kind == "crd":
    apis = ["gateways.gateway.networking.k8s.io", "gatewayclasses.gateway.networking.k8s.io",
            "httproutes.gateway.networking.k8s.io", "maasmodelrefs.maas.opendatahub.io",
            "maassubscriptions.maas.opendatahub.io", "maasauthpolicies.maas.opendatahub.io",
            "tokenratelimitpolicies.kuadrant.io", "authpolicies.kuadrant.io"]
    if not legacy:
        apis.append("aitenants.maas.opendatahub.io")
    if not os.getenv("NO_PERSES"):
        apis.append("persesdashboards.perses.dev")
    emit("\n".join(f"{api} v1 v1alpha1 v1alpha2" for api in apis))
if kind == "namespace" and name == "redhat-ods-monitoring":
    emit({"metadata": {"name": name}})
if kind == "service" and name == "data-science-collector-collector":
    emit({"spec": {"ports": [{"port": 4318}]}})
if kind == "persesdatasources.perses.dev":
    emit({"metadata": {"name": name}})
if kind == "maasmodelrefs.maas.opendatahub.io":
    ref = json.loads(Path(__file__).with_name("existing-model.json").read_text())
    if os.getenv("MODEL_LB"):
        ref["status"]["endpoint"] = "https://lb.invalid/"
    if os.getenv("PENDING_ENDPOINT"):
        del ref["status"]["endpoint"]
        ref["status"].update(phase="Pending", conditions=[{"type": "RuntimeReady", "status": "True"}])
    if "-A" in args:
        collection(ref)
    assert ns == "shared" and name == "granite"
    emit(ref)
if kind == "clusterversion":
    emit({"status": {"desired": {"version": "4.19.8" if broken else "4.20.10"}}})
if kind == "csv":
    emit("rhods-operator.v3.5 3.5.1 Succeeded\nrhcl-operator.v1.3 1.3.1 Succeeded")
if kind.startswith("datascienceclusters."):
    config = {"ogx": managed}
    if legacy:
        config["kserve"] = {**managed, "modelsAsService": managed}
    elif not broken:
        config["aigateway"] = {**managed, "modelsAsAService": managed}
    collection({"status": ready, "spec": {"components": config}})
if kind == "deployment":
    if name:
        if name == "maas-api" and ns != api_ns:
            sys.exit(0)
        emit(deployment(name))
    collection(deployment("maas-controller"),
               deployment("cert-manager-webhook"), deployment("limitador-limitador"))
if kind == "odhdashboardconfig":
    emit({"spec": {"dashboardConfig": {"modelAsService": True}}})
if kind == "kuadrant":
    emit({"status": ready if not broken else {}})
if kind == "authorino":
    emit({"spec": {"listener": {"tls": {"enabled": True, "certSecretRef": "authorino-server-cert"}}}})
if kind == "secret":
    if name == "maas-db-config":
        assert ns == api_ns and "DB_CONNECTION_URL" in args[args.index("-o") + 1]
        if os.getenv("DENIED"):
            sys.exit("Forbidden fake-database-password")
        emit("" if broken else "present")
    assert name == "authorino-server-cert" and args[args.index("-o") + 1] == "name"
    emit("secret/authorino-server-cert")
if kind == "statefulset":
    emit({"status": {"readyReplicas": 1}})
if kind in ("aitenants.maas.opendatahub.io", "tenants.maas.opendatahub.io"):
    assert ("ai-tenants" if not legacy else "models-as-a-service") == ns
    emit({"spec": {"oidc": {"issuerUrl": "https://other.invalid"}} if broken else {}, "status": ready})
if kind == "ingresses.config.openshift.io":
    emit({"spec": {"domain": "apps.test.invalid"}})
if kind == "gateways.gateway.networking.k8s.io":
    emit({"metadata": {"uid": "test", "resourceVersion": "7", "annotations": {"opendatahub.io/managed": "false",
           "security.opendatahub.io/authorino-tls-bootstrap": "true"}},
          "status": {"addresses": [{"type": "Hostname", "value": "lb.invalid"}],
                     "conditions": [{"type": "Programmed", "status": "True"}]},
          "spec": {"gatewayClassName": "openshift-default"}})
if kind.startswith("gatewayclasses."):
    emit({"status": {"conditions": [{"type": "Accepted", "status": "True"}]}})
if kind == "storageclass":
    collection({"metadata": {"annotations": {"storageclass.kubernetes.io/is-default-class": "true"}}})
if kind == "packagemanifest":
    emit("stable-v26.6")
if kind == "routes.route.openshift.io":
    emit("chatbot-web-sandbox.apps.test.invalid other web svc" if broken else "")
if kind == "maassubscriptions.maas.opendatahub.io":
    assert name == "frontend-apps-subscription" and ns == "models-as-a-service"
    if broken:
        emit({"metadata": {"labels": {"app.kubernetes.io/instance": "other"}}, "spec": {"modelRefs": []}})
    sys.exit(0)
if kind == "maasauthpolicies.maas.opendatahub.io" and name == "qwen-sandbox" and os.getenv("OLD_POLICY"):
    emit({"metadata": {"labels": {"app.kubernetes.io/managed-by": "maas-chatbot-setup",
                                   "app.kubernetes.io/instance": "sandbox"},
                        "annotations": {"maas-chatbot-setup/model-ref": "shared/granite"}},
          "spec": {"modelRefs": [{"namespace": "shared", "name": "granite"}]}})
if kind in ("namespace", "maasauthpolicies.maas.opendatahub.io"):
    sys.exit(0)
raise AssertionError(args)
