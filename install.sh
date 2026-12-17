#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Adapted from rh-aiservices-bu/rhoai-maas-guide, manifests/09-external-oidc/setup-keycloak.sh.
# Modified for one project, persistent PostgreSQL, ai-apps, Secret references and two Helm apps.
# See openshift/keycloak/README.md and openshift/keycloak/LICENSE.
set +x
set -euo pipefail
umask 077
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

usage() {
    cat <<'HELP'
Usage: ./install.sh <project-name> --maas-model [namespace/]name [--set-model-endpoint] [--replace-oidc] [--skip-dashboard]
       ./install.sh [<project-name>] --precheck --maas-model [namespace/]name [--set-model-endpoint] [--skip-dashboard]
       ./install.sh <project-name> --preview <cluster-domain> --maas-model namespace/name [--set-model-endpoint] [--skip-dashboard]
       ./install.sh <project-name> --cleanup

Install RHBK, PostgreSQL, ai-apps, both chatbots and the shared Perses dashboard.
An existing MaaSModelRef is required for installation, precheck and preview.
A bare name must be unique across projects. Use namespace/name for a scoped
lookup or offline preview. The installer grants standard-users access to this
model (MAAS_TOKENS_PER_MINUTE defaults to 500 tokens per four minutes).
--set-model-endpoint permits setting a shared model's endpointOverride to the
public MaaS Route when it advertises the gateway load balancer root URL.
This affects all users of the reference and persists after cleanup.
--skip-dashboard skips Perses and leaves existing telemetry settings untouched.
New realms include alice and bob with a shared test password. The MaaS issuer
is configured only when absent or matching, unless --replace-oidc is set.
Preview renders local YAML only, without contacting OpenShift or creating keys.
Precheck inspects the active cluster and exits without installing.
Cleanup removes managed grants, matching OIDC settings and the entire installer
project, including its database claim, Secrets and any workloads. The shared
dashboard and model resources in other namespaces are preserved.
The default rhbk-operator channel is stable-v26.6. Use RHBK_CHANNEL to override it.
HELP
}
log_step() { printf '\n[STEP] %s\n' "$*" >&2; }
log_info() { printf '[INFO] %s\n' "$*" >&2; }
die() { printf '[ERROR] %s\n' "$*" >&2; exit 1; }

DEPLOYMENT_NS=
EXISTING_MODEL=
SET_MODEL_ENDPOINT=false
DASHBOARD=true
mode=install
set_mode() {
    [[ "$mode" == install ]] || die "Cannot combine $mode and $1."
    mode=$1
}
while (( $# )); do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --maas-model|--maas-model=*)
            [[ -z "$EXISTING_MODEL" ]] || die 'Supply one --maas-model [namespace/]name.'
            if [[ "$1" == --maas-model ]]; then
                EXISTING_MODEL=${2:-}
                shift
            else
                EXISTING_MODEL=${1#*=}
            fi
            [[ -n "$EXISTING_MODEL" ]] || die 'Supply one --maas-model [namespace/]name.'
            label='[a-z0-9]([a-z0-9-]*[a-z0-9])?'
            [[ "$EXISTING_MODEL" =~ ^($label/)?$label(\.$label)*$ ]] ||
                die 'Use --maas-model name or namespace/name with valid DNS names.'
            model=${EXISTING_MODEL##*/}
            namespace=${EXISTING_MODEL%/*}
            [[ ${#model} -le 253 && ( "$namespace" == "$EXISTING_MODEL" || ${#namespace} -le 63 ) ]] ||
                die 'Model name or namespace is too long.' ;;
        --set-model-endpoint) SET_MODEL_ENDPOINT=true ;;
        --skip-dashboard) DASHBOARD=false ;;
        --cleanup|--precheck|--replace-oidc) set_mode "${1#--}" ;;
        --preview)
            set_mode preview
            [[ -n "${2:-}" ]] || die 'Supply the ingress domain after --preview.'
            CLUSTER_DOMAIN=$2
            shift ;;
        -*) usage >&2; exit 2 ;;
        *)
            [[ -z "$DEPLOYMENT_NS" && "$1" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ && ${#1} -le 48 ]] ||
                die 'Supply one valid project name of up to 48 characters.'
            DEPLOYMENT_NS=$1 ;;
    esac
    shift
done
if [[ "$mode" == cleanup ]]; then
    [[ -z "$EXISTING_MODEL" && "$DASHBOARD" == true && "$SET_MODEL_ENDPOINT" == false ]] ||
        die 'Use --cleanup on its own with the project name.'
elif [[ -z "$EXISTING_MODEL" ]]; then
    die 'Missing required --maas-model [namespace/]name. Select an existing MaaSModelRef.'
fi
if [[ "$mode" == precheck ]]; then
    command -v python3 >/dev/null || die 'Precheck requires Python 3.9 or later.'
    exec python3 openshift/maas/precheck.py "$DEPLOYMENT_NS" "$EXISTING_MODEL" "$DASHBOARD" "$SET_MODEL_ENDPOINT"
fi
[[ -n "$DEPLOYMENT_NS" ]] || { usage >&2; exit 2; }
PREVIEW=false
REPLACE_OIDC=false
CLEANUP=false
case "$mode" in
    preview)
        PREVIEW=true
        [[ "$EXISTING_MODEL" == */* ]] ||
            die 'Offline preview requires --maas-model namespace/name to determine the model namespace.' ;;
    replace-oidc) REPLACE_OIDC=true ;;
    cleanup) CLEANUP=true ;;
esac
tools=(jq)
if ! "$CLEANUP"; then tools+=(helm envsubst); fi
if ! "$PREVIEW"; then tools+=(oc); fi
if ! "$PREVIEW" && ! "$CLEANUP"; then tools+=(curl openssl); fi
for tool in "${tools[@]}"; do command -v "$tool" >/dev/null || die "Missing $tool"; done
if ! "$PREVIEW"; then
    server=$(oc whoami --show-server)
    log_info "Target $server, project $DEPLOYMENT_NS"
    CLUSTER_DOMAIN=$(oc get ingresses.config/cluster -o jsonpath='{.spec.domain}')
fi
[[ "$CLUSTER_DOMAIN" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] ||
    die 'Expected an ingress DNS name such as apps.cluster.example.com.'
RHBK_CHANNEL=${RHBK_CHANNEL:-stable-v26.6}
[[ "$RHBK_CHANNEL" =~ ^[a-zA-Z0-9._-]+$ ]] || die 'Invalid RHBK_CHANNEL.'
KEYCLOAK_HOSTNAME="keycloak-${DEPLOYMENT_NS}.${CLUSTER_DOMAIN}"
export DEPLOYMENT_NS KEYCLOAK_HOSTNAME RHBK_CHANNEL
OIDC_ISSUER="https://$KEYCLOAK_HOSTNAME/realms/ai-apps"
export MAAS_BASE_URL="https://maas.$CLUSTER_DOMAIN"
MAAS_CLIENT_ID=maas
APPS=(chatbot-web chatbot-mobile)
APP_CHART=./chart
REALM_CHART=openshift/ai-apps-realm
APP_RELEASE=maas-user-quota-demo
IMPORT=ai-apps-import
CLIENT_SECRET=ai-apps-client-secrets
TEST_USER_SECRET=ai-apps-test-users
MONITORING_NS=redhat-ods-monitoring
DASHBOARD_NAME=dashboard-5-maas-application-usage-admin
METRICS_ENDPOINT=
MODEL_ROUTE=
if "$DASHBOARD"; then
    METRICS_ENDPOINT="http://data-science-collector-collector.$MONITORING_NS.svc:4318/v1/metrics"
fi
source "$SCRIPT_DIR/openshift/maas/setup.sh"

managed_project() {
    jq -e --arg name "$DEPLOYMENT_NS" '
        .metadata.name == $name and .metadata.labels["app.kubernetes.io/managed-by"] == "maas-chatbot-setup"
    ' >/dev/null <<<"$1"
}
manifest() {
    envsubst '${DEPLOYMENT_NS} ${KEYCLOAK_HOSTNAME} ${RHBK_CHANNEL}' < "openshift/keycloak/$1.yaml"
}

# The chart indexes the exported clients by clientId. Use the same names for
# the Helm Route keys, Keycloak records, app names and client IDs.
APP_VALUES=$(printf '%s\n' "${APPS[@]}" | jq -Rn --arg suffix "-$DEPLOYMENT_NS.$CLUSTER_DOMAIN" '
    {applications: (reduce inputs as $name ({}; .[$name] = {host: ($name + $suffix)}))}')
app_host() { jq -er --arg name "$1" '.applications[$name].host' <<<"$APP_VALUES"; }
realm_manifest() {
    jq --arg maas "$MAAS_BASE_URL" --arg id "$MAAS_CLIENT_ID" '
      {clients: ((.applications | map_values(
        ("https://" + .host) as $url |
        {rootUrl:$url,baseUrl:($url+"/"),adminUrl:"",webOrigins:[$url],
         redirectUris:[($url+"/auth/callback")],attributes:{"post.logout.redirect.uris":($url+"/")}}
      )) + {($id): {rootUrl:$maas,baseUrl:"",adminUrl:"",webOrigins:[$maas],
        redirectUris:[($maas+"/*")],attributes:{"post.logout.redirect.uris":"+"}}})}' <<<"$APP_VALUES" |
        helm template "$IMPORT" "$REALM_CHART" -n "$DEPLOYMENT_NS" -f - \
            --set-string demoUserPasswordSecret="$TEST_USER_SECRET"
}

# Read base64 credentials only from stdin. Never include them in command
# arguments, Helm release state, rendered preview files or console output.
app_secret() {
    local app=$1
    jq --arg app "$app" --arg origin "https://$(app_host "$app")" \
       --arg issuer "$OIDC_ISSUER" --arg maas "$MAAS_BASE_URL" --arg id "$MAAS_CLIENT_ID" \
       --arg ns "$DEPLOYMENT_NS" --arg metrics "$METRICS_ENDPOINT" --rawfile defaults openshift/.env.example \
       --arg model "$MODEL_NS/$MODEL_NAME" --arg route "$MODEL_ROUTE" '
        def password($key):
          if .preview then "<redacted>"
          elif (.data[$key] // "") == "" then error("Missing " + $key)
          else .data[$key] | @base64d end;
        ($defaults | split("\n") | map(select(test("^[A-Z][A-Z0-9_]*=")) |
          capture("^(?<key>[^=]+)=(?<value>.*)$")) | from_entries) as $env |
        {apiVersion:"v1",kind:"Secret",type:"Opaque",metadata:{name:($app+"-config"),namespace:$ns},
          stringData:($env + {APP_NAME:$app,APP_ORIGIN:$origin,OIDC_ISSUER:$issuer,OTEL_EXPORTER_OTLP_METRICS_ENDPOINT:$metrics,
          CHATBOT_CLIENT_ID:$app,CHATBOT_CLIENT_SECRET:password(($app|ascii_upcase|gsub("-";"_"))+"_CLIENT_SECRET"),
          MAAS_BASE_URL:$maas,MAAS_CLIENT_ID:$id,MAAS_CLIENT_SECRET:password("MAAS_CLIENT_SECRET"),
          MAAS_QUOTA_LOOKUP:({baseUrl:"http://limitador-limitador.kuadrant-system.svc:8080",
            subscriptionNamespace:"models-as-a-service",routes:{($model):$route}} | tojson)})}'
}

if "$PREVIEW"; then
    printf '# Preview only. Do not apply. Credentials are redacted.\n'
    MODEL_ROUTE="$MODEL_NS/<httpRouteName>"
    for file in operator postgresql keycloak; do printf '%s\n' '---'; manifest "$file"; done
    realm_manifest
    printf '# MaaS tenant issuerUrl=%s clientId=%s\n' "$OIDC_ISSUER" "$MAAS_CLIENT_ID"
    if "$SET_MODEL_ENDPOINT"; then
        printf '# If eligible, set shared MaaSModelRef %s spec.endpointOverride=%s\n' "$EXISTING_MODEL" "$MAAS_BASE_URL"
    fi
    for file in subscription auth-policy; do
        printf '%s\n' '---'
        grant_manifest "$file"
    done
    for app in "${APPS[@]}"; do
        printf '%s\n' '---'
        printf '%s\n' '{"preview":true}' | app_secret "$app"
    done
    helm template "$APP_RELEASE" "$APP_CHART" --no-hooks -n "$DEPLOYMENT_NS" -f - <<<"$APP_VALUES"
    if "$DASHBOARD"; then
        printf '%s\n' '---'
        cat openshift/perses-dashboard.yaml
    fi
    exit 0
fi

project_oc() { oc -n "$DEPLOYMENT_NS" "$@"; }

# Select the same two MaaS APIs as the guide. Never fall back on a permission error.
ai_crd=$(oc get crd aitenants.maas.opendatahub.io --ignore-not-found -o name)
if [[ -n "$ai_crd" ]]; then
    tenant=(aitenants.maas.opendatahub.io models-as-a-service -n ai-tenants)
    field=oidc
else
    tenant=(tenants.maas.opendatahub.io default-tenant -n models-as-a-service)
    field=externalOIDC
fi
read_tenant() {
    # With --ignore-not-found an absent tenant produces an empty stream.
    oc get "${tenant[@]}" "$@" -o json | jq -c --arg field "$field" '
        {version:.metadata.resourceVersion, current:.spec[$field]}'
}
cleanup() {
    local project state patch
    project=$(oc get namespace "$DEPLOYMENT_NS" --ignore-not-found -o json)
    if [[ -n "$project" ]] && ! managed_project "$project"; then
        die "Refusing cleanup. Project $DEPLOYMENT_NS is not managed by this installer."
    fi

    select_auth_policy
    model_access check
    log_step "Checking MaaS OIDC settings for $OIDC_ISSUER"
    state=$(read_tenant --ignore-not-found)
    if [[ -z "$state" ]] || jq -e '.current == null' <<<"$state" >/dev/null; then
        log_info 'No MaaS OIDC configuration to remove.'
    elif jq -e --arg url "$OIDC_ISSUER" --arg id "$MAAS_CLIENT_ID" '
        .current.issuerUrl == $url and .current.clientId == $id' <<<"$state" >/dev/null; then
        # Fail before deleting Keycloak if the shared tenant changed since our read.
        patch=$(jq -ce --arg field "$field" '
            [{op:"test",path:"/metadata/resourceVersion",value:.version},
             {op:"remove",path:("/spec/"+$field)}]' <<<"$state")
        oc patch "${tenant[@]}" --type=json -p "$patch"
        log_info "Removed spec.$field from ${tenant[1]}."
    else
        log_info 'MaaS uses a different issuer or client. Leaving its OIDC settings unchanged.'
    fi

    log_step "Removing this project's MaaS subscription and authorization policy"
    model_access remove
    if [[ -n "$project" ]]; then
        log_step "Deleting project $DEPLOYMENT_NS and all its contents"
        oc delete namespace "$DEPLOYMENT_NS" --ignore-not-found --wait=true --timeout=5m
    else
        log_info "Project $DEPLOYMENT_NS is already absent."
    fi
    log_info 'Cleanup complete.'
}
if "$CLEANUP"; then
    cleanup
    exit 0
fi
check_issuer() {
    if jq -e --arg url "$OIDC_ISSUER" --arg id "$MAAS_CLIENT_ID" '
        .current != null and (.current.issuerUrl != $url or .current.clientId != $id)' <<<"$1" >/dev/null; then
        "$REPLACE_OIDC" || die "Existing MaaS issuer/client differs. Review it before using --replace-oidc."
    fi
}
configure_maas() {
    local state patch
    state=$(read_tenant)
    check_issuer "$state"
    patch=$(jq -c --arg field "$field" --arg url "$OIDC_ISSUER" --arg id "$MAAS_CLIENT_ID" '
        ((.current // {}) + {issuerUrl:$url,clientId:$id}
          | if $field == "oidc" then .ttl //= 300 else . end) as $target |
        if .current == $target then [] else
          [{op:"test",path:"/metadata/resourceVersion",value:.version},
           {op:"add",path:("/spec/"+$field),value:$target}] end' <<<"$state")
    if [[ "$patch" != '[]' ]]; then
        oc patch "${tenant[@]}" --type=json -p "$patch"
    fi
    read_tenant | jq -e --arg url "$OIDC_ISSUER" --arg id "$MAAS_CLIENT_ID" \
        '.current.issuerUrl==$url and .current.clientId==$id' >/dev/null || die 'MaaS issuer verification failed.'
}

log_step 'Checking shared MaaS configuration and Route ownership'
tenant_state=$(read_tenant)
check_issuer "$tenant_state"
check_model_platform
resolve_existing_model
select_auth_policy
model_access check
if "$DASHBOARD"; then
    oc get crd persesdashboards.perses.dev -o name >/dev/null &&
        oc get namespace "$MONITORING_NS" -o name >/dev/null ||
        die 'OpenShift AI monitoring with Perses is required. Enable it or use --skip-dashboard.'
    dashboard=$(oc get persesdashboards.perses.dev "$DASHBOARD_NAME" -n "$MONITORING_NS" --ignore-not-found -o json)
    if [[ -n "$dashboard" ]] && ! jq -e '.metadata.labels["app.kubernetes.io/managed-by"] == "maas-chatbot-setup"' <<<"$dashboard" >/dev/null; then
        jq -e '.spec.config.display.name == "MaaS – Application Usage"' <<<"$dashboard" >/dev/null ||
            die "Unrelated Perses dashboard $DASHBOARD_NAME already exists. Review it or use --skip-dashboard."
        dashboard_action=reuse
    else
        dashboard_action=apply
    fi
fi
oc get routes.route.openshift.io -A -o json | jq -e --arg ns "$DEPLOYMENT_NS" \
    --arg kc "$KEYCLOAK_HOSTNAME" --argjson apps "$APP_VALUES" '
    all(.items[]; . as $route | .spec.host as $host |
      if $host == $kc then .metadata.namespace==$ns and .spec.to.name=="keycloak-service"
      elif any($apps.applications[]; .host==$host) then
        .metadata.namespace==$ns and $apps.applications[$route.metadata.name].host==$host
      else true end)' >/dev/null || die 'A requested Route host is already claimed or Route inspection failed.'
# Render before writing anything so invalid values fail early.
realm_manifest >/dev/null
helm template "$APP_RELEASE" "$APP_CHART" --no-hooks -n "$DEPLOYMENT_NS" -f - <<<"$APP_VALUES" >/dev/null

log_step "1. Preparing project $DEPLOYMENT_NS"
project=$(oc get namespace "$DEPLOYMENT_NS" --ignore-not-found -o json)
if [[ -n "$project" ]] && ! managed_project "$project"; then
    die "Project already exists outside this installer. Choose a new project to avoid replacing existing resources."
fi
[[ -z "$project" ]] || jq -e '.metadata.deletionTimestamp == null' <<<"$project" >/dev/null ||
    die "Project $DEPLOYMENT_NS is terminating."
if [[ -z "$project" ]]; then
    jq -n --arg ns "$DEPLOYMENT_NS" '{apiVersion:"v1",kind:"Namespace",
      metadata:{name:$ns,labels:{"app.kubernetes.io/managed-by":"maas-chatbot-setup",
        "opendatahub.io/dashboard":"true","opendatahub.io/generated-namespace":"true"}}}' | oc create -f -
else
    oc label namespace "$DEPLOYMENT_NS" opendatahub.io/dashboard=true opendatahub.io/generated-namespace=true --overwrite
fi

log_step '2. Installing the namespaced Red Hat build of Keycloak Operator'
manifest operator | project_oc apply -f -
for i in $(seq 1 90); do
    csv=$(project_oc get subscription.operators.coreos.com rhbk-operator -o jsonpath='{.status.installedCSV}')
    if [[ -n "$csv" ]]; then break; fi
    sleep 5
done
[[ -n "$csv" ]] || die 'No installed RHBK CSV. Check the Subscription and InstallPlan.'
project_oc wait --for=jsonpath='{.status.phase}'=Succeeded "csv/$csv" --timeout=5m
project_oc rollout status deployment/rhbk-operator --timeout=5m

log_step "3. Detected ingress domain $CLUSTER_DOMAIN"
log_step "4. Keycloak host $KEYCLOAK_HOSTNAME"
log_step '5. Preparing credentials, PostgreSQL, Keycloak and ai-apps'
# Keep passwords off disk and out of arguments. Never rotate on a rerun.
db_secret=$(project_oc get secret keycloak-db-secret --ignore-not-found -o name)
clients=$(project_oc get secret "$CLIENT_SECRET" --ignore-not-found -o name)
pvc=$(project_oc get pvc keycloak-pgsql --ignore-not-found -o name)
if [[ -n "$pvc" && ( -z "$db_secret" || -z "$clients" ) ]]; then
    die 'Existing PostgreSQL claim with missing credentials. Restore the original Secrets before retrying.'
fi
if [[ -z "$db_secret" ]]; then
    openssl rand -hex 32 | jq -Rce --arg ns "$DEPLOYMENT_NS" '
        select(test("^[a-f0-9]{64}$")) | {apiVersion:"v1",kind:"Secret",type:"Opaque",
        metadata:{name:"keycloak-db-secret",namespace:$ns},
        stringData:{username:"keycloak",dbname:"keycloak",password:.}}' | project_oc create -f -
fi
if [[ -z "$clients" ]]; then
    for i in 1 2 3; do openssl rand -hex 32; done |
        jq -Rnce --arg ns "$DEPLOYMENT_NS" --arg name "$CLIENT_SECRET" '
          [inputs] | select((unique|length)==3 and all(.[];test("^[a-f0-9]{64}$"))) |
          {apiVersion:"v1",kind:"Secret",type:"Opaque",metadata:{name:$name,namespace:$ns},
           stringData:{CHATBOT_WEB_CLIENT_SECRET:.[0],CHATBOT_MOBILE_CLIENT_SECRET:.[1],MAAS_CLIENT_SECRET:.[2]}}' |
        project_oc create -f -
fi
manifest postgresql | project_oc apply -f -
project_oc rollout status deployment/keycloak-pgsql --timeout=5m
manifest keycloak | project_oc apply -f -
project_oc wait --for=condition=Ready keycloak/keycloak --timeout=8m
existing=$(project_oc get keycloakrealmimport "$IMPORT" --ignore-not-found -o name)
if [[ -z "$existing" ]]; then
    # This known password is only for the two requested demo accounts.
    # The Operator resolves it from the Secret during the initial realm import.
    test_users=$(project_oc get secret "$TEST_USER_SECRET" --ignore-not-found -o name)
    if [[ -z "$test_users" ]]; then
        project_oc create -f - <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: $TEST_USER_SECRET
  namespace: $DEPLOYMENT_NS
type: Opaque
stringData:
  password: openshift
EOF
    fi
    realm_manifest | project_oc create -f -
fi
for i in $(seq 1 60); do
    conditions=$(project_oc get keycloakrealmimport "$IMPORT" -o json | jq -c '.status.conditions // []')
    if jq -e 'any(.[]; .type=="HasErrors" and .status=="True")' <<<"$conditions" >/dev/null; then
        die "Realm import failed. Inspect job/$IMPORT in $DEPLOYMENT_NS."
    fi
    if jq -e 'any(.[]; .type=="Done" and .status=="True")' <<<"$conditions" >/dev/null; then break; fi
    [[ "$i" != 60 ]] || die 'Timed out waiting for the realm import.'
    sleep 5
done

log_step '6. Verifying the public Keycloak issuer and TLS certificate'
for i in $(seq 1 30); do
    if curl -fsS --max-time 10 "$OIDC_ISSUER/.well-known/openid-configuration" |
       jq -e --arg issuer "$OIDC_ISSUER" '.issuer == $issuer' >/dev/null; then break; fi
    [[ "$i" != 30 ]] || die 'Live issuer unavailable or mismatched. Check the Route, TLS and database.'
    sleep 3
done
log_info "OIDC_ISSUER=$OIDC_ISSUER"

log_step '7. Configuring external OIDC on the MaaS tenant'
configure_maas

log_step "8. Connecting to existing MaaSModelRef $MODEL_NS/$MODEL_NAME"
publish_model_access

log_step '9. Configuring and deploying both chatbots from the shared image'
restart_apps=()
for app in "${APPS[@]}"; do
    existing=$(project_oc get secret "$app-config" --ignore-not-found -o name)
    if [[ -z "$existing" ]]; then
        project_oc get secret "$CLIENT_SECRET" -o json | app_secret "$app" | project_oc create -f -
    else
        # Keep credentials on stdin and patch only the optional settings that need changes.
        patch=$({
            project_oc get secret "$CLIENT_SECRET" -o json | app_secret "$app"
            project_oc get secret "$app-config" -o json
        } | jq -sc '.[0].stringData as $want | .[1].data as $live |
            if all(["APP_NAME","APP_ORIGIN","OIDC_ISSUER","CHATBOT_CLIENT_ID","CHATBOT_CLIENT_SECRET",
                 "MAAS_BASE_URL","MAAS_CLIENT_ID","MAAS_CLIENT_SECRET"][];
                . as $key | $live[$key]==($want[$key]|@base64))
            then . else error("Unexpected OIDC settings") end |
            ($want.MAAS_QUOTA_LOOKUP | fromjson) as $lookup |
            (($live.MAAS_QUOTA_LOOKUP // "") | @base64d | if . == "" then null else fromjson end) as $old |
            {metadata:{resourceVersion:.[1].metadata.resourceVersion},data:{}} |
            if $want.OTEL_EXPORTER_OTLP_METRICS_ENDPOINT != "" and ($live.OTEL_EXPORTER_OTLP_METRICS_ENDPOINT // "") == ""
            then .data.OTEL_EXPORTER_OTLP_METRICS_ENDPOINT=($want.OTEL_EXPORTER_OTLP_METRICS_ENDPOINT|@base64) else . end |
            if $old == null or ($old.baseUrl == $lookup.baseUrl and
              $old.subscriptionNamespace == $lookup.subscriptionNamespace and ($old.routes * $lookup.routes) != $old.routes)
            then .data.MAAS_QUOTA_LOOKUP=(((($old // {}) * $lookup) | tojson) | @base64) else . end |
            select(.data != {})') || die "Check OIDC settings and quota configuration in $app-config."
        if [[ -n "$patch" ]]; then
            project_oc patch secret "$app-config" --type=merge -p "$patch"
            restart_apps+=("$app")
        fi
    fi
done
helm upgrade --install "$APP_RELEASE" "$APP_CHART" -n "$DEPLOYMENT_NS" -f - \
    --wait --timeout 5m <<<"$APP_VALUES"
for app in "${restart_apps[@]+"${restart_apps[@]}"}"; do
    project_oc rollout restart "deployment/$app"
    project_oc rollout status "deployment/$app" --timeout=5m
done
for app in "${APPS[@]}"; do
    origin="https://$(app_host "$app")"
    curl -fsS --retry 6 --retry-delay 3 --retry-all-errors --max-time 12 "$origin/healthz" >/dev/null
    curl -fsS --max-time 20 -o /dev/null -w '%{redirect_url}' "$origin/auth/login" |
        jq -Rse --arg issuer "$OIDC_ISSUER" --arg app "$app" --arg origin "$origin" '
          startswith($issuer + "/protocol/openid-connect/auth?") and
          (split("?")[1] | split("&") |
             index("client_id=" + $app) != null and
             index("redirect_uri=" + (($origin + "/auth/callback") | @uri)) != null)' >/dev/null ||
        die "Unexpected login redirect from $app."
    log_info "$app ready at $origin (OIDC redirect verified)"
done
if "$DASHBOARD"; then
    log_step '10. Configuring the OpenShift AI Perses dashboard'
    if [[ "$dashboard_action" == apply ]]; then
        oc apply -n "$MONITORING_NS" -f - < openshift/perses-dashboard.yaml
    else
        log_info "Preserving existing manually managed dashboard $DASHBOARD_NAME."
    fi
    log_info "OpenShift AI → Observe & monitor → Dashboard → MaaS – Application Usage"
fi
log_info "Keycloak console https://$KEYCLOAK_HOSTNAME/admin/ (Secret keycloak-initial-admin)"
log_info "Sign in as alice or bob and select $MAAS_SUBSCRIPTION and $MODEL_NAME."
