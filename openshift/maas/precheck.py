"""Read-only prerequisite report for the MaaS chatbot demo. Python 3.9+."""
from collections import Counter
from functools import lru_cache
import json
import os
import re
import shutil
import subprocess
import sys

APPS = "redhat-ods-applications"
INFRA = "redhat-ai-gateway-infra"
MAAS = "models-as-a-service"
KUADRANT = "kuadrant-system"
INGRESS = "openshift-ingress"
OWNER = "maas-chatbot-setup"
MONITORING = "redhat-ods-monitoring"
EXISTING_MODEL = sys.argv[2] if len(sys.argv) > 2 else ""
DASHBOARD = len(sys.argv) < 4 or sys.argv[3] == "true"
SET_MODEL_ENDPOINT = len(sys.argv) > 4 and sys.argv[4] == "true"
CHANNEL = os.environ.get("RHBK_CHANNEL") or "stable-v26.6"
counts = Counter()


class Unverified(Exception):
    """The caller could not observe this prerequisite."""


class Missing(Exception):
    """The check could identify a specific missing requirement."""


def report(status, name, detail=""):
    counts[status] += 1
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""), flush=True)


def check(name, probe, action, optional=False):
    try:
        result = probe()
    except Missing as exc:
        report("WARN" if optional else "FAIL", name, f"{exc}. {action}")
        return
    except (Unverified, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        reason = str(exc) if isinstance(exc, Unverified) else "unexpected API response"
        report("WARN" if optional else "UNKNOWN", name, f"{reason}. {action}")
        return
    if result:
        report("PASS", name, result if isinstance(result, str) else "")
    else:
        report("WARN" if optional else "FAIL", name, action)


def run(*command, stdin=None):
    try:
        result = subprocess.run(command, input=stdin, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        raise Unverified(f"{command[0]} unavailable or timed out") from None
    if result.returncode:
        # Do not echo raw API errors, response bodies or credential material.
        if command[0] == "curl" and result.returncode in (6, 7, 28, 35, 60):
            raise Missing({6: "DNS resolution failed", 7: "connection failed", 28: "request timed out",
                           35: "TLS handshake failed", 60: "certificate validation failed"}[result.returncode])
        error = result.stderr.lower()
        if "forbidden" in error or "permission denied" in error:
            raise Unverified("access denied")
        if "unauthorized" in error or "logged in" in error:
            raise Unverified("authentication required")
        if command[:3] == ("oc", "auth", "can-i") and result.stdout.strip().startswith("no"):
            return "no"
        if "doesn't have a resource type" in error or "notfound" in error:
            return ""
        raise Unverified(f"{command[0]} returned exit code {result.returncode}")
    return result.stdout.strip()


@lru_cache(maxsize=None)
def read(kind, name="", ns="", output="json", selector=""):
    args = ["oc", "get", kind]
    if name:
        args += [name, "--ignore-not-found"]
    if ns:
        args += ["-A"] if ns == "*" else ["-n", ns]
    if selector:
        args += ["-l", selector]
    raw = run(*args, "-o", output, "--request-timeout=12s")
    if output != "json":
        return raw
    return json.loads(raw) if raw else {}


def items(kind, ns="", selector=""):
    return read(kind, ns=ns, selector=selector).get("items", [])


def condition(obj, key="Ready"):
    return any(c.get("type") == key and c.get("status") == "True"
               for c in obj.get("status", {}).get("conditions", []))


def available(deployment):
    status = deployment.get("status", {})
    return status.get("availableReplicas", 0) > 0 and condition(deployment, "Available")


def version(value, minimum):
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", value)
    if not match:
        raise Unverified("version unavailable")
    if tuple(map(int, match.groups("0"))) < minimum:
        raise Missing(f"found {value}")
    return value


def operator(prefix, minimum=(0, 0, 0)):
    # Ignore the CSV copies OLM places in other projects.
    rows = read("csv", ns="*", selector="!olm.copiedFrom",
                output='jsonpath={range .items[*]}{.metadata.name}{" "}{.spec.version}{" "}{.status.phase}{"\\n"}{end}')
    for line in rows.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[0].startswith(prefix + ".") and fields[2] == "Succeeded":
            return version(fields[1], minimum)
    return False


def dsc():
    clusters = items("datascienceclusters.datasciencecluster.opendatahub.io")
    if len(clusters) > 1:
        raise Unverified("multiple DataScienceClusters")
    return clusters[0] if clusters else {}


def components():
    return dsc().get("spec", {}).get("components", {})


def maas_component():
    config = components()
    gateway = config.get("aigateway", {})
    if "modelsAsAService" in gateway:
        return (gateway.get("managementState") == "Managed" and
                gateway["modelsAsAService"].get("managementState") == "Managed" and "aigateway.modelsAsAService")
    return (config.get("kserve", {}).get("modelsAsService", {}).get("managementState") == "Managed"
            and "kserve.modelsAsService")


def crd(name, required_version=""):
    # Only request names and served versions, not full schemas.
    rows = read("crd", output='jsonpath={range .items[*]}{.metadata.name}{" "}{.spec.versions[?(@.served==true)].name}{"\\n"}{end}')
    return any(parts[0] == name and (required_version in parts[1:] if required_version else len(parts) > 1)
               for parts in map(str.split, rows.splitlines()) if parts)


def domain():
    value = read("ingresses.config.openshift.io", "cluster").get("spec", {}).get("domain", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.[a-z0-9-]+", value):
        raise Unverified("invalid or missing ingress domain")
    return value


def platform():
    print("\nOpenShift and OpenShift AI")
    check("OpenShift 4.19.9+", lambda: version(read("clusterversion", "version")["status"]["desired"]["version"],
                                               (4, 19, 9)), "Use OpenShift 4.19.9 or later.")
    check("OpenShift AI 3.5+", lambda: operator("rhods-operator", (3, 5, 0)),
          "Check the installed rhods-operator CSV and version.")
    check("DataScienceCluster", lambda: condition(dsc()) or dsc().get("status", {}).get("phase") == "Ready",
          "Create a DataScienceCluster and resolve any degraded components.")
    check("Managed MaaS", maas_component, "Enable AI Gateway and modelsAsAService, or the older kserve.modelsAsService.")
    check("cert-manager", lambda: any(available(d) and "webhook" in d["metadata"]["name"]
                                      for d in items("deployment", "cert-manager")),
          "Verify cert-manager and its webhook in the installation namespace.")
    check("Dashboard MaaS visibility", lambda: read("odhdashboardconfig", "odh-dashboard-config", APPS)
          .get("spec", {}).get("dashboardConfig", {}).get("modelAsService") is True,
          "Check dashboardConfig.modelAsService for dashboard access.", optional=True)

    print("\nMaaS and gateway APIs")
    for resource, api, action in [
        ("gatewayclasses.gateway.networking.k8s.io", "v1", "Enable Gateway API."),
        ("gateways.gateway.networking.k8s.io", "v1", "Enable Gateway API."),
        ("httproutes.gateway.networking.k8s.io", "v1", "Enable HTTPRoute support."),
        ("maasmodelrefs.maas.opendatahub.io", "v1alpha1", "Enable the MaaS controller."),
        ("maassubscriptions.maas.opendatahub.io", "v1alpha1", "Enable MaaS subscriptions."),
        ("maasauthpolicies.maas.opendatahub.io", "v1alpha1", "Enable MaaS authorization policies."),
        ("authpolicies.kuadrant.io", "", "Enable Kuadrant authorization."),
        ("tokenratelimitpolicies.kuadrant.io", "", "Enable Kuadrant token rate limiting."),
    ]:
        check(f"{resource} {api}".strip(), lambda: crd(resource, api), action)


def existing_model():
    ns, _, name = EXISTING_MODEL.rpartition("/")
    kind = "maasmodelrefs.maas.opendatahub.io"
    if ns:
        doc = read(kind, name, ns)
    else:
        doc = json.loads(run("oc", "get", kind, "-A", "--field-selector=metadata.name=" + name,
                             "-o", "json", "--request-timeout=12s"))
    script = os.path.join(os.path.dirname(__file__), "existing-model.jq")
    addresses = gateway().get("status", {}).get("addresses") or []
    origin = "https://maas." + domain()
    try:
        plan = json.loads(run("jq", "-ce", "--arg", "name", name, "--arg", "ns", ns,
                              "--arg", "origin", origin, "--argjson", "addresses", json.dumps(addresses),
                              "--argjson", "allow", json.dumps(SET_MODEL_ENDPOINT), "-f", script, stdin=json.dumps(doc)))
    except Unverified:
        raise Missing("check model uniqueness, runtime, gateway and origin. For a gateway load balancer root, "
                      "review --set-model-endpoint with the model owner") from None
    target = plan["namespace"] + "/" + name
    pending = plan.get("pending")
    if plan["patch"] or (pending and SET_MODEL_ENDPOINT):
        if run("oc", "auth", "can-i", "patch", kind + "/" + name, "-n", plan["namespace"],
               "--request-timeout=12s") != "yes":
            raise Missing("patch permission required for " + target)
        if not pending:
            return f"{target} installation will publish {origin} for all clients"
    if pending:
        return f"{target} endpoint pending. Step 8 will validate it after both grants are active"
    return target


def dashboard():
    print("\nOpenShift AI monitoring")
    check("PersesDashboard API", lambda: crd("persesdashboards.perses.dev", "v1alpha2"),
          "Enable OpenShift AI monitoring with Perses or use --skip-dashboard.")
    check("Monitoring namespace", lambda: bool(read("namespace", MONITORING)),
          f"Verify {MONITORING} or use --skip-dashboard.")
    check("OTLP HTTP collector", lambda: any(port.get("port") == 4318 for port in
          read("service", "data-science-collector-collector", MONITORING).get("spec", {}).get("ports", [])),
          "Verify the metrics endpoint in the application Secrets.", optional=True)
    check("Perses Prometheus datasource", lambda: bool(read("persesdatasources.perses.dev",
          "data-science-prometheus-datasource", MONITORING)),
          "Check the monitoring datasource used by the application dashboard.", optional=True)


def gateway():
    return read("gateways.gateway.networking.k8s.io", "maas-default-gateway", INGRESS)


def gateway_class():
    name = gateway().get("spec", {}).get("gatewayClassName")
    if not name:
        return False
    obj = read("gatewayclasses.gateway.networking.k8s.io", name)
    return condition(obj, "Accepted") and name


def maas_http():
    # No bearer token, credentials, redirects or insecure TLS.
    url = "https://maas." + domain() + "/maas-api/v1/models"
    code = run("curl", "-q", "-sS", "--max-time", "12", "-o", os.devnull, "-w", "%{http_code}", url)
    if code not in ("200", "401", "403"):
        raise Missing(f"HTTP {code}")
    return f"HTTP {code} without credentials"


def maas_ns():
    for ns in (INFRA, APPS):
        if read("deployment", "maas-api", ns):
            return ns
    return INFRA if "aigateway" in components() else APPS


def db_config():
    # Project only a presence marker. Never pass the database URL to Python.
    marker = 'go-template={{if index .data "DB_CONNECTION_URL"}}present{{end}}'
    return read("secret", "maas-db-config", maas_ns(), marker) == "present" and maas_ns()


def authorino_tls():
    tls = read("authorino", "authorino", KUADRANT).get("spec", {}).get("listener", {}).get("tls", {})
    ref = tls.get("certSecretRef")
    return tls.get("enabled") is True and ref and read("secret", ref, KUADRANT, "name")


def authorino_trust():
    containers = read("deployment", "authorino", KUADRANT).get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    return any({"SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"} <= {v["name"] for v in c.get("env", [])}
               for c in containers)


def tenant():
    if crd("aitenants.maas.opendatahub.io"):
        return read("aitenants.maas.opendatahub.io", MAAS, "ai-tenants"), "oidc"
    return read("tenants.maas.opendatahub.io", "default-tenant", MAAS), "externalOIDC"


def maas():
    print("\nMaaS, authentication and monitoring")
    check("Connectivity Link 1.2+", lambda: operator("rhcl-operator", (1, 2, 0)),
          "Check the Red Hat Connectivity Link Operator.")
    check("Kuadrant Ready", lambda: condition(read("kuadrant", "kuadrant", KUADRANT)),
          "Resolve kuadrant-system/kuadrant conditions.")
    check("Authorino TLS", authorino_tls, "Enable the Authorino TLS listener and provide its serving certificate.")
    check("Authorino available", lambda: available(read("deployment", "authorino", KUADRANT)),
          "Check deployment/authorino in kuadrant-system.")
    check("Authorino CA trust", authorino_trust, "Verify the service CA bundle and trust settings.", optional=True)
    check("Limitador available", lambda: any(available(d) and d["metadata"]["name"] in ("limitador", "limitador-limitador")
                                           for d in items("deployment", KUADRANT)),
          "Check Limitador replicas in kuadrant-system.")
    check("User workload monitoring", lambda: read("statefulset", "prometheus-user-workload",
          "openshift-user-workload-monitoring").get("status", {}).get("readyReplicas", 0) > 0,
          "Enable user workload monitoring and verify Prometheus replicas.")
    check("MaaS API", lambda: available(read("deployment", "maas-api", maas_ns())) and maas_ns(),
          f"Check deployment/maas-api in {INFRA} or {APPS}.")
    check("MaaS payload processor", lambda: available(read("deployment", "payload-processing", INGRESS)),
          "Verify MaaS request processing in openshift-ingress.")
    check("MaaS payload preprocessor", lambda: available(read("deployment", "payload-pre-processing", INGRESS)),
          "Verify body-based model routing in openshift-ingress.")
    check("MaaS database configuration", db_config, "Provide maas-db-config with DB_CONNECTION_URL in the maas-api project.")
    check("MaaS controller", lambda: any("maas-controller" in d["metadata"]["name"] and available(d)
                                        for ns in (INFRA, APPS, MAAS) for d in items("deployment", ns)),
          "Check controller location and readiness if managed under another name.", optional=True)
    check("MaaS tenant Ready", lambda: condition(tenant()[0]),
          "Check ai-tenants/models-as-a-service or the legacy default-tenant.")
    print("\nGateway and HTTPS")
    check("Ingress domain", domain, "Check ingresses.config/cluster.")
    check("Accepted GatewayClass", gateway_class, "Check spec.gatewayClassName and the gateway controller.")
    check("maas-default-gateway", lambda: condition(gateway(), "Programmed"),
          "Resolve the Gateway Programmed condition in openshift-ingress.")
    for annotation, expected in (("opendatahub.io/managed", "false"),
                                 ("security.opendatahub.io/authorino-tls-bootstrap", "true")):
        check(annotation, lambda: gateway().get("metadata", {}).get("annotations", {}).get(annotation) == expected,
              f"Check the MaaS gateway annotation {annotation}={expected}.")
    check("Existing MaaSModelRef", existing_model, "Check --maas-model namespace/name and gateway status.")
    check("MaaS DNS, TLS and API response", maas_http,
          "Check the maas.<ingress-domain> certificate, DNS, gateway and /maas-api/v1/models.")


def project_check(project):
    ns = read("namespace", project)
    if not ns:
        return "new project"
    metadata = ns["metadata"]
    return (not metadata.get("deletionTimestamp") and
            metadata.get("labels", {}).get("app.kubernetes.io/managed-by") == OWNER)


def routes_free(project):
    # Only retrieve routing metadata. A Route can also contain a private key.
    rows = read("routes.route.openshift.io", ns="*",
                output='jsonpath={range .items[*]}{.spec.host}{" "}{.metadata.namespace}{" "}{.metadata.name}{" "}{.spec.to.name}{"\\n"}{end}')
    hosts = {f"{app}-{project}.{domain()}": app for app in ("chatbot-web", "chatbot-mobile", "keycloak")}
    for line in rows.splitlines():
        host, namespace, route, service = line.split()
        if host in hosts and (namespace != project or
                (service != "keycloak-service" if hosts[host] == "keycloak" else route != hosts[host])):
            return False
    return True


def issuer_free(project):
    obj, field = tenant()
    oidc = obj.get("spec", {}).get(field)
    return obj and (not oidc or (oidc.get("clientId") == "maas" and
           oidc.get("issuerUrl") == f"https://keycloak-{project}.{domain()}/realms/ai-apps"))


def grant_free(kind, name, project):
    obj = read(kind, name, MAAS)
    if not obj:
        return True
    labels = obj["metadata"].get("labels", {})
    refs = obj["spec"]["modelRefs"]
    if (labels.get("app.kubernetes.io/managed-by") != OWNER or
            labels.get("app.kubernetes.io/instance") != project or len(refs) != 1):
        return False
    target = obj["metadata"].get("annotations", {}).get("maas-chatbot-setup/model-ref")
    if target is not None:
        return target == refs[0]["namespace"] + "/" + refs[0]["name"]
    return refs[0].get("namespace") == project and refs[0].get("name") in ("qwen25-05b-llmd", "qwen25-05b-vllm")


def check_policy(project):
    kind = "maasauthpolicies.maas.opendatahub.io"
    current, legacy = f"frontend-apps-{project}", f"qwen-{project}"
    if read(kind, legacy, MAAS):
        if read(kind, current, MAAS):
            raise Missing(f"both {legacy} and {current} exist")
        current = legacy
    if not grant_free(kind, current, project):
        raise Missing(f"conflicting policy {current}")
    return current


def permissions(project):
    def allowed(verb, kind, *scope):
        return run("oc", "auth", "can-i", verb, kind, *scope, "--request-timeout=12s") == "yes"

    if allowed("*", "*", "--all-namespaces"):
        return "cluster-wide access"
    actions = [
        ("create", "namespaces", None), ("patch", "namespaces", None),
        ("list", "routes.route.openshift.io", "*"),
        ("patch", "aitenants.maas.opendatahub.io", "ai-tenants") if crd("aitenants.maas.opendatahub.io")
        else ("patch", "tenants.maas.opendatahub.io", MAAS),
    ]
    for kind in ("maassubscriptions.maas.opendatahub.io", "maasauthpolicies.maas.opendatahub.io"):
        actions.extend((verb, kind, MAAS) for verb in ("get", "create", "patch", "watch"))
    if DASHBOARD:
        actions.extend((verb, "persesdashboards.perses.dev", MONITORING) for verb in ("get", "create", "patch"))
    if project:
        for kind in ("subscriptions.operators.coreos.com", "operatorgroups.operators.coreos.com",
                     "deployments.apps", "services", "routes.route.openshift.io", "secrets", "persistentvolumeclaims"):
            actions.extend((verb, kind, project) for verb in ("get", "create", "patch"))
    denied = []
    for verb, kind, ns in actions:
        scope = ["--all-namespaces"] if ns == "*" else ["-n", ns] if ns else []
        if not allowed(verb, kind, *scope):
            denied.append(f"{verb} {kind} ({ns or 'cluster'})")
    if denied:
        raise Missing(", ".join(denied))
    return True


def installation(project):
    print("\nInstaller compatibility")
    check("Default storage class", lambda: any(
        obj["metadata"].get("annotations", {}).get("storageclass.kubernetes.io/is-default-class") == "true"
        for obj in items("storageclass")), "Configure a default StorageClass for Keycloak's 2 GiB PVC.")
    check("RHBK subscription " + CHANNEL, lambda: CHANNEL in run(
        "oc", "get", "packagemanifest", "-n", "openshift-marketplace", "--selector=catalog=redhat-operators",
        "--field-selector=metadata.name=rhbk-operator", "-o", "jsonpath={.items[*].status.channels[*].name}",
        "--request-timeout=12s").split(), "Verify the rhbk-operator package in redhat-operators.")
    check("Installer privileges", lambda: permissions(project),
          "Check RBAC for project creation, OLM, tenant configuration and demo grants.")
    if project:
        check("Installer project " + project, lambda: project_check(project), "Choose a new or installer-managed project.")
        check("Application and Keycloak hosts", lambda: routes_free(project), "Resolve conflicting OpenShift Routes.")
        check("Shared OIDC issuer", lambda: issuer_free(project),
              "Review the current tenant issuer and client before considering --replace-oidc.")
        action = "Review ownership and model references in models-as-a-service before installing."
        kind, name = "maassubscriptions.maas.opendatahub.io", "frontend-apps-subscription"
        check(f"{kind}/{name}", lambda: grant_free(kind, name, project), action)
        check("MaaSAuthPolicy", lambda: check_policy(project), action)
    else:
        report("WARN", "No project supplied", "Include a project name to check Routes, OIDC, ownership and project permissions.")


def main(project):
    print("OpenShift AI 3.5 | MaaS precheck (read only)")
    for tool in ("oc", "jq", "envsubst", "helm", "curl", "openssl"):
        check(tool, lambda: bool(shutil.which(tool)), f"Install {tool} on this workstation.")
    try:
        server = run("oc", "whoami", "--show-server")
        if not server or not run("oc", "whoami"):
            raise Unverified("no authenticated session")
    except Unverified as exc:
        report("UNKNOWN", "OpenShift connection", f"{exc}. Check oc login and the active context.")
    else:
        report("PASS", "Connected", server)
        platform()
        maas()
        if DASHBOARD:
            dashboard()
        installation(project)
    print("\nManual verification before deployment")
    print("  Confirm PostgreSQL 14+ and connectivity from maas-api. Secret values were not inspected.")
    print("  Confirm pull access to registry.redhat.io and quay.io and free capacity for applications.")
    print("  Verify wildcard DNS/TLS for future Routes and test real user inference after deployment.")
    print("\nSummary: " + " | ".join(f"{counts[key]} {key}" for key in ("PASS", "FAIL", "UNKNOWN", "WARN")))
    if counts["FAIL"] or counts["UNKNOWN"]:
        print("Resolve failed or unverified checks before installation. See openshift/maas/README.md.")
        return 1
    print("Automated checks passed. Review warnings and manual checks before installing.")
    return 0


if __name__ == "__main__":
    if not EXISTING_MODEL:
        sys.exit("Missing required --maas-model [namespace/]name. Run ./install.sh --help.")
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
