# Import the ai-apps realm

Use this standalone chart to bootstrap a **new** Keycloak instance for the MaaS demo. The [Keycloak Operator](https://www.keycloak.org/operator/realm-import) creates a realm once. An existing `ai-apps` realm is skipped, so future Helm upgrades cannot change its URLs, credentials, or other settings. Manage subsequent changes through Keycloak.

The chart preserves the exported realm name and IDs, nine clients, four groups, 16 client scopes, roles, flows and mappers from Keycloak 26.6.10.redhat-00001. It includes the `chatbot-web` and `chatbot-mobile` service accounts. The export has no human users or legacy `chatbot-app` client.

![The ai-apps realm has two chatbot sign-in clients, one shared maas token exchange client and six built-in clients. Both chatbots use the maas-audience scope.](../../docs/images/ai-apps-realm-clients.svg)

The standalone chart leaves `demoUserPasswordSecret` empty by default. The [demo installer](../../install.sh) sets it to `ai-apps-test-users` and creates that Secret. When enabled, the realm import adds `alice` and `bob` to `standard-users` using the Secret's `password` key. If enabling this option manually, supply the Secret in the Keycloak namespace before import.

Run commands from the project root. Use a Keycloak Operator with the `k8s.keycloak.org/v2beta1` import CRD and `spec.placeholders` support. The import, its Secret references, and the Keycloak CR must be in the same namespace. Only trusted namespace administrators should manage import resources.

```sh
export KC_PROJECT=keycloak
export KC_NAME=keycloak
export APP_PROJECT=models-as-a-service
oc get keycloak.k8s.keycloak.org "$KC_NAME" -n "$KC_PROJECT"
oc explain keycloakrealmimport.spec.placeholders
```

### Check the database before importing

The Operator runs the import in a separate Job. Both the Job and the running Keycloak server must connect to the **same database**. Follow the [Keycloak database prerequisites](https://www.keycloak.org/operator/basic-deployment) and configure a persistent database such as PostgreSQL before importing. Check the target instance with

```sh
oc get keycloak.k8s.keycloak.org "$KC_NAME" -n "$KC_PROJECT" \
  -o jsonpath='{.spec.db.vendor}{" "}{.spec.db.host}{" "}{.spec.db.database}{"\\n"}'
```

If the fields are empty, verify how the database is configured. With the default pod-local H2 database, the Job can report `Done=True` and log a successful import while the live server still has no `ai-apps` realm. Repeating the Job cannot fix this. A direct Admin API import into that running server is temporary and will be lost on pod replacement. Switching databases requires a plan to preserve any existing data.

## Prepare the client URLs

Both import methods use the same Helm values file. Set the project variables above, replace `apps.example.com` with your ingress domain, and confirm the public Keycloak issuer. If you use custom Routes, change the origins below to match them. Each origin must include `https://` and the host, with no path or trailing slash.

Run this block in the same shell as the import commands. It writes URL settings to a temporary file and keeps credentials out of Helm values.

```sh
CLUSTER_DOMAIN=apps.example.com
WEB_ORIGIN="https://chatbot-web-${APP_PROJECT}.${CLUSTER_DOMAIN}"
MOBILE_ORIGIN="https://chatbot-mobile-${APP_PROJECT}.${CLUSTER_DOMAIN}"
MAAS_ORIGIN="https://maas.${CLUSTER_DOMAIN}"
ISSUER="https://keycloak-${KC_PROJECT}.${CLUSTER_DOMAIN}/realms/ai-apps"
REALM_VALUES=$(mktemp)
cat > "$REALM_VALUES" <<EOF
keycloakCRName: "$KC_NAME"
clients:
  chatbot-web:
    rootUrl: "$WEB_ORIGIN"
    baseUrl: "$WEB_ORIGIN/"
    redirectUris: ["$WEB_ORIGIN/auth/callback"]
    webOrigins: ["$WEB_ORIGIN"]
    attributes:
      post.logout.redirect.uris: "$WEB_ORIGIN/"
  chatbot-mobile:
    rootUrl: "$MOBILE_ORIGIN"
    baseUrl: "$MOBILE_ORIGIN/"
    redirectUris: ["$MOBILE_ORIGIN/auth/callback"]
    webOrigins: ["$MOBILE_ORIGIN"]
    attributes:
      post.logout.redirect.uris: "$MOBILE_ORIGIN/"
  maas:
    rootUrl: "$MAAS_ORIGIN"
    redirectUris: ["$MAAS_ORIGIN/*"]
    webOrigins: ["$MAAS_ORIGIN"]
EOF
helm lint --strict ./openshift/ai-apps-realm -f "$REALM_VALUES"
```

## Generate new client credentials

Use this path once in a new environment with no `ai-apps` realm and no existing chatbot Secrets. For existing credentials, skip to [reuse the existing credentials](#1-reuse-the-existing-credentials). The [offline generator](../../openshift/generate-realm.py) runs `helm template` locally and fills the manifests after rendering. Generated secrets stay out of Helm values and release history.

Use Helm and Python 3 with PyYAML (`python3 -m pip install PyYAML` in a virtual environment if needed). [Prepare the client URLs](#prepare-the-client-urls) first to set `REALM_VALUES` and `ISSUER`.

```sh
export ENV_NAME=demo
python3 openshift/generate-realm.py --environment "$ENV_NAME" \
  --values "$REALM_VALUES" --issuer "$ISSUER" \
  --app-namespace "$APP_PROJECT" --keycloak-namespace "$KC_PROJECT"
```

**For literal client secrets in the import CR**, append `--inline` to that first generation command. Anyone with access to the CR can read all three credentials in this mode. Use it only in an isolated demo. The default keeps [Operator Secret references](https://www.keycloak.org/operator/realm-import) in the CR. Both modes create a private, Git-ignored directory under `.generated/` and refuse to overwrite it. Protect these plaintext files and never commit or share them. Reuse the same files for any retry.

| Generated file | Contents |
| --- | --- |
| `realm-import.yaml` | Import CR with references by default or literal credentials with `--inline` |
| `realm-secrets.yaml` | Keycloak namespace Secrets, omitted with `--inline` |
| `app-secrets.yaml` | Complete `chatbot-web-config` and `chatbot-mobile-config` Secrets with matching values in `stringData` |

The generator derives each `APP_ORIGIN` from the client's single `/auth/callback` URL and `MAAS_BASE_URL` from the one MaaS web origin. Other runtime defaults come from [the example environment](../../openshift/.env.example). Adjust optional telemetry or model settings in the generated application Secrets before creation.

Confirm the target cluster and both projects first. Run the commands below in order and stop on any error. If a resource already exists, check its ownership and credentials before proceeding. The Operator skips any existing realm, which can leave newly generated credentials out of sync.

```sh
DIR=".generated/$ENV_NAME"
oc whoami --show-server
oc create -n "$APP_PROJECT" --dry-run=server -f "$DIR/app-secrets.yaml"
if [ -f "$DIR/realm-secrets.yaml" ]; then
  oc create -n "$KC_PROJECT" -f "$DIR/realm-secrets.yaml"
fi
oc create -n "$KC_PROJECT" -f "$DIR/realm-import.yaml"
oc wait -n "$KC_PROJECT" --for=condition=Done keycloakrealmimport/ai-apps-import --timeout=5m
oc get keycloakrealmimport ai-apps-import -n "$KC_PROJECT" -o jsonpath='{.status.conditions}'
```

Verify `Done=True` and `HasErrors=False` and confirm the new clients in Keycloak. Then create the app Secrets and remove the temporary import CR. This preserves the realm.

```sh
oc create -n "$APP_PROJECT" -f "$DIR/app-secrets.yaml"
oc delete keycloakrealmimport ai-apps-import -n "$KC_PROJECT"
```

[Verify the live issuer](#verify-the-live-issuer), then continue with [application deployment](../../docs/operations.md#deploy-from-quay). Skip the remaining Helm import steps on this page. A new generation creates independent credentials and cannot rotate an existing realm.

## 1. Reuse the existing credentials

The export masks all three secret values. The chart replaces those masks with environment placeholders resolved by the Operator from existing OpenShift Secrets. The defaults use a single Secret named `ai-apps-client-secrets` in the Keycloak project.

| Keycloak client | Import Secret key | Source in the application project |
| --- | --- | --- |
| `chatbot-web` | `CHATBOT_WEB_CLIENT_SECRET` | `chatbot-web-config` → `CHATBOT_CLIENT_SECRET` |
| `chatbot-mobile` | `CHATBOT_MOBILE_CLIENT_SECRET` | `chatbot-mobile-config` → `CHATBOT_CLIENT_SECRET` |
| `maas` | `MAAS_CLIENT_SECRET` | Both application Secrets → `MAAS_CLIENT_SECRET` |

If equivalent Secrets already exist in the Keycloak project, configure their names and keys under `clientSecrets` in [values.yaml](values.yaml) and skip the copy. Otherwise, after [preparing the application Secrets](../../docs/operations.md#prepare-the-application-secrets), use the helper below with the target cluster selected in `oc`. It checks the client IDs and shared MaaS credential. It copies only the three credentials through stdin, leaves the source Secrets unchanged and fails if the destination already exists. The dry run reads the sources only.

```sh
python3 openshift/prepare-realm-secret.py --app-namespace "$APP_PROJECT" --keycloak-namespace "$KC_PROJECT" --dry-run
python3 openshift/prepare-realm-secret.py --app-namespace "$APP_PROJECT" --keycloak-namespace "$KC_PROJECT"
```

The copy is a snapshot. Keep credentials out of Helm values, command-line arguments and source control. A later rotation must be coordinated between Keycloak and the app Secrets.

## 2. Review the client URLs

[Prepare the client URLs](#prepare-the-client-urls) if you have not already done so. Check that the two origins in `$REALM_VALUES` match the application Secrets and that the MaaS origin matches `MAAS_BASE_URL`. The overrides replace the wildcard chatbot web origins in the [exported defaults](values.yaml) with exact origins.

Each chatbot uses its own `<APP_ORIGIN>/auth/callback` for sign-in and `<APP_ORIGIN>/` for logout. The chart leaves `adminUrl` empty by default. If needed, set it on the client and add optional URL attributes such as `backchannel.logout.url` under `attributes`. Leave Keycloak's built-in URL variables literal. Realm-level WebAuthn origins and the short verification URI are under `realmUris`.

## 3. Validate, import and check the result

The server dry run validates the Kubernetes resource. It does not launch a Keycloak job or check the referenced credentials.

```sh
helm template ai-apps-import ./openshift/ai-apps-realm -n "$KC_PROJECT" \
  -f "$REALM_VALUES" |
  oc create -n "$KC_PROJECT" --dry-run=server --validate=strict -f -

helm install ai-apps-import ./openshift/ai-apps-realm -n "$KC_PROJECT" \
  -f "$REALM_VALUES"

oc wait -n "$KC_PROJECT" --for=condition=Done keycloakrealmimport/ai-apps-import --timeout=5m
oc get keycloakrealmimport ai-apps-import -n "$KC_PROJECT" -o jsonpath='{.status.conditions}'
```

Check for `Done=True` and `HasErrors=False`. Verify the clients and groups in Keycloak, then test sign-in and token exchange. The Operator recommends removing the completed import resource to clean up the associated job and pod. Removing this standalone Helm release preserves the created realm and external Secrets.

```sh
helm uninstall ai-apps-import -n "$KC_PROJECT"
```

## Verify the live issuer

After either import method, confirm that the public Keycloak endpoint returns HTTP 200 and the issuer matches `$ISSUER` before deploying the chatbots.

```sh
curl --fail --silent --show-error "$ISSUER/.well-known/openid-configuration" |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["issuer"])'
```
