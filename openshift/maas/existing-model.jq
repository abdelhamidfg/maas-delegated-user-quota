# Accept a scoped GET or a cluster-wide list. Only publish through the trusted MaaS origin.
(if has("items") then .items else [.] end)
| map(select(.metadata.name == $name and ($ns == "" or .metadata.namespace == $ns)))
| if length == 0 then error("MaaSModelRef not found: " + $name)
  elif length > 1 then error("Ambiguous MaaSModelRef. Use --maas-model namespace/name: " +
      (map(.metadata.namespace + "/" + .metadata.name) | join(", ")))
  else .[0] end
| .metadata.namespace as $namespace
| .spec.endpointOverride as $specOverride
| .status.endpoint as $endpoint
| {namespace: $namespace, uid: .metadata.uid, ready: (.status.phase == "Ready"), patch: [],
   route: (.status.httpRouteNamespace + "/" + .status.httpRouteName)} as $plan
| if .metadata.deletionTimestamp or ($namespace // "") == "" then error("MaaSModelRef is unavailable")
  elif .status.phase != "Ready" and
    (any(.status.conditions[]?; .type == "RuntimeReady" and .status == "True") | not)
    then error("MaaSModelRef runtime is not ready")
  elif .status.httpRouteGatewayName != "maas-default-gateway" or
       .status.httpRouteGatewayNamespace != "openshift-ingress" or
       .status.httpRouteNamespace != $namespace or (.status.httpRouteName // "") == ""
    then error("MaaSModelRef must use openshift-ingress/maas-default-gateway")
  elif ($endpoint // "") == "" then
    if $plan.ready then error("Ready MaaSModelRef has no endpoint") else $plan + {pending: true} end
  elif $endpoint == $origin or ($endpoint | startswith($origin + "/")) then $plan
  elif ($specOverride // "") != "" and $specOverride != $origin then
    error("MaaSModelRef has a different explicit endpointOverride. Review it with the model owner.")
  elif any($addresses[]?; .type == "Hostname" and
      ($endpoint == ("https://" + .value) or $endpoint == ("https://" + .value + "/"))) then
    if $allow != true then
      error("MaaSModelRef " + $namespace + "/" + $name + " advertises the gateway load balancer " + $endpoint +
            ". With model owner approval, rerun with --set-model-endpoint to publish " + $origin + " for all clients.")
    elif $specOverride == $origin then $plan + {wait: true}
    elif (.metadata.uid // "") == "" or (.metadata.resourceVersion // "") == "" then
      error("Missing model identity or resource version")
    else $plan + {wait: true, patch: [
      {op:"test",path:"/metadata/uid",value:.metadata.uid},
      {op:"test",path:"/metadata/resourceVersion",value:.metadata.resourceVersion},
      {op:"add",path:"/spec/endpointOverride",value:$origin}
    ]} end
  else error("MaaSModelRef endpoint must use " + $origin + ". Refusing an unknown host or non-root load balancer URL.") end
