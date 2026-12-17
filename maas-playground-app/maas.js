import { lookupRemainingTokens } from './quota.js';

export class RequestError extends Error {
  constructor(status, message, headers, upstreamStatus) {
    super(message);
    this.status = status;
    this.upstreamStatus = upstreamStatus;
    this.remainingTokens = remainingTokens(headers);
  }
}

function remainingTokens(headers) {
  const value = headers?.get('x-ratelimit-remaining');
  if (!value || !/^\d+$/.test(value)) return undefined;
  const count = Number(value);
  return Number.isSafeInteger(count) ? count : undefined;
}

async function requestJson(label, url, options, timeout = 15000) {
  let response;
  try {
    response = await fetch(url, { ...options, redirect: 'error', signal: AbortSignal.timeout(timeout) });
    if (response.ok) return { data: await response.json(), headers: response.headers, status: response.status };
  } catch (error) {
    const status = error.name === 'TimeoutError' ? 504 : 502;
    throw new RequestError(502, `${label} did not return a response. Check the service connection.`, response?.headers, status);
  }
  throw new RequestError(response.status === 429 ? 429 : 502, `${label} returned HTTP ${response.status}.`, response.headers, response.status);
}

const bearer = token => ({ Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' });

export async function exchange(config, tokenEndpoint, subjectToken) {
  const encode = value => new URLSearchParams({ v: value }).toString().slice(2);
  const credentials = Buffer.from(`${encode(config.maasClientId)}:${encode(config.maasSecret)}`).toString('base64');
  const { data } = await requestJson('Keycloak token exchange', tokenEndpoint, {
    method: 'POST',
    headers: { Authorization: `Basic ${credentials}` },
    body: new URLSearchParams({
      grant_type: 'urn:ietf:params:oauth:grant-type:token-exchange',
      subject_token: subjectToken,
      subject_token_type: 'urn:ietf:params:oauth:token-type:access_token'
    })
  });
  if (!data.access_token) throw new RequestError(502, 'Keycloak returned an empty exchange token.');
  return data.access_token;
}

function subscriptionModelRef(ref) {
  const limits = Array.isArray(ref.token_rate_limits) ? ref.token_rate_limits : [];
  const tokenRateLimits = limits
    .filter(rate => Number.isSafeInteger(rate?.limit) && rate.limit >= 0 &&
      typeof rate.window === 'string' && /^[1-9]\d{0,3}[smh]$/.test(rate.window))
    .map(({ limit, window }) => ({ limit, window }));
  return {
    name: ref.name, namespace: ref.namespace, displayName: ref.display_name || ref.name,
    tokenRateLimits: tokenRateLimits.length ? tokenRateLimits : null,
    unlimited: ref.unlimited === true && !limits.length ? true : undefined
  };
}

export async function loadSubscriptions(config, token, previous = new Map(), stillActive = () => true) {
  const base = `${config.maas}/maas-api/v1`;
  const headers = bearer(token);
  const { data: rows } = await requestJson('MaaS subscription discovery', `${base}/subscriptions`, { headers });
  if (!Array.isArray(rows)) throw new RequestError(502, 'MaaS returned an invalid subscription list.');
  const subscriptions = new Map();
  for (const row of rows) {
    const id = row.subscription_id_header;
    if (!id) throw new RequestError(502, 'MaaS returned a subscription without an identifier.');
    if (row.roles && !row.roles.includes('owner')) continue;
    subscriptions.set(id, {
      id, name: row.display_name || id, description: row.subscription_description || '',
      priority: row.priority, refs: (row.model_refs || []).filter(ref => ref?.name || ref?.display_name).map(subscriptionModelRef)
    });
  }
  // Build a fresh entitlement map before publishing any replacements. A removed
  // subscription never carries over, even when its previous key is still valid.
  const renewBy = Date.now() + config.renewBeforeMs;
  const queue = subscriptions.values();
  async function mintKeys() {
    for (const sub of queue) {
      const old = previous.get(sub.id);
      if (old?.key && !old.error && old.expires > renewBy) {
        Object.assign(sub, { key: old.key, keyOwner: old.keyOwner, expires: old.expires,
          models: old.models, generation: old.generation });
        continue;
      }
      if (!stillActive()) return;
      sub.generation = old?.generation ?? 0;
      try {
        const issued = Date.now();
        const { data: result } = await requestJson('Ephemeral key creation', `${base}/api-keys`, {
          headers, method: 'POST',
          body: JSON.stringify({ ephemeral: true, subscription: sub.id, expiresIn: `${config.keyMinutes}m` })
        });
        if (!result.key || (result.subscription && result.subscription !== sub.id)) {
          throw new RequestError(502, 'MaaS returned an invalid subscription key.');
        }
        sub.expires = result.expiresAt == null ? issued + config.keyMinutes * 60000 : Date.parse(result.expiresAt);
        if (!Number.isFinite(sub.expires) || sub.expires <= Date.now()) {
          throw new RequestError(502, 'MaaS returned an invalid key expiration.');
        }
        sub.key = result.key;
        sub.generation++;
        // The gateway charges the key's MaaS owner, which can differ from the OIDC display name.
        if (config.quota && result.id) {
          try {
            const { data: key } = await requestJson('MaaS key metadata',
              `${base}/api-keys/${encodeURIComponent(result.id)}`, { headers }, 3000);
            if (key.id === result.id && key.subscription === sub.id && typeof key.username === 'string') {
              sub.keyOwner = key.username;
            }
          } catch {
            // Failure to read quota metadata must not disable a usable inference key.
          }
        }
      } catch (error) {
        sub.error = error instanceof RequestError ? error.message : 'Could not prepare this subscription.';
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(4, subscriptions.size) }, mintKeys));
  return subscriptions;
}

function findModelRef(refs, model) {
  // MaaS identifies the reference as namespace/name in owned_by. Older discovery
  // responses can supply just the namespace and use the reference name as id.
  if (model.owned_by != null && typeof model.owned_by !== 'string') return undefined;
  const owner = model.owned_by?.split('/') || [];
  if (owner.length > 2) return undefined;
  const [namespace, name = model.id] = owner;
  const matches = refs.filter(ref => ref.name === name &&
    (!namespace || !ref.namespace || ref.namespace === namespace));
  return matches.length === 1 ? matches[0] : undefined;
}

export async function discoverModels(config, sub) {
  const { data: result } = await requestJson('MaaS model discovery', `${config.maas}/maas-api/v1/models`, {
    headers: bearer(sub.key)
  });
  if (!Array.isArray(result.data)) throw new RequestError(502, 'MaaS returned an invalid model list.');
  const models = new Map();
  for (const item of result.data) {
    if (!item.id || item.ready === false) continue;
    if (item.subscriptions?.length && !item.subscriptions.some(s => s.name === sub.id)) continue;
    const url = new URL(item.url || `/llm/${encodeURIComponent(item.id)}`, config.maas);
    if (!config.modelOrigins.has(url.origin) || url.username || url.password || url.search || url.hash) continue;
    const base = url.pathname.replace(/\/$/, '');
    url.pathname = base.endsWith('/v1') ? base + '/chat/completions' : base + '/v1/chat/completions';
    const ref = findModelRef(sub.refs, item);
    const route = config.quota?.routes.get(item.owned_by);
    const quotaLookup = route && ref?.tokenRateLimits && sub.keyOwner ? {
      baseUrl: config.quota.baseUrl, route, username: sub.keyOwner,
      subscriptionKey: `${config.quota.subscriptionNamespace}/${sub.id}@${item.owned_by}`,
      tokenRateLimits: ref.tokenRateLimits
    } : undefined;
    models.set(item.id, {
      id: item.id, name: item.modelDetails?.displayName || item.id, url: url.href,
      tokenRateLimits: ref?.tokenRateLimits ?? null, unlimited: ref?.unlimited, quotaLookup
    });
  }
  sub.models = models;
  return Array.from(models.values(), ({ id, name, tokenRateLimits, unlimited }) => ({ id, name, tokenRateLimits, unlimited }));
}

export async function complete(sub, model, messages, telemetry) {
  const started = performance.now();
  let response;
  try {
    response = await requestJson('Chat completion', model.url, {
      method: 'POST', headers: bearer(sub.key), body: JSON.stringify({ model: model.id, messages })
    }, 90000);
  } catch (error) {
    telemetry?.record(sub.id, model.id, error.upstreamStatus || error.status || 502, (performance.now() - started) / 1000);
    if (error.status === 429 && error.remainingTokens === undefined && model.quotaLookup) {
      error.remainingTokens = await lookupRemainingTokens(model.quotaLookup);
    }
    throw error;
  }
  const { data: result, headers } = response;
  telemetry?.record(sub.id, model.id, response.status, (performance.now() - started) / 1000, result?.usage);
  const content = result?.choices?.[0]?.message?.content;
  if (typeof content !== 'string' || !content.trim()) throw new RequestError(502, 'The model returned an empty reply.', headers);
  const remaining = remainingTokens(headers) ?? (model.quotaLookup && await lookupRemainingTokens(model.quotaLookup));
  return { reply: content, remainingTokens: remaining };
}
