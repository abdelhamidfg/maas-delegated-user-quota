# Sourced by install.sh. Only the access grants belong to this demo.
export MODEL_NAME=${EXISTING_MODEL##*/} MODEL_NS=
if [[ "$EXISTING_MODEL" == */* ]]; then MODEL_NS=${EXISTING_MODEL%/*}; fi
maas_gateway=(gateway.gateway.networking.k8s.io maas-default-gateway -n openshift-ingress)
export MAAS_SUBSCRIPTION=frontend-apps-subscription
export MAAS_AUTH_POLICY="frontend-apps-$DEPLOYMENT_NS"
export MAAS_TOKENS_PER_MINUTE=${MAAS_TOKENS_PER_MINUTE:-500}
if ! "$CLEANUP"; then
    [[ "$MAAS_TOKENS_PER_MINUTE" =~ ^([1-9][0-9]{0,8}|1000000000)$ ]] ||
        die 'MAAS_TOKENS_PER_MINUTE must be an integer from 1 to 1000000000.'
fi

# Reuse an earlier installation's policy in place. model_access verifies
# ownership before applying or removing either grant.
select_auth_policy() {
    local kind=maasauthpolicies.maas.opendatahub.io legacy="qwen-$DEPLOYMENT_NS" old current
    old=$(oc get "$kind/$legacy" -n models-as-a-service --ignore-not-found -o name)
    if [[ -n "$old" ]]; then
        current=$(oc get "$kind/$MAAS_AUTH_POLICY" -n models-as-a-service --ignore-not-found -o name)
        [[ -z "$current" ]] || die "Both $legacy and $MAAS_AUTH_POLICY exist. Review policy ownership before continuing."
        MAAS_AUTH_POLICY=$legacy
        log_info "Found legacy MaaSAuthPolicy $legacy. Its model is specified by spec.modelRefs."
    fi
}

grant_manifest() {
    envsubst '${MODEL_NS} ${MODEL_NAME} ${MAAS_SUBSCRIPTION} ${MAAS_AUTH_POLICY} ${DEPLOYMENT_NS} ${MAAS_TOKENS_PER_MINUTE}' \
        < "openshift/maas/$1.yaml"
}

existing_model_plan() {
    local ref addresses
    if [[ -n "$MODEL_NS" ]]; then
        ref=$(oc get maasmodelrefs.maas.opendatahub.io "$MODEL_NAME" -n "$MODEL_NS" -o json) || return 1
    else
        ref=$(oc get maasmodelrefs.maas.opendatahub.io -A --field-selector="metadata.name=$MODEL_NAME" -o json) ||
            die 'Cannot list MaaSModelRefs. Use --maas-model namespace/name for a scoped lookup.'
    fi
    addresses=$(oc get "${maas_gateway[@]}" -o json | jq -c '.status.addresses // []') || return 1
    jq -ce --arg name "$MODEL_NAME" --arg ns "$MODEL_NS" --arg origin "$MAAS_BASE_URL" \
        --argjson addresses "$addresses" --argjson allow "$SET_MODEL_ENDPOINT" \
        -f openshift/maas/existing-model.jq <<<"$ref"
}

resolve_existing_model() {
    local plan
    plan=$(existing_model_plan) || die "Cannot use MaaSModelRef/$EXISTING_MODEL."
    MODEL_NS=$(jq -er .namespace <<<"$plan")
    MODEL_UID=$(jq -er '.uid | select(length > 0)' <<<"$plan") || die 'Missing MaaSModelRef UID.'
    if jq -e '.patch | length > 0' <<<"$plan" >/dev/null; then
        log_info "Step 8 will publish $MAAS_BASE_URL for all clients of $MODEL_NS/$MODEL_NAME."
    elif jq -e '.pending' <<<"$plan" >/dev/null; then
        log_info "The model endpoint is pending. Step 8 will check it after both grants are active."
    fi
    log_info "Reusing MaaSModelRef $MODEL_NS/$MODEL_NAME for standard-users."
}

# Governance can publish a load balancer URL only after the grants become
# active. Use the same gateway, origin and opt-in checks at both stages.
verify_model_endpoint() {
    local stage=$1 plan patch
    plan=$(existing_model_plan) || die "Cannot verify MaaSModelRef $MODEL_NS/$MODEL_NAME $stage."
    jq -e --arg uid "$MODEL_UID" '.uid == $uid' <<<"$plan" >/dev/null ||
        die 'The selected MaaSModelRef changed during installation. Review and retry.'
    if [[ "$stage" == published ]]; then
        jq -e '.ready' <<<"$plan" >/dev/null || die "MaaSModelRef $MODEL_NS/$MODEL_NAME is no longer Ready."
    fi
    patch=$(jq -c '.patch' <<<"$plan")
    if [[ "$patch" != '[]' ]]; then
        log_info "Setting the shared endpoint for $MODEL_NS/$MODEL_NAME to $MAAS_BASE_URL."
        oc patch maasmodelrefs.maas.opendatahub.io "$MODEL_NAME" -n "$MODEL_NS" --type=json -p "$patch" ||
            die "Could not update $MODEL_NS/$MODEL_NAME. Check patch permissions or concurrent changes."
    fi
    if jq -e '.wait' <<<"$plan" >/dev/null; then
        wait_maas_resource "$MODEL_NS" "maasmodelref/$MODEL_NAME" "jsonpath={.status.endpoint}=$MAAS_BASE_URL"
        plan=$(existing_model_plan) || die "Cannot verify $MODEL_NS/$MODEL_NAME after endpoint update."
        jq -e --arg uid "$MODEL_UID" --arg stage "$stage" '
            .uid == $uid and (.wait | not) and (.pending | not) and ($stage != "published" or .ready)
        ' <<<"$plan" >/dev/null || die "MaaSModelRef $MODEL_NS/$MODEL_NAME changed during endpoint update."
    fi
    if [[ "$stage" == published ]]; then
        MODEL_ROUTE=$(jq -er .route <<<"$plan")
    fi
}

check_model_platform() {
    oc get crd \
        gateways.gateway.networking.k8s.io httproutes.gateway.networking.k8s.io \
        maasmodelrefs.maas.opendatahub.io maassubscriptions.maas.opendatahub.io \
        maasauthpolicies.maas.opendatahub.io -o name >/dev/null ||
        die 'Missing MaaS or Gateway API resources. See openshift/maas/README.md.'
    oc wait -n openshift-ingress --for=condition=Programmed \
        gateway.gateway.networking.k8s.io/maas-default-gateway --timeout=2m ||
        die 'The MaaS gateway must be installed and Programmed in openshift-ingress.'
    oc wait --for=condition=Ready "${tenant[@]}" --timeout=2m ||
        die 'The shared MaaS tenant is not Ready.'
}

# During controller restarts, admission can fail before the request is validated.
# Retry only that specific outage. Keep validation and ownership checks on every retry.
apply_grant() {
    local file=$1 namespace=$2 manifest result attempt
    manifest=$(grant_manifest "$file")
    for ((attempt=1; attempt<=13; attempt++)); do
        if result=$(oc apply -n "$namespace" -f - <<<"$manifest" 2>&1); then
            printf '%s\n' "$result"
            return 0
        fi
        if [[ "$result" != *'failed calling webhook "vmaas'* ||
              "$result" != *'no endpoints available for service "maas-controller-webhook-service"'* ]]; then
            die "$result"
        fi
        if (( attempt == 13 )); then
            die "$result. Check MaaS controller readiness and rerun ./install.sh $DEPLOYMENT_NS --maas-model $MODEL_NS/$MODEL_NAME after recovery."
        fi
        log_info "MaaS webhook has no ready endpoints. Retrying $file in 10s ($attempt/12)."
        sleep 10
        model_access check
    done
}

# Check both objects before changing either. Never adopt an unrelated resource
# with the same name in the shared namespace.
model_access() {
    local action=$1 grant current
    local grants=("maassubscriptions.maas.opendatahub.io/$MAAS_SUBSCRIPTION"
                  "maasauthpolicies.maas.opendatahub.io/$MAAS_AUTH_POLICY")
    local present=()
    for grant in "${grants[@]}"; do
        current=$(oc get "$grant" -n models-as-a-service --ignore-not-found -o json)
        if [[ -n "$current" ]]; then
            # Require matching ownership and a recorded target, or a legacy local Qwen grant.
            jq -e --arg project "$DEPLOYMENT_NS" '
                .metadata.labels["app.kubernetes.io/managed-by"] == "maas-chatbot-setup" and
                .metadata.labels["app.kubernetes.io/instance"] == $project and
                (.spec.modelRefs | length) == 1 and
                (.spec.modelRefs[0] as $ref |
                  if .metadata.annotations["maas-chatbot-setup/model-ref"] then
                    .metadata.annotations["maas-chatbot-setup/model-ref"] == ($ref.namespace + "/" + $ref.name)
                  else $ref.namespace == $project and
                    ($ref.name == "qwen25-05b-llmd" or $ref.name == "qwen25-05b-vllm") end)
            ' <<<"$current" >/dev/null || die "Refusing to change unrelated $grant."
            present+=("$grant")
        fi
    done
    case "$action" in
        check) return ;;
        remove)
            if (( ${#present[@]} )); then
                for grant in "${present[@]}"; do
                    oc delete "$grant" -n models-as-a-service --ignore-not-found --timeout=2m
                done
            fi ;;
        publish)
            apply_grant subscription models-as-a-service
            apply_grant auth-policy models-as-a-service
            for grant in "${grants[@]}"; do
                wait_maas_resource models-as-a-service "$grant" 'jsonpath={.status.phase}=Active'
            done ;;
    esac
}

wait_maas_resource() {
    local namespace=$1 resource=$2 expected=$3
    if ! oc -n "$namespace" wait --for="$expected" "$resource" --timeout=5m; then
        oc -n "$namespace" get "$resource" -o json | jq -r '
            .status | "Phase: \(.phase // "unknown")",
            (.conditions[]? | "\(.type)=\(.status) (\(.reason)) \(.message)")' >&2 || true
        die "Expected $expected on $resource in $namespace."
    fi
}

publish_model_access() {
    verify_model_endpoint runtime
    log_info "Applying MaaS subscription $MAAS_SUBSCRIPTION and authorization policy $MAAS_AUTH_POLICY for $MODEL_NS/$MODEL_NAME."
    model_access publish
    wait_maas_resource "$MODEL_NS" "maasmodelref/$MODEL_NAME" 'jsonpath={.status.phase}=Ready'
    verify_model_endpoint published
    log_info "$MODEL_NAME is Ready. MaaS subscription $MAAS_SUBSCRIPTION grants standard-users $MAAS_TOKENS_PER_MINUTE tokens per configured window."
}
