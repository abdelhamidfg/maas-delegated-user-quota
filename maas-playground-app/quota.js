const subscriptionDimension = 'auth.identity.selected_subscription_key';
const userDimension = 'auth.identity.userid';
const counterExpression = /^descriptors\[0\]\[(["'])(auth\.identity\.(?:userid|selected_subscription_key))\1\]$/;
const markerExpression = /^descriptors\[0\]\[(["'])(tokenlimit\.[a-z0-9_]+__[0-9a-f]{8})\1\]\s*==\s*(["'])1\3$/;
const secondsPerUnit = { s: 1, m: 60, h: 3600 };

function ruleMarker(rules, route, { limit, window }) {
  const duration = typeof window === 'string' && /^([1-9]\d{0,3})([smh])$/.exec(window);
  if (!duration || !Number.isSafeInteger(limit) || limit < 0 || limit >= Number.MAX_SAFE_INTEGER) return;
  const seconds = Number(duration[1]) * secondsPerUnit[duration[2]];
  const name = `tokens-${limit}-per-${window}`;
  const matches = rules.filter(rule => rule?.namespace === route && rule.name === name &&
    rule.seconds === seconds && rule.max_value === limit);
  if (matches.length !== 1) return;
  const [{ variables, conditions }] = matches;
  if (!Array.isArray(variables) || variables.length !== 2 || !Array.isArray(conditions) || conditions.length !== 1) return;
  const dimensions = variables.map(expression => counterExpression.exec(expression)?.[2]);
  if (!dimensions.includes(subscriptionDimension) || !dimensions.includes(userDimension)) return;
  const marker = markerExpression.exec(conditions[0])?.[2];
  if (marker?.slice(0, marker.lastIndexOf('__')) === `tokenlimit.${name.replaceAll('-', '_')}`) return marker;
}

// All identifiers come from trusted configuration or the server-validated MaaS
// subscription, model and key owner. /check evaluates a proposed token count
// without recording usage. It returns 200 or 429, with no balance in its body.
export async function lookupRemainingTokens({ baseUrl, route, subscriptionKey, username, tokenRateLimits }) {
  if (!baseUrl || !route || !subscriptionKey || !username || !Array.isArray(tokenRateLimits) || !tokenRateLimits.length) return;
  const signal = AbortSignal.timeout(2000);
  const options = { signal, redirect: 'error' };
  try {
    const base = baseUrl.replace(/\/$/, '');
    const response = await fetch(`${base}/limits/${encodeURIComponent(route)}`, options);
    if (!response.ok) {
      await response.body?.cancel();
      return;
    }
    const rules = await response.json();
    if (!Array.isArray(rules)) return;
    const values = { [subscriptionDimension]: subscriptionKey, [userDimension]: username };
    let upper = Number.MAX_SAFE_INTEGER;
    for (const rate of tokenRateLimits) {
      const marker = ruleMarker(rules, route, rate);
      if (!marker) return;
      values[marker] = '1';
      upper = Math.min(upper, rate.limit + 1);
    }

    async function allows(delta) {
      const check = await fetch(`${base}/check`, {
        ...options, method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ namespace: route, values, delta })
      });
      await check.arrayBuffer();
      if (check.status === 200) return true;
      if (check.status === 429) return false;
      throw new Error('Limitador check unavailable.');
    }

    // A descriptor with no applicable rule is allowed regardless of delta.
    if (await allows(upper)) return;
    let lower = 0;
    while (upper - lower > 1) {
      const middle = lower + Math.floor((upper - lower) / 2);
      if (await allows(middle)) lower = middle;
      else upper = middle;
    }
    // Concurrent consumption or a window reset can move the boundary while
    // searching. Report a value only when the adjacent checks still agree.
    const [lowerFits, upperFits] = await Promise.all([lower === 0 || allows(lower), allows(upper)]);
    if (lowerFits && !upperFits) return lower;
  } catch {
    // A quota lookup is optional and never affects the inference result.
  }
}
