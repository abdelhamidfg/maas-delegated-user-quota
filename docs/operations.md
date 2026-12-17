# Deployment and operations guide

Run commands from the repository root. For the full installer workflow, start with the [quickstart](../README.md#deploy). The manual deployment options below are independent alternatives.

## Manual Keycloak prerequisite for a new environment

The [ai-apps realm chart](../openshift/ai-apps-realm/README.md) renders a Keycloak Operator `KeycloakRealmImport` from the supplied export. Install it once in the Keycloak project for a new realm. It is independent of the application release. Skip the import if `ai-apps` already exists.

1. For a fresh environment, [set the client URLs](../openshift/ai-apps-realm/README.md#prepare-the-client-urls) and [generate matching realm and application manifests](../openshift/ai-apps-realm/README.md#generate-new-client-credentials). The generator creates distinct web and mobile client credentials and one shared MaaS credential. Use `--inline` only for an isolated demo where all readers of the import CR are trusted with the credentials.
2. If you already have credentials, skip generation and [reuse the existing Secrets](../openshift/ai-apps-realm/README.md#1-reuse-the-existing-credentials) with the realm Helm chart.
3. Provision human test users in Keycloak or through federation. Assign a group entitled to a MaaS subscription and a model. The supplied export contains service accounts only. Configure [MaaS external OIDC](https://opendatahub-io.github.io/models-as-a-service/latest/advanced-administration/external-oidc/) for the issuer and the `maas` client.

## Deploy web and mobile from one image

Both deployments run the same responsive Node.js application. The server reads its application name from `APP_NAME` and uses it for the UI and OpenTelemetry metrics. Each deployment reads a single Secret. The browser client ID is configured independently of the name. Both clients use the same MaaS exchange client.

| Deployment | Secret | APP_NAME | CHATBOT_CLIENT_ID |
| --- | --- | --- | --- |
| chatbot-web | chatbot-web-config | chatbot-web | chatbot-web |
| chatbot-mobile | chatbot-mobile-config | chatbot-mobile | chatbot-mobile |

### Select the OpenShift project

Run commands from the project root. Set `PROJECT` to your OpenShift project name. For a new project, create it first with `oc new-project "$PROJECT"`.

```sh
export PROJECT=models-as-a-service
oc get project "$PROJECT"
oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}{"\n"}'
```

### Prepare the application Secrets

Skip manual creation if you already created both application Secrets with the generator.

Reuse the two existing Secrets when switching deployment methods in the same project. For a fresh installation, start with `openshift/.env.example` in separate ignored files, `.env.chatbot-web` and `.env.chatbot-mobile`. Set the fields in the table, the deployment's HTTPS `APP_ORIGIN`, its distinct `CHATBOT_CLIENT_SECRET`, the shared MaaS settings and the optional metrics endpoint. Keep `PORT=8080`. The default OpenShift route host follows `<deployment>-<project>.<ingress-domain>`. Changing projects changes these default URLs.

The realm chart includes both confidential chatbots with the `maas-audience` scope and the `maas` exchange client. For a manual setup, register all three in the same realm. Set the valid redirect URI to that client's own `<APP_ORIGIN>/auth/callback` and the post-logout redirect URI to `<APP_ORIGIN>/`. The server uses Authorization Code with PKCE. On a fresh installation, create the two Secrets once.

```sh
for app in chatbot-web chatbot-mobile; do
  oc create secret generic "$app-config" --from-env-file=".env.$app" -n "$PROJECT"
done
```

### Automatic ephemeral key renewal

Set the following runtime values in both application Secrets. The Helm chart and plain YAML only reference the Secrets. For existing installations, merge these fields without replacing the OIDC credentials, quota configuration or telemetry settings.

```sh
for app in chatbot-web chatbot-mobile; do
  oc patch secret "$app-config" -n "$PROJECT" --type=merge \
    -p '{"stringData":{"KEY_AUTO_RENEW":"true","KEY_TTL_MINUTES":"60","KEY_RENEW_BEFORE_MINUTES":"5","SESSION_TTL_MINUTES":"480","SESSION_IDLE_MINUTES":"30"}}'
done
```

Deploy the new image after patching. If only the Secret changed, restart the corresponding Deployment. A running Node.js process reads its configuration at startup.

| Secret field | Example | Effect |
| --- | --- | --- |
| `KEY_AUTO_RENEW` | `true` | Enables on-demand replacements. Missing or `false` preserves the original key-length session. |
| `KEY_TTL_MINUTES` | `60` | Requested lifetime for each ephemeral key, 1–60 whole minutes. |
| `KEY_RENEW_BEFORE_MINUTES` | `5` | Renew on the next model lookup or chat with this much time left or less. Must be positive and shorter than the key lifetime. |
| `SESSION_TTL_MINUTES` | `480` | Absolute session lifetime, including time spent idle. |
| `SESSION_IDLE_MINUTES` | `30` | Maximum time between model or chat requests. Reading session metadata does not extend it. |

The server keeps the original OIDC client's refresh token in memory and follows refresh token rotation. During active use it refreshes Keycloak credentials independently of the longer MaaS key lifetime. When a key is due or already expired, it exchanges a fresh user access token, checks subscription ownership, mints replacements for due keys, and rediscovers allowed models before continuing the chat. Concurrent requests in one session share a refresh. The backend never automatically replays an inference request. Existing token quotas still apply.

The browser receives only session metadata including each subscription's `keyGeneration` (starts at 1) and `keyExpiresAt` (Unix milliseconds). The user must sign in again if Keycloak rejects the refresh grant or the local session ends. Keycloak session limits may shorten the configured session. If the provider issues no refresh token, the session is capped at the original key lifetime. No offline access is requested.

For a short test set `KEY_TTL_MINUTES=1` and `KEY_RENEW_BEFORE_MINUTES=0.5` in the test deployment's Secret. After a restart and sign-in, select a model and send a chat. After 35 seconds send a follow-up and verify that `/api/session` shows generation 2 with a later expiry. Let the second key expire and request models again to check generation 3. Restore the normal values and roll out the deployment again.

### Deploy from Quay

The [Helm chart](../chart) and [plain OpenShift YAML](../openshift/quay.yaml) pin both applications to the same Linux AMD64 image digest from [quay.io/asoliman/maas-user-quota-demo:1.1.0](https://quay.io/repository/asoliman/maas-user-quota-demo?tab=tags). Choose one method per project. Both create two Deployments, two Services and two HTTPS Routes. Application credentials stay in the existing Secrets. No OpenShift build or ImageStream is required.

The defaults assume the image is publicly readable. Check anonymous access before replacing an existing deployment.

```sh
skopeo inspect --no-creds --no-tags --format '{{.Digest}}' docker://quay.io/asoliman/maas-user-quota-demo:1.1.0
```

**Private Quay repositories** require pull access in the target project. Use a registry Secret such as `quay-pull` backed by a read-only Quay robot account. Your local Podman login only authorizes your workstation. If the cluster already has access, omit the pull Secret options.

#### Helm for a new install or a Helm-managed release

```sh
helm upgrade --install maas-user-quota-demo ./chart \
  --namespace "$PROJECT" --wait --timeout 5m
```

Add `--set 'imagePullSecrets[0].name=quay-pull'` for a private image. Override the full image reference with `--set-string image="$IMAGE"`. The [chart values](../chart/values.yaml) also support custom Route hosts, Secret names and disabling either deployment. Keep each host aligned with its Secret and Keycloak redirects. Use one release per project because application names are fixed by the values.

#### Plain YAML for the existing oc-managed deployments or a fresh project

The current `models-as-a-service` deployments were created using `oc`. Use this path to keep their existing ownership. A new Helm release will encounter ownership conflicts with those resources. Changing the image restarts the pods and ends active sessions.

```sh
oc apply -n "$PROJECT" --dry-run=server -f openshift/quay.yaml
oc apply -n "$PROJECT" -f openshift/quay.yaml
```

For a private image, add `imagePullSecrets: [{name: quay-pull}]` under each Deployment's `spec.template.spec` before applying. Alternatively, render customized YAML directly from Helm and apply it with `oc`.

```sh
helm template maas-user-quota-demo ./chart --no-hooks \
  --namespace "$PROJECT" --set 'imagePullSecrets[0].name=quay-pull' | oc apply -n "$PROJECT" -f -
```

Check either deployment method with these commands.

```sh
for app in chatbot-web chatbot-mobile; do
  oc rollout status "deployment/$app" -n "$PROJECT" --timeout=180s
  oc get route "$app" -n "$PROJECT" -o jsonpath='https://{.spec.host}{"\n"}'
done
```

For these manual deployment methods, install the Perses dashboard separately with `oc apply -f openshift/perses-dashboard.yaml`.

### Publish a new Quay image with Podman

Use a new version tag for each build. On Apple Silicon, select the architecture of the OpenShift worker nodes explicitly.

```sh
podman login quay.io
export IMAGE=quay.io/asoliman/maas-user-quota-demo:1.1.1
podman build --platform linux/amd64 -t "$IMAGE" ./maas-playground-app
podman push --digestfile /tmp/maas-user-quota-demo.digest "$IMAGE"
export IMAGE="quay.io/asoliman/maas-user-quota-demo@$(cat /tmp/maas-user-quota-demo.digest)"
```

Use the digest reference with the Helm image override above. To update the checked-in defaults, set `image` in `chart/values.yaml`, then regenerate the plain YAML.

```sh
helm lint --strict ./chart
helm template maas-user-quota-demo ./chart --no-hooks > openshift/quay.yaml
```

### Alternative build using the OpenShift integrated registry

The deployment script reads the image digest once and pins both deployments to it. Use this method for projects managed with `oc`.

```sh
COPYFILE_DISABLE=1 tar --format=ustar -czf /tmp/maas-playground-linux-src.tgz \
  -C maas-playground-app Dockerfile package.json package-lock.json \
  app.js config.js maas.js quota.js server.js telemetry.js public
oc apply -n "$PROJECT" -f openshift/build.yaml
oc start-build maas-playground -n "$PROJECT" --from-archive=/tmp/maas-playground-linux-src.tgz --follow --wait
bash openshift/deploy-chatbots.sh "$PROJECT"
oc apply -f openshift/perses-dashboard.yaml
```

After editing a Secret, restart the corresponding deployment to reload the pod environment. For example, run `oc rollout restart deployment/chatbot-web -n models-as-a-service`. The original single-deployment demo can stay scaled to zero during these builds.

### Application metrics

The installer enables the existing OpenTelemetry Collector by default. For manual deployments, set these values in both application Secrets.

```dotenv
OTEL_EXPORTER_OTLP_METRICS_ENDPOINT=http://data-science-collector-collector.redhat-ods-monitoring.svc:4318/v1/metrics
OTEL_METRIC_EXPORT_INTERVAL=15000
```

In OpenShift AI, open **Observe & monitor → Dashboard → MaaS – Application Usage** with an account that can view cluster metrics. The console discovers the dashboard by its `dashboard-` prefix and uses the `-admin` suffix to restrict visibility. Its relative URL is `/observe-and-monitor/dashboard?dashboard=dashboard-5-maas-application-usage-admin`.

The dashboard in `redhat-ods-monitoring` uses `data-science-prometheus-datasource`. Filter by application, subscription or model. The cards and table show usage during the selected period. The charts show running totals and P95 latency from the start of that period. With no requests, counts stay at zero and latency has no samples.

The dashboard subtracts each pod's counter at the start of the period from its last observed value. A new series starts with its first event, so the dashboard includes that first count. Results follow the export and scrape times. A monitoring gap at the start can make an existing series look new, and a process restart within the same pod can lose counts. Use these figures for monitoring rather than billing.

The chatbot records inference latency before the optional quota lookup. The token counter uses prompt and completion counts when both are present. A total by itself appears as `unsplit`. Successful HTTP responses without usable counts increment the missing-usage counter. Failed calls and rate limits appear in the request counter. The application reports the usage it receives from the model. Gateway accounting covers other clients and requests that never return usage to the application.

```promql
sum by (application, subscription, model, token_type) (
  (last_over_time(maas_application_tokens_total[5m]) - maas_application_tokens_total offset 5m) >= 0
  or last_over_time(maas_application_tokens_total[5m])
)
```

## Original single-deployment setup

Run the commands from this repository in the intended OpenShift project. The build uses the integrated image registry and needs access to the Red Hat UBI registry and npm.

1. Create the build resources and reserve the HTTPS route. Record the hostname.

   ```sh
   oc project
   oc apply -f openshift/build.yaml
   oc apply -f openshift/route.yaml
   oc get route maas-playground -o jsonpath='{.spec.host}{"\n"}'
   ```

2. Copy the configuration example to a private local file. Set `APP_ORIGIN` to `https://` followed by the route hostname, enter both client secrets, and verify the realm issuer and MaaS URL. Keep the supplied port of 8080 for these manifests.

   ```sh
   umask 077
   cp openshift/.env.example .env
   ```

   Create the single runtime configuration Secret after editing `.env`.

   ```sh
   oc create secret generic maas-playground-config --from-env-file=.env \
     --dry-run=client -o yaml | oc apply --server-side -f -
   ```

   For a private issuing CA, add `NODE_EXTRA_CA_CERTS=/var/run/playground/trust/ca.pem` to `.env` and include `--from-file=ca.pem=/path/to/ca-bundle.pem` in the same Secret creation command. The pod mounts that bundle. If model routes use another trusted origin, list its full origin in `MODEL_ORIGINS` (comma-separated). The MaaS origin is included automatically.

3. Configure the two confidential OIDC clients in the realm.

   | Client | Keycloak settings |
   | --- | --- |
   | `chatbot-app` | Enable client authentication and Standard Flow. Register the exact valid redirect URI `<APP_ORIGIN>/auth/callback` and valid post-logout redirect URI `<APP_ORIGIN>/`. Include `maas` in the access token's audience using an audience mapper on an assigned client scope. |
   | `maas` | Enable client authentication and Standard Token Exchange. Configure its scopes and mappers so the exchanged token has the issuer, audience, username and group claims expected by your MaaS external OIDC configuration. |

   Ensure John belongs to a group entitled to at least one subscription and model. Keycloak collects his username and password on its own login page. The app uses an authorization code with PKCE for browser SSO. The subsequent exchange uses the same requester and form fields as the collection's **1-token exchange**. [Keycloak token exchange](https://www.keycloak.org/securing-apps/token-exchange) · [MaaS external OIDC](https://opendatahub-io.github.io/models-as-a-service/latest/advanced-administration/external-oidc/)

4. Build from the application files and deploy. Create a portable tar archive so that macOS file metadata stays out of the OpenShift build input.

   ```sh
   COPYFILE_DISABLE=1 tar --format=ustar -czf /tmp/maas-playground-linux-src.tgz \
     -C maas-playground-app Dockerfile package.json package-lock.json \
     app.js config.js maas.js quota.js server.js telemetry.js public
   oc start-build maas-playground --from-archive=/tmp/maas-playground-linux-src.tgz --follow --wait
   oc apply -f openshift/app.yaml
   oc rollout status deployment/maas-playground
   ```

   After changing the Secret, restart the deployment with `oc rollout restart deployment/maas-playground` to reload the environment.

## Try the demo

Open the route, choose **Sign in with Keycloak**, and sign in with a realm account entitled to a model. Select a subscription to inspect its description, priority and included models. Choose a ready model and ask “What is the capital of Saudi Arabia?” Follow up in the same chat to demonstrate conversation history. **Log out** ends the local session and takes the browser through Keycloak logout.

| Step | Server request | Credential |
| --- | --- | --- |
| Exchange | POST to the realm token endpoint with the user's access token as `subject_token` | HTTP Basic using the `maas` client |
| List subscriptions | `GET /maas-api/v1/subscriptions` | Exchanged token |
| Prepare or renew access | `POST /maas-api/v1/api-keys` for each owned subscription needing a key with `ephemeral: true`, its identifier and `expiresIn` | Exchanged token |
| List available models | `GET /maas-api/v1/models` on subscription selection | Selected subscription's key |
| Chat | `POST <model URL>/v1/chat/completions` with the served model ID and conversation history | Same subscription's key |

When you select a model, the playground shows the token limits for that subscription and each time window. After a chat request, it displays the gateway's `X-RateLimit-Remaining` value when present. For gateways that omit it, the optional Limitador integration checks how many additional tokens the current key owner could use for the selected subscription and model. With multiple limits, the smallest balance applies. The displayed value is a snapshot at the time of the request.

The [installer configures the lookup](../openshift/maas/README.md#remaining-tokens-in-the-playground) for both chatbots. For manual deployments, add `MAAS_QUOTA_LOOKUP` to each application's configuration Secret and restart the deployments. Set `baseUrl` to the internal Limitador HTTP service, `subscriptionNamespace` to the namespace containing the tenant's MaaS subscriptions, and `routes` to the model references and their corresponding HTTPRoutes. The following value configures Qwen in the default tenant. Use the actual HTTPRoute name from the MaaSModelRef `status.httpRouteName` field.

```dotenv
MAAS_QUOTA_LOOKUP={"baseUrl":"http://limitador-limitador.kuadrant-system.svc:8080","subscriptionNamespace":"models-as-a-service","routes":{"rhoai-deploy/qwen25-05b-maas":"rhoai-deploy/qwen25-05b-maas-kserve-route"}}
```

The backend reads the minted key's owner from MaaS and the rule definitions for the configured route from Limitador. It uses read-only `/check` requests to check the balance for that owner. If the rule cannot be verified or the limiter is unreachable, chat still works and the balance shows **Unavailable**.

The server checks each requested model against that session's subscription-specific discovery result. Model URLs come from MaaS discovery, with the collection's `/llm/<model>` route as a fallback when discovery omits the URL. [MaaS model discovery](https://opendatahub-io.github.io/models-as-a-service/latest/user-guide/model-discovery/) · [MaaS inference](https://opendatahub-io.github.io/models-as-a-service/latest/user-guide/inference/)

The demo runs one replica. Session credentials live in pod memory behind an opaque HTTP-only browser cookie. Chat history lives in page memory. Refreshing clears the conversation, and restarting the pod requires a new login. Logout discards the session's keys locally. MaaS expires them after the configured lifetime (`KEY_TTL_MINUTES`, 1–60 minutes). [MaaS ephemeral keys](https://opendatahub-io.github.io/models-as-a-service/latest/user-guide/api-key-management/#ephemeral-keys)

## Troubleshooting chat timeouts

There are two HTTPS Routes in the chat path. The browser reaches a chatbot Route, then the Node.js backend calls the model through the MaaS Route. A message such as `Chat completion returned HTTP 504` means the upstream endpoint returned an HTTP response. Check the MaaS Route if failures occur consistently around 30 seconds while short prompts succeed.

Both chatbot Routes have a 120-second timeout. The backend waits up to 90 seconds for the model response. The shared MaaS Route has its own timeout. A cluster administrator can check it with the first command below. Only run the second command if the Route serves your MaaS hostname and a 120-second timeout is appropriate for all its clients.

```sh
oc get route openshift-ai-inference -n openshift-ingress \
  -o go-template='{{.spec.host}} {{index .metadata.annotations "haproxy.router.openshift.io/timeout"}}{{"\n"}}'
oc annotate route openshift-ai-inference -n openshift-ingress \
  haproxy.router.openshift.io/timeout=120s --overwrite
```

Verify that the hostname matches the MaaS endpoint before changing the annotation. It affects all clients of that Route. The chatbot Helm release does not manage the shared Route. If generation exceeds the backend's own deadline, request a shorter response or investigate inference throughput. Repeating an inference can consume additional tokens.

## Local verification

Use Node.js 22.13 or later. For the chart and installer tests, also install Python 3.9+, PyYAML and the [installer tools](../openshift/keycloak/README.md#before-installation). These tests simulate cluster operations locally.

```sh
npm --prefix maas-playground-app ci
npm --prefix maas-playground-app test
helm lint --strict ./chart
helm lint --strict ./openshift/ai-apps-realm
python3 -B -m unittest discover -s test -p 'test*.py' -v
```

The integration test starts local OIDC and MaaS simulators and exercises the callback with a signed ID token, the client exchange, two subscription keys, model selection, chat history, and logout. To run the browser app locally against your services, set `APP_ORIGIN=http://localhost:8080` in the repository root’s `.env`, register the corresponding redirect and post-logout URIs in Keycloak, and run `node --env-file=.env maas-playground-app/server.js` from the root.
