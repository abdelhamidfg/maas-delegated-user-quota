#!/usr/bin/env bash
set -euo pipefail

namespace=${1:-models-as-a-service}
manifest_dir=$(cd "$(dirname "$0")" && pwd)
image=$(oc get istag maas-playground:latest -n "$namespace" -o jsonpath='{.image.dockerImageReference}')
[[ "$image" == *@sha256:* ]] || { echo "Expected a built image digest" >&2; exit 1; }

apps=(chatbot-web chatbot-mobile)
for app in "${apps[@]}"; do
  oc get secret "$app-config" -n "$namespace" -o name
done
for app in "${apps[@]}"; do
  oc process --local -f "$manifest_dir/chatbot.yaml" -p NAME="$app" -p IMAGE="$image" |
    oc apply -n "$namespace" -f -
done
for app in "${apps[@]}"; do
  oc rollout status -n "$namespace" "deployment/$app" --timeout=180s
  oc get route -n "$namespace" "$app" -o jsonpath='https://{.spec.host}{"\n"}'
done
