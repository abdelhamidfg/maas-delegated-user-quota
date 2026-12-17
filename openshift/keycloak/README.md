# Single-project Keycloak and MaaS installer

Run [install.sh](../../install.sh) from the repository root. It creates one OpenShift project for the RHBK Operator, PostgreSQL, Keycloak, the realm import and both chatbots. The project name becomes `DEPLOYMENT_NS`. Supply an [existing MaaSModelRef](../maas/README.md) with `--maas-model [namespace/]name` on every install, preview and precheck. The model and gateway remain under the platform owner's management.

## Before installation

- Run `./install.sh maas-chatbots --maas-model rhoai-deploy/qwen25-05b-maas --precheck` for the [read-only prerequisite report](../maas/README.md#read-only-precheck). Only precheck mode requires Python 3.9+.
- Check access to the selected model reference and permissions to manage both demo grants in `models-as-a-service`. Keep the model in a separate project so cleanup preserves it.
- Use Bash, Helm 3, jq 1.6+, `envsubst` (gettext), OpenSSL, curl 7.71+ and the OpenShift CLI. The local preview needs only Bash, Helm, jq and envsubst.
- Use an OpenShift cluster with MaaS installed, reachable at `https://maas.<ingress-domain>`, a default storage class, the Red Hat Operators catalog and access to the pinned [Quay image](../../chart/values.yaml). The ingress domain needs wildcard DNS and a trusted TLS certificate.
- The installer needs permission to list Routes across projects, inspect CRDs, create a namespace and its resources, install a namespaced Operator and patch the shared MaaS tenant. Check the active context before installing.
- Choose a new project of at most 48 characters. The `chatbot-mobile-` prefix uses 15 characters of the 63-character DNS label limit. Subsequent runs accept the project created by this installer. Existing projects such as an independently managed `demo` or `maas-keycloak` are left alone.

## Preview or install

Preview uses a supplied domain, renders the actual Helm templates, and redacts secret values. It makes no cluster requests. The output is for inspection only.

```sh
./install.sh maas-chatbots --maas-model rhoai-deploy/qwen25-05b-maas --preview apps.cluster.example.com
```

For installation, omit the domain. The script reads it from `ingresses.config/cluster`. The [Operator subscription](operator.yaml) installs `rhbk-operator` from `redhat-operators` in `openshift-marketplace`. The installer and offline preview default to `stable-v26.6`. Set `RHBK_CHANNEL` explicitly to choose another compatible channel. The installer waits for the installed ClusterServiceVersion (CSV) to succeed.

```sh
oc whoami --show-server
./install.sh maas-chatbots --maas-model rhoai-deploy/qwen25-05b-maas
```

For the example project and domain, these are the generated endpoints.

| Resource | URL | OIDC client |
| --- | --- | --- |
| Keycloak issuer | `https://keycloak-maas-chatbots.apps.cluster.example.com/realms/ai-apps` | |
| MaaS | `https://maas.apps.cluster.example.com` | `maas` |
| Web | `https://chatbot-web-maas-chatbots.apps.cluster.example.com` | `chatbot-web` |
| Mobile | `https://chatbot-mobile-maas-chatbots.apps.cluster.example.com` | `chatbot-mobile` |

Each chatbot's origin supplies `rootUrl`, its only `webOrigins` entry and `APP_ORIGIN`. Its home URL (`baseUrl`) and `post.logout.redirect.uris` end in `/`. Its only login callback ends in `/auth/callback`. The [realm chart](../../openshift/ai-apps-realm) preserves the exported client IDs, scopes, mappers and token exchange settings. The script supplies overrides at render time. The [application chart](../../chart) uses the same hostnames and a single image for both deployments.

## What changes on the shared tenant

The installer sets `issuerUrl` to the verified live `ai-apps` issuer and `clientId` to `maas`. It selects the API by CRD availability.

| API | Project and resource | Field |
| --- | --- | --- |
| AITenant | `ai-tenants/models-as-a-service` | `spec.oidc` with a default JWKS TTL of 300 seconds |
| Older Tenant | `models-as-a-service/default-tenant` | `spec.externalOIDC` |

If another issuer or client is configured, the script stops before installation. Review the existing settings and their impact on other MaaS clients. Use `./install.sh maas-chatbots --maas-model rhoai-deploy/qwen25-05b-maas --replace-oidc` only when intentionally switching the shared tenant. A resource version check protects against concurrent updates during the patch. Tenant changes are independent of the app Helm release and remain if a later deployment step fails.

## Demo accounts

The installer adds `alice` and `bob` to the new `ai-apps` realm alongside the two service accounts. Both users belong to `standard-users` and can log in with `openshift` without a first-login password reset. This password is public. Use these accounts only in an isolated demo. Disable them or change their passwords in Keycloak after testing.

The installer creates the MaaS subscription `frontend-apps-subscription` and the authorization policy `frontend-apps-<project-name>` for `standard-users`. Reruns reuse a managed legacy policy named `qwen-<project-name>` if present. Only one project can own this subscription in `models-as-a-service` at a time. In either chatbot, select `frontend-apps-subscription` and then the model supplied through `--maas-model`. All group members can use this demo model.

**Existing installations** — The Operator skips an existing realm. To migrate an older installation, add the users and group memberships in Keycloak and update the client URLs, application `APP_ORIGIN` settings and Route hosts together. Rerunning the installer alone cannot migrate the old hosts or add accounts to a live realm.

## Perses and telemetry

The final installer step applies [the dashboard](../perses-dashboard.yaml) to `redhat-ods-monitoring`. It requires the `perses.dev/v1alpha2` PersesDashboard API and permission to read, create and patch dashboards. The monitoring stack must provide the Prometheus datasource and an OTLP HTTP collector. The precheck tests their presence. This step preserves a manually installed dashboard with the same resource name and display title. It stops on an unrelated name collision. Project cleanup leaves the dashboard in place.

By default, the installer sets the [metrics endpoint](../../docs/operations.md#application-metrics) in new app Secrets, fills empty endpoints on existing Secrets and restarts only the deployments whose Secrets it patched. Use `--skip-dashboard` to leave monitoring alone.

## Credentials and retries

| OpenShift Secret | Purpose |
| --- | --- |
| `keycloak-db-secret` | PostgreSQL username, database name and OpenSSL-generated password |
| `keycloak-initial-admin` | Bootstrap administrator created by the RHBK Operator |
| `ai-apps-client-secrets` | Three OpenSSL-generated client secrets referenced by the realm import |
| `ai-apps-test-users` | Shared demo password under the `password` key, used only during import |
| `chatbot-web-config`, `chatbot-mobile-config` | Each app's URLs, ID, own credential, shared MaaS credential and runtime settings |

The installer generates the database password and client secrets with `openssl rand -hex 32`. It passes values to OpenShift through stdin. Helm receives only hostnames and references. Runtime defaults come from [the example environment](../.env.example). Reruns verify identity fields and keep any custom TTL, model origin, CA and telemetry settings. After manual changes to runtime settings, restart the affected deployment to reload its Secret.

A 2 GiB persistent volume holds PostgreSQL data. Back up the database and corresponding Secrets together. If installation stops, resolve the reported issue and rerun the same command. A missing credential Secret alongside an existing claim requires restoring the original values. The Keycloak Operator imports a new realm once. Manage later changes to the live realm in Keycloak. Running the installer again cannot rotate an existing client's credential or edit an existing realm.

## Cleanup

**Deleting the project removes everything in it**, including Keycloak, PostgreSQL, the persistent volume claim, the Operator subscription, both applications, Secrets and any unrelated workloads in the project. Back up any data you need before cleanup. Check the active cluster and project name carefully.

```sh
oc whoami --show-server
./install.sh maas-chatbots --cleanup
```

Cleanup uses `oc` and `jq`. It also accepts `./install.sh --cleanup maas-chatbots`. Omit `--maas-model` and all other options when running cleanup.

1. If the project exists, the script checks for the label `app.kubernetes.io/managed-by=maas-chatbot-setup`. A missing or different label stops cleanup before any resources change.
2. The script removes `spec.oidc` on the AITenant or `spec.externalOIDC` on the older Tenant only when the issuer matches this project's `ai-apps` realm and the client is `maas`. A conflicting update or failed patch stops project deletion. If the tenant uses another issuer or client, cleanup leaves its configuration unchanged and proceeds with project deletion.
3. The script removes the managed `frontend-apps-subscription` subscription and its authorization policy (`frontend-apps-<project-name>` or the legacy `qwen-<project-name>`) from `models-as-a-service`. Both must match the ownership labels and model reference if present.
4. The script deletes the project and waits up to five minutes. You can rerun cleanup after a partial removal. If the project is already gone, it still checks for a matching leftover OIDC configuration.

Cleanup preserves the shared MaaS tenant and unrelated models, policies and subscriptions. It leaves the gateway configuration, shared dashboard and model references in other projects intact. Any shared endpoint override persists. If installation used `--replace-oidc`, cleanup clears the matching demo configuration without restoring the previous provider.

## Verification

The installer waits for the Operator, PostgreSQL, Keycloak and the realm import. It verifies TLS and the issuer via OIDC discovery, reads back the tenant configuration, waits for both grants to become active and the selected reference to reach Ready, then checks the Helm release, both health endpoints and OIDC login redirects. For a manual check, open each chatbot and log in with an entitled user.

```sh
oc get keycloak,keycloakrealmimport,pvc,deploy,route -n maas-chatbots
oc get keycloakrealmimport ai-apps-import -n maas-chatbots -o jsonpath='{.status.conditions}'
```

Run the offline installer tests with Python 3.9+, PyYAML, Node.js and the local tools above. The tests use real Helm rendering, OpenSSL and the application's configuration parser. Local stand-ins handle cluster operations and HTTP requests.

```sh
python3 -B -m unittest discover -s test -p 'test*.py' -v
```

## Upstream source

Adapted from the Apache-2.0 [MaaS guide installer](https://github.com/rh-aiservices-bu/rhoai-maas-guide/blob/a42bf1fb0da1725a8b8bf30c9d3204ea874ea832/manifests/09-external-oidc/setup-keycloak.sh) and [Keycloak manifests](https://github.com/rh-aiservices-bu/rhoai-maas-guide/tree/a42bf1fb0da1725a8b8bf30c9d3204ea874ea832/manifests/09-external-oidc/keycloak). See [LICENSE](LICENSE). This adaptation parameterizes the project, Operator channel and hostname, adds a PostgreSQL claim, uses edge TLS and the repo's `ai-apps` realm, and deploys both applications. It omits the upstream simulator grants and limits cleanup to the installer project, its managed grants and matching OIDC configuration.
