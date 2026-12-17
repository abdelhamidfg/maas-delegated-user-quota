# Connect the chatbots to an existing MaaS model

The [installer](../../install.sh) requires `--maas-model` for installation, reruns, precheck and preview. The platform owner provides a chat-capable model registered with MaaS. Model deployment, registration, routing and removal are outside the installer's scope.

## Select a reference

```sh
oc get maasmodelrefs.maas.opendatahub.io -A
./install.sh demo3 --maas-model rhoai-deploy/qwen25-05b-maas --precheck
./install.sh demo3 --maas-model rhoai-deploy/qwen25-05b-maas
```

Use the namespace and `metadata.name` of the MaaSModelRef. A bare name requires cluster-wide list permission and must resolve uniquely. A scoped lookup uses only the named project. Offline preview always requires the namespace.

```sh
./install.sh demo3 --maas-model rhoai-deploy/qwen25-05b-maas --preview apps.cluster.example.com
```

## OpenShift AI 3.5 prerequisites

- Use the [Keycloak installer prerequisites](../keycloak/README.md#before-installation) and a working MaaS platform with a ready tenant, API, controller, database, authorization and rate limiting.
- The reference must be Ready or have `RuntimeReady=True`. Its HTTPRoute must be in the model namespace and use `openshift-ingress/maas-default-gateway`. The installer never changes gateway allowlists.
- The published endpoint must use `https://maas.<ingress-domain>`. A runtime-ready reference awaiting governance may initially lack an endpoint. After applying both grants, the installer requires a Ready reference and checks the endpoint again.
- Allow the installing account to read and watch the reference and manage the two demo grants in `models-as-a-service`. Use a separate project for the shared model because cleanup deletes the entire chatbot project.
- Prepare [Perses and telemetry](../keycloak/README.md#perses-and-telemetry) or use `--skip-dashboard`.

## Access and quotas

Step 8 applies both resources in `models-as-a-service` for the Keycloak group `standard-users`.

| Manifest | Resource | Purpose |
| --- | --- | --- |
| [subscription.yaml](subscription.yaml) | `frontend-apps-subscription` | Sets the token rate limit on the selected model |
| [auth-policy.yaml](auth-policy.yaml) | `frontend-apps-<project>` | Authorizes the group to use that model |

The policy name identifies the chatbot project. The `spec.modelRefs` field in both grants selects the model. For example, a new installation with `./install.sh demo6 --maas-model=llm/llama-scout-17b` creates `frontend-apps-demo6` and points both grants at `llm/llama-scout-17b`. Older installations use `qwen-<project>` even for other models. Reruns and cleanup reuse that policy after verifying ownership. Offline preview always shows the new name.

Only one project can own the subscription at a time. To switch references, rerun with the same application project and a new `--maas-model` value. The installer updates both grants after validating the new reference. Existing workloads and gateway rules from earlier installations remain in place.

The default limit is 500 tokens per four minutes. The existing variable `MAAS_TOKENS_PER_MINUTE` changes the count for this four-minute window. Supply any custom value on each run.

```sh
MAAS_TOKENS_PER_MINUTE=5000 ./install.sh demo3 --maas-model rhoai-deploy/qwen25-05b-maas
```

### Verify token accounting

The subscription sets `spec.tokenMetadata.costCenter` to `frontend-apps` and `organizationId` to the chatbot project. These are demo attribution values. The quota counters still use the subscription, model and user. On gateways affected by [Kuadrant issue 391](https://github.com/Kuadrant/wasm-shim/issues/391), missing telemetry fields can prevent both the quota check and the usage report from reaching Limitador. With `failureMode: allow`, requests can succeed even when the policy reports `Enforced=True`.

If requests keep succeeding after the limit, check the subscription and look for missing fields in the gateway logs. The log filter below prints only matching field errors.

```sh
oc get maassubscription frontend-apps-subscription -n models-as-a-service \
  -o jsonpath='{.spec.tokenMetadata}{"\n"}{.spec.modelRefs}{"\n"}'
oc logs -n openshift-ingress deployment/maas-default-gateway-data-science-gateway-class \
  --all-pods=true --since=10m | grep -Eo 'NoSuchKey\("(costCenter|organizationId)"\)'
```

Use the [quota walkthrough](../../README.md#user-guide-for-testing-quotas) to confirm the next request returns HTTP 429 after one user exhausts the allowance. Check that the model reports `usage.total_tokens` in completed responses. A missing balance in the playground alone does not establish whether enforcement works.

### Remaining tokens in the playground

Step 9 configures `MAAS_QUOTA_LOOKUP` in both application Secrets using the selected MaaSModelRef and its published HTTPRoute. Offline preview shows `<httpRouteName>` because the route is known only during installation. The lookup uses the internal Limitador service when the gateway omits the remaining-token header. The application pods must be able to reach that service.

Rerun the installer with the same project and model to update older Secrets. It preserves custom Limitador endpoints and subscription namespaces. For the default service it updates the selected model's mapping and retains other route entries. A configuration change restarts the affected chatbot and ends its in-memory sessions. See the [manual lookup settings](../../docs/operations.md#try-the-demo) for other deployments.

## Shared endpoint override

The chatbot checks the origin of model URLs before sending an API key. On some clusters the gateway advertises its cloud load balancer while the chatbot uses the public OpenShift Route. Verify that `https://maas.<ingress-domain>` serves this gateway and that the model owner approves changing the published URL for all clients.

```sh
./install.sh demo3 --maas-model rhoai-deploy/qwen25-05b-maas --set-model-endpoint --precheck
./install.sh demo3 --maas-model rhoai-deploy/qwen25-05b-maas --set-model-endpoint
```

Precheck reports the planned override or a pending endpoint and checks patch permission when needed without writing. Step 8 checks the endpoint before applying the grants and again when the model becomes Ready. Some models only publish an endpoint after both grants become Active.

If step 8 stops because the model advertises the gateway load balancer, keep the project and grants. After confirming the public Route and obtaining model owner approval, rerun the same command with `--set-model-endpoint` as shown for `demo6` below.

```sh
./install.sh demo6 --maas-model llm/llama-scout-17b --set-model-endpoint
```

This option sets `spec.endpointOverride` only for a root HTTPS URL whose hostname matches a current `maas-default-gateway` status address. The installer refuses unrelated hosts, conflicting explicit overrides and load balancer URLs with model paths. The patch checks the reference UID and resource version. The installer waits for the controller to update `status.endpoint` and verifies the result. The override affects all clients and persists after cleanup. Subsequent runs can omit `--set-model-endpoint` and keep `--maas-model`.

## Read-only precheck

Run the [precheck](precheck.py) from the repository root before installing. It uses Python 3.9+ with the standard library. Pick the target cluster in `oc` first.

```sh
./install.sh demo3 --maas-model rhoai-deploy/qwen25-05b-maas --precheck
```

You can also use `./install.sh --maas-model rhoai-deploy/qwen25-05b-maas --precheck` to check the selected model and platform without choosing an application project. Providing the project name adds namespace ownership, project-specific permissions, Route collisions, the intended OIDC issuer and existing model grant checks. A new project does not need to exist.

The command reads the active cluster through `oc whoami`, `oc get` and `oc auth can-i`. It also makes one HTTPS GET to the public MaaS model list without credentials. A 401 or 403 confirms that the endpoint responded, while user authorization remains untested. It never installs resources, creates API keys, logs in as a demo user, or changes the tenant. It cannot be combined with other modes. Use `--preview <ingress-domain>` with a scoped model name to render manifests without cluster access.

| Result | Meaning |
| --- | --- |
| `PASS` | The check observed the expected state. |
| `FAIL` | A requirement is missing, unhealthy or conflicting. The line includes a suggested action. |
| `UNKNOWN` | A required check could not be verified, for example because access was denied. |
| `WARN` | Review an optional component, nonstandard installation layout or omitted project-specific check. |

Precheck continues after individual failures and prints totals at the end. Exit code 1 indicates at least one `FAIL` or `UNKNOWN`. Exit code 0 means all required automated checks passed. Review the manual checks even after a successful result. Cluster access is required for precheck, so a missing login stops the cluster checks.

The report checks local tools, OpenShift and OpenShift AI versions, Operator status, MaaS components, gateway and model status, authorization, monitoring, storage and installer permissions. The database check requests a presence marker for `DB_CONNECTION_URL`. Verify connectivity, pull permissions, capacity and future Route certificates separately.

## Verify access

```sh
oc get maasmodelref qwen25-05b-maas -n rhoai-deploy -o yaml
oc get maassubscription frontend-apps-subscription -n models-as-a-service
oc get maasauthpolicy -n models-as-a-service -l app.kubernetes.io/instance=demo3
```

Check that both grants are Active and that the reference is Ready. For `GovernanceAttached=False` with `NoPairingFound`, compare the namespace and name in both grants with the selected reference. If the MaaS controller webhook has no ready endpoints, the installer retries grant admission for up to two minutes. Check controller health before rerunning the same command.

Sign in to either chatbot as `alice` or `bob`, select `frontend-apps-subscription`, choose the shared model and send a short prompt. This exercises subscription discovery, key creation and inference.

[Cleanup](../keycloak/README.md#cleanup) takes the project name alone, for example `./install.sh demo3 --cleanup`. It removes the managed grants, matching OIDC settings and the entire application project. It leaves models in other namespaces and the shared dashboard intact.
