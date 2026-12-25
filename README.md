# Delegated User Quota Pattern with Keycloak and OpenShift AI MaaS

*A user-level governance model for AI access that holds across every application and channel*

## Table of Contents

- [Overview](#overview)
- [Detailed description](#detailed-description)
  - [See it in action](#see-it-in-action)
  - [Architecture diagrams](#architecture-diagrams)
    - [Model access through frontend-apps-subscription](#model-access-through-frontend-apps-subscription)
    - [Chat sequence diagram](#chat-sequence-diagram)
- [Requirements](#requirements)
- [Deploy](#deploy)
  - [Prerequisites](#prerequisites)
  - [Installation](#installation)
  - [Validating the deployment](#validating-the-deployment)
  - [User guide for testing quotas](#user-guide-for-testing-quotas)
    - [Find the application URLs](#find-the-application-urls)
    - [Set up the playground](#set-up-the-playground)
    - [Scenario 1. Separate quotas for Alice and Bob](#scenario-1-separate-quotas-for-alice-and-bob)
    - [Scenario 2. One quota for Alice across both apps](#scenario-2-one-quota-for-alice-across-both-apps)
    - [Monitor usage by application](#monitor-usage-by-application)
  - [Delete](#delete)
- [Repository structure](#repository-structure)
- [References](#references)
- [Technical details](#technical-details)
- [Tags](#tags)

## Overview

The **delegated user quota pattern** lets applications call AI models on behalf of the person signed in through Keycloak. OpenShift AI Models-as-a-Service (MaaS) counts that person's token usage across all participating applications for the same subscription and model. Switching channels keeps the same quota and the same time window.

This quickstart demonstrates the pattern with two chatbots, `chatbot-web` and `chatbot-mobile`. Platform teams can enforce a single allowance per user and still compare token consumption by application in the OpenShift AI dashboard.

## Detailed description

Each chatbot signs users in with its own Keycloak client. Its backend then uses the shared `maas` client to exchange the user's access token. The exchanged token preserves the user's identity and group membership, so the backend can request a short-lived API key on the user's behalf. Each app keeps its own key in the server-side session. For the same subscription and model, MaaS charges the tokens used through either key to that user.

In the demo, Alice and Bob belong to `standard-users`, which gives them access to `frontend-apps-subscription`. The default limit is **500 tokens per user per model in a four-minute window**. If Alice uses 350 tokens on the web, she has 150 tokens left to use across web and mobile for that model during the same window. Bob still has all 500 tokens if he has made no requests.

Once Alice exhausts her allowance, her next request from either chatbot returns HTTP 429 until the window resets. Bob can continue chatting with his own allowance. The [quota walkthrough](#user-guide-for-testing-quotas) shows how to verify both outcomes.

### See it in action

Download and open these interactive HTML examples locally. They simulate the quota rules without connecting to a cluster.

- [Compare individual and shared API key ownership](docs/demos/maas-api-key-ownership.html)
- [Explore token quota calculations](docs/demos/maas-quota-explained.html)
- [Follow a rate limit window](docs/demos/maas-rate-limits.html)

### Architecture diagrams

![The ai-apps realm contains the chatbot-web and chatbot-mobile sign-in clients and the shared maas token exchange client. Both backends use the exchanged token to request ephemeral keys from the MaaS API and send chat requests through the gateway.](docs/images/architecture-overview.svg)

In the [`ai-apps` realm](docs/images/ai-apps-realm-clients.svg), each chatbot signs users in with its own client ID. Both backends then authenticate to Keycloak as **`maas`** to exchange the user's access token. The exchanged token still represents the signed-in user. The **MaaS API** accepts that token to list subscriptions and issue ephemeral keys.

#### Model access through frontend-apps-subscription

In the Keycloak `ai-apps` realm, **Alice (`alice`) and Bob (`bob`) are both members of `standard-users`**. When either user signs in to `chatbot-web` or `chatbot-mobile`, Keycloak includes that group in the exchanged token.

<img src="docs/images/quota-users-and-apps.png" width="650" alt="Alice and Bob belong to standard-users. Both chatbots use frontend-apps-subscription to access the same model with a separate 500-token allowance for each user every four minutes.">

The [`MaaSSubscription`](openshift/maas/subscription.yaml) named `frontend-apps-subscription` lists `standard-users` as its owner group and sets the model's token limit. The matching [`MaaSAuthPolicy`](openshift/maas/auth-policy.yaml), named `frontend-apps-<project>` on new installations, authorizes members of that group to use the model. Both resources refer to the group, so adding a user to `standard-users` grants the same access without editing either manifest.

**Group membership determines access. MaaS tracks usage per user.** By default, Alice has 500 tokens per four-minute window for this subscription and model across both chatbots. Bob has a separate 500-token allowance. If Alice exhausts hers on mobile, her web requests also receive HTTP 429 until the window resets. Bob can still use his remaining tokens.

#### Chat sequence diagram

![The chatbot exchanges the signed-in user’s Keycloak token, requests an ephemeral key for each MaaS subscription, then uses the selected key to list models and send a chat request.](docs/images/maas-chat-sequence.png)

[View full size](docs/images/maas-chat-sequence.png) · [Download the editable Excalidraw diagram](docs/images/maas-chat-sequence.excalidraw)

## Requirements

Almost everything in this section is verified automatically. Run the read-only precheck first and work from its PASS/FAIL report instead of auditing the cluster by hand:

```sh
./install.sh demo3 --maas-model rhoai-deploy/qwen25-05b-maas --precheck
```

### Minimum hardware requirements

The following values come from the [application chart](chart/values.yaml) and [PostgreSQL manifest](openshift/keycloak/postgresql.yaml). Keycloak and its Operator use their defaults; allow roughly one additional CPU core and 1 GiB of memory for them beyond the table, plus the existing platform services.

| Component | CPU request / limit | Memory request / limit | Storage |
| --- | --- | --- | --- |
| Each of two chatbot pods | 50m / 500m | 96 MiB / 256 MiB | Ephemeral |
| PostgreSQL | 250m / unset | 256 MiB / 512 MiB | 2 GiB ReadWriteOnce |

The pinned chatbot image targets Linux AMD64. The chatbot project needs no GPU: inference runs on the existing MaaS model listed under software requirements.

### Minimum software requirements

**On the cluster** (each row maps to a named precheck):

| Requirement | Minimum | Notes |
| --- | --- | --- |
| Existing MaaS model | One chat-capable `MaaSModelRef`, Ready (or `RuntimeReady=True`), published through `https://maas.<ingress-domain>` | **This quickstart deploys no model** — it connects to one the platform owner already registered with MaaS, selected with `--maas-model [namespace/]name`. Keep it in its own namespace so cleanup leaves it in place. See [selecting a reference](openshift/maas/README.md#select-a-reference) |
| OpenShift | 4.19.9+ | |
| OpenShift AI | 3.5+ | `DataScienceCluster` Ready, with MaaS managed (`aigateway.modelsAsAService`, or the older `kserve.modelsAsService`) |
| Working MaaS platform | — | Kuadrant, Authorino and Limitador Ready, `maas-api` and payload processors available, tenant Ready, `maas.<ingress-domain>` reachable. See [MaaS prerequisites](openshift/maas/README.md#openshift-ai-35-prerequisites) |
| Connectivity Link | 1.2+ | |
| cert-manager | — | Including its webhook |
| Red Hat build of Keycloak | channel `stable-v26.6` | From the Red Hat Operators catalog; override with `RHBK_CHANNEL` |
| Storage | Default StorageClass | Backs PostgreSQL's 2 GiB claim |
| Ingress | Trusted wildcard TLS and DNS | New Routes for Keycloak and both chatbots |
| Monitoring | User Workload Monitoring enabled | MaaS usage metrics depend on it |
| Dashboard (optional) | OpenShift AI monitoring with Perses, Prometheus and the OTLP HTTP collector | Otherwise pass `--skip-dashboard` to precheck and installation |
| Registry access | `quay.io` and `registry.redhat.io` | Chatbot image and PostgreSQL image pulls |

**On your workstation:** Bash, Git, an authenticated `oc` CLI, Helm 3, jq 1.6+, OpenSSL, curl 7.71+ and `envsubst`. The read-only precheck also uses Python 3.9+.

### Required user permissions

In practice, run the full installer as a cluster administrator on an isolated demo cluster. The precheck's **Installer privileges** step verifies the exact RBAC verbs, which cover: creating a project, installing a namespaced Operator, listing Routes across projects, reading the shared model and gateway, and managing grants in `models-as-a-service`. The installer also configures **the shared MaaS tenant's OIDC issuer** and, by default, a dashboard in `redhat-ods-monitoring`. Review [permissions and tenant impact](openshift/keycloak/README.md#before-installation) with your platform administrator.

## Deploy

### Prerequisites

Use an isolated demo cluster. The installer creates accounts with a public test password. Check the active cluster, confirm access to Quay and the Red Hat registry, and choose an existing chat-capable MaaSModelRef.

```sh
oc whoami --show-server
oc get maasmodelrefs.maas.opendatahub.io -A
```

Choose a new chatbot project or the installer project that already owns `frontend-apps-subscription`. Only one project can own this grant at a time. Keep the model in a separate namespace so that it survives cleanup.

### Installation

1. From the repository root, set your project and model reference. Replace the example values with yours. **`--maas-model` is required** for installation, reruns, precheck and preview. Use `namespace/name` for a scoped lookup. A bare name must be unique across the cluster.

   ```sh
   PROJECT=demo3
   MODEL=rhoai-deploy/qwen25-05b-maas
   ./install.sh "$PROJECT" --maas-model "$MODEL" --precheck
   ```

2. Optionally preview the manifests offline using a scoped reference and the ingress domain. The preview redacts credentials.

   ```sh
   ./install.sh "$PROJECT" --maas-model "$MODEL" --preview apps.cluster.example.com
   ```

3. Run the installer. It creates Keycloak and PostgreSQL, imports the `ai-apps` realm, configures OIDC, grants access to the selected model, deploys both chatbots from one image and installs the dashboard.

   ```sh
   ./install.sh "$PROJECT" --maas-model "$MODEL"
   ```

The installer leaves model workloads and gateway listeners untouched. If the installer stops because the model reference advertises the gateway load-balancer URL instead of a public Route, keep the project and grants; resume the installation after verifying the public MaaS Route with the model owner. Review the [shared endpoint override](openshift/maas/README.md#shared-endpoint-override) before using `--set-model-endpoint` and [tenant ownership](openshift/keycloak/README.md#what-changes-on-the-shared-tenant) before using `--replace-oidc`. To change the token count for the four-minute window, set `MAAS_TOKENS_PER_MINUTE` on each install or rerun. Despite the variable's name, the value applies to the whole four-minute window, not to each minute.

For an existing Keycloak realm and application Secrets, follow the [application-only Helm or YAML deployment](docs/operations.md#deploy-from-quay).

### Validating the deployment

```sh
oc get pods -n "$PROJECT"
oc get route chatbot-web chatbot-mobile -n "$PROJECT"
helm test maas-user-quota-demo -n "$PROJECT"
```

Each enabled chatbot should return HTTP 200 on `/healthz`. The Helm test also checks the MaaS model discovery endpoint without credentials. HTTP 200, 401 or 403 confirms reachability. Use the following walkthrough to verify authenticated chat and quota enforcement.

### User guide for testing quotas

Use the following scenarios to verify the [subscription diagram](#model-access-through-frontend-apps-subscription). Alice and Bob each have their own quota, and Alice's usage counts toward the same limit across both apps.

#### Find the application URLs

Replace `demo3` with your installation project. Run these commands in a terminal logged in to OpenShift to print the HTTPS URL of each Route.

```sh
PROJECT=demo3
oc get route chatbot-mobile -n "$PROJECT" -o jsonpath='chatbot-mobile: https://{.spec.host}{"\n"}'
oc get route chatbot-web -n "$PROJECT" -o jsonpath='chatbot-web: https://{.spec.host}{"\n"}'
```

You can open both URLs on the same computer. Use a regular browser window for Alice and a private window or separate browser profile for Bob so Keycloak keeps their sessions separate.

| Demo username | Password | Where to sign in |
| --- | --- | --- |
| `alice` | `openshift` | Mobile and web in two regular tabs |
| `bob` | `openshift` | Mobile in a private window |

#### Set up the playground

1. Open the **chatbot-mobile** URL in Alice's regular window. Click **Sign in with Keycloak**, enter `alice` and `openshift`, and confirm the page says **Welcome, alice**.

   ![The chatbot-mobile landing page with the Sign in with Keycloak button.](docs/images/chatbot-mobile-sign-in.png)

2. In **Model access → Subscription**, select **`frontend-apps-subscription`**. The display name may include your project name. Under **Model**, choose the model you configured during installation. Check **Token quota** for the limit in your environment.
3. Open **chatbot-web** in a second regular tab. Click **Sign in with Keycloak**. SSO may sign you in automatically. Confirm **Welcome, alice** and select the **same subscription and model**.
4. In Bob's private window, open **chatbot-mobile**. Sign in with `bob` and `openshift`. Confirm **Welcome, bob** and select the same subscription and model. Leave all three pages open.

Run the scenarios back to back. If either account was recently used, wait one full quota window before starting.

#### Scenario 1. Separate quotas for Alice and Bob

1. In Alice's **chatbot-mobile** tab, send `Explain OpenShift in 400 words with examples.` Wait for the reply. The prompt and response both consume tokens.
2. Send another prompt, such as `What is the capital of the UAE?` If it succeeds, ask for more detail and try again within the same window. A reply can use the last available tokens. The next request then displays **Chat completion returned HTTP 429.**
3. While Alice is rate-limited, switch to Bob's **chatbot-mobile** window and send `What is the capital of the UAE?`

**Bob should receive a reply while Alice gets HTTP 429** on the same app, subscription and model. Alice's usage did not consume Bob's allowance.

![Alice's mobile playground shows frontend-apps-subscription, 500 tokens per 4 minutes, 0 tokens remaining and the HTTP 429 error above the message box.](docs/images/chatbot-mobile-quota-429.png)

The screenshot shows an example subscription ID of `sub-test`. In your playground, select **`frontend-apps-subscription`** and keep the same model throughout. If **Remaining after last request** says **Unavailable**, check the [balance lookup](openshift/maas/README.md#remaining-tokens-in-the-playground). If requests keep succeeding after the quota is exhausted, [verify token accounting](openshift/maas/README.md#verify-token-accounting).

#### Scenario 2. One quota for Alice across both apps

1. While Alice is still rate-limited on mobile, switch to her **chatbot-web** tab. If you skipped scenario 1, use its first two steps to exhaust Alice's mobile quota.
2. Confirm **Welcome, alice**, **`frontend-apps-subscription`** and the same model. Send `What is the capital of the UAE?`
3. Wait for the four-minute window to reset, then send the question again.

**Alice should get HTTP 429 on web even though she used her allowance on mobile.** After the reset, she receives a reply. Each app uses its own ephemeral key, but both keys represent Alice. Starting a **New chat** clears the conversation and leaves her quota unchanged.

If web replies immediately, check the username, subscription and model in both tabs. The window may have reset between requests. Repeat the test with both tabs ready. See [MaaS quota and access configuration](https://opendatahub-io.github.io/models-as-a-service/v2.0.1/configuration-and-management/quota-and-access-configuration/) for rate-limit troubleshooting.

#### Monitor usage by application

After running both scenarios, use the OpenShift AI dashboard to see which chatbot consumed tokens and which received HTTP 429. The dashboard aggregates activity across users. It does not show Alice's or Bob's remaining quota.

1. Sign in to OpenShift AI with an account that can view cluster metrics. Open **Observe & monitor → Dashboard** and select **MaaS – Application Usage**.
2. Set **Time period** to **Last 30 minutes** or a range covering your tests. Click the refresh icon next to the time period.
3. Leave **Application** set to **All**. Under **Subscription**, select `frontend-apps-subscription`. Under **Model**, select the model you used in the playground.
4. Compare **Tokens by application and type** and **Requests by application**. For exact counts side by side, scroll to **Usage by subscription and model** and compare the `chatbot-mobile` and `chatbot-web` rows.
5. Set **Application** to `chatbot-mobile`, then to `chatbot-web`. Keep the other filters unchanged. For each app, check **Rate limited** and look for `status="429"` in **Failed requests by application and status**.

![OpenShift AI observability dashboard with the MaaS – Application Usage tab highlighted, all filters selected and the last 30 minutes of token usage, requests, latency and errors.](docs/images/maas-application-usage.png)

[View the dashboard screenshot at full size](docs/images/maas-application-usage.png)

In this example, **All** filters are selected. The dashboard shows **1,753 total tokens** (522 input and 1,231 output) and **3 requests**, including **1 rate-limited request** on `chatbot-mobile`. The 30-minute total can exceed 500 tokens because the quota applies to each user for a single subscription and model over four minutes.

If you reproduced both 429 errors, look for a rate-limited request from **each app**. A rejected request increases **Requests** and **Rate limited** without adding tokens. If recent activity is missing, allow time for metrics collection and refresh. If the tab is missing, check [Perses and telemetry setup](openshift/keycloak/README.md#perses-and-telemetry) and the [application metrics settings](docs/operations.md#application-metrics).

Log out of both accounts after testing. Disable the demo accounts or change their public passwords.

### Delete

**Cleanup deletes the entire installer-created project**, including its database claim, Secrets and any other workloads there. Verify the active cluster and back up anything you need first.

```sh
oc whoami --show-server
./install.sh "$PROJECT" --cleanup
oc get namespace "$PROJECT" --ignore-not-found
```

The final command should return no project. [Cleanup](openshift/keycloak/README.md#cleanup) removes the managed grants and matching OIDC settings. It leaves the shared dashboard, models in other namespaces and any explicit endpoint override in place. If you installed only the application chart in an existing project, use `helm uninstall maas-user-quota-demo -n "$PROJECT"` instead.

## Repository structure

```text
.
├── chart/                     Application Helm chart
│   ├── Chart.yaml
│   ├── values.yaml
│   └── templates/             Deployments, Services, Routes and Helm tests
├── docs/
│   ├── demos/                 Interactive quota examples
│   ├── images/                Architecture diagram
│   └── operations.md          Manual deployment, builds and troubleshooting
├── maas-playground-app/       Node.js application and container build context
│   ├── public/                Browser UI
│   ├── test/                  Node.js tests
│   ├── server.js              Server entry point
│   ├── package.json           Dependencies and npm commands
│   ├── package-lock.json      Locked dependency versions
│   └── Dockerfile             Shared image for both chatbots
├── openshift/
│   ├── ai-apps-realm/         Independent realm import chart
│   ├── keycloak/              Operator, Keycloak and PostgreSQL manifests
│   ├── maas/                  Model lookup, precheck and access grants
│   └── perses-dashboard.yaml   Application usage dashboard
├── test/                      Offline chart, realm and installer tests
├── install.sh                 Full installation, preview, precheck and cleanup
├── LICENSE
└── README.md
```

## References

- [OpenShift AI documentation](https://docs.redhat.com/en/openshift-ai)
- [MaaS external OIDC](https://opendatahub-io.github.io/models-as-a-service/latest/advanced-administration/external-oidc/)
- [Keycloak token exchange](https://www.keycloak.org/securing-apps/token-exchange)
- [Red Hat AI quickstart template](https://github.com/rh-ai-quickstart/ai-quickstart-template)

## Technical details

The [Node.js application](maas-playground-app/) is self-contained. From the repository root, run `npm --prefix maas-playground-app ci` and `npm --prefix maas-playground-app test`. Use `maas-playground-app/` as the container build context. Run `./install.sh` from the repository root.

Both deployments use the same image and separate OpenShift Secrets. The server exchanges the user's token, obtains ephemeral API keys for their subscriptions and renews keys for active sessions. Credentials stay in server memory. Each deployment uses one replica, so a restart ends its sessions.

- [Configure the realm and application Secrets](openshift/ai-apps-realm/README.md)
- [Understand access grants and quota settings](openshift/maas/README.md#access-and-quotas)
- [Build and publish the image](docs/operations.md#publish-a-new-quay-image-with-podman)
- [Configure automatic key renewal](docs/operations.md#automatic-ephemeral-key-renewal)
- [Troubleshoot timeouts](docs/operations.md#troubleshooting-chat-timeouts)
- [Run the local tests](docs/operations.md#local-verification)

Licensed under [Apache 2.0](LICENSE). See [upstream attribution](openshift/keycloak/README.md#upstream-source) for the installer.

## Tags

**Title:** Delegated User Quota Pattern with Keycloak and OpenShift AI MaaS  
**Description:** A user-level governance model for AI access that holds across every application and channel  
**Industry:** Information technology  
**Product:** Red Hat OpenShift AI  
**Use case:** AI access management and usage monitoring
