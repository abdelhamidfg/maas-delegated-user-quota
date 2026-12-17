function requireValue(env, name) {
  const value = env[name]?.trim();
  if (!value || value.startsWith('REPLACE_')) throw new Error(`Set ${name} in the application Secret.`);
  return value;
}

function serviceUrl(value) {
  const url = new URL(value);
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  if ((url.protocol !== 'https:' && !(local && url.protocol === 'http:')) ||
      url.username || url.password || url.search || url.hash) {
    throw new Error('Service URLs require HTTPS (HTTP is supported for loopback development).');
  }
  return url.href.replace(/\/$/, '');
}

function quotaLookupConfig(value) {
  if (!value) return undefined;
  const { baseUrl, subscriptionNamespace, routes } = JSON.parse(value);
  const url = new URL(baseUrl);
  const resourceName = /^[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?$/;
  const resourceRef = value => typeof value === 'string' && value.split('/').length === 2 &&
    value.split('/').every(part => resourceName.test(part));
  const internalHost = url.hostname === 'localhost' || url.hostname === '127.0.0.1' ||
    url.hostname.endsWith('.svc') || url.hostname.endsWith('.svc.cluster.local');
  if (url.href !== url.origin + '/' || !(url.protocol === 'https:' || (url.protocol === 'http:' && internalHost)) ||
      typeof subscriptionNamespace !== 'string' || !resourceName.test(subscriptionNamespace) ||
      !routes || typeof routes !== 'object' || Array.isArray(routes)) {
    throw new Error('Invalid MAAS_QUOTA_LOOKUP configuration.');
  }
  const routeMap = new Map(Object.entries(routes));
  for (const [ref, route] of routeMap) {
    if (!resourceRef(ref) || !resourceRef(route)) throw new Error('Quota routes must use namespace/name references.');
  }
  return { baseUrl: url.origin, subscriptionNamespace, routes: routeMap };
}

export function configFromEnv(env) {
  const get = name => requireValue(env, name);
  const origin = serviceUrl(get('APP_ORIGIN'));
  if (origin !== new URL(origin).origin) throw new Error('APP_ORIGIN must be a bare origin.');
  const metricsEndpoint = env.OTEL_EXPORTER_OTLP_METRICS_ENDPOINT?.trim();
  const appName = metricsEndpoint ? get('APP_NAME') : env.APP_NAME?.trim();
  const exportInterval = Number(env.OTEL_METRIC_EXPORT_INTERVAL || 15000);
  if (metricsEndpoint) {
    const url = new URL(metricsEndpoint);
    const internal = /\.svc(\.cluster\.local)?$/.test(url.hostname) || ['localhost', '127.0.0.1'].includes(url.hostname);
    if ((url.protocol !== 'https:' && !(internal && url.protocol === 'http:')) ||
        url.username || url.password || url.search || url.hash || url.pathname !== '/v1/metrics') {
      throw new Error('Invalid OTEL_EXPORTER_OTLP_METRICS_ENDPOINT.');
    }
    if (!Number.isSafeInteger(exportInterval) || exportInterval < 6000 || exportInterval > 3600000) {
      throw new Error('OTEL_METRIC_EXPORT_INTERVAL must be 6000–3600000 milliseconds.');
    }
  }
  const port = Number(get('PORT'));
  const keyMinutes = Number(get('KEY_TTL_MINUTES'));
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid PORT.');
  if (!Number.isInteger(keyMinutes) || keyMinutes < 1 || keyMinutes > 60) {
    throw new Error('KEY_TTL_MINUTES must be between 1 and 60.');
  }
  // Existing installations without the new Secret fields keep their original session behavior.
  const mode = env.KEY_AUTO_RENEW?.trim() ?? 'false';
  if (!['true', 'false'].includes(mode)) throw new Error('KEY_AUTO_RENEW must be true or false.');
  const autoRenew = mode === 'true';
  const renewBefore = autoRenew ? Number(get('KEY_RENEW_BEFORE_MINUTES')) : 0;
  const sessionMinutes = autoRenew ? Number(get('SESSION_TTL_MINUTES')) : keyMinutes;
  const idleMinutes = autoRenew ? Number(get('SESSION_IDLE_MINUTES')) : keyMinutes;
  if (autoRenew && !(renewBefore > 0 && renewBefore < keyMinutes)) {
    throw new Error('KEY_RENEW_BEFORE_MINUTES must be positive and less than KEY_TTL_MINUTES.');
  }
  if (!Number.isSafeInteger(sessionMinutes) || sessionMinutes < 1 || sessionMinutes > 525600 ||
      !Number.isSafeInteger(idleMinutes) || idleMinutes < 1 || idleMinutes > sessionMinutes) {
    throw new Error('Set SESSION_TTL_MINUTES to 1–525600 and SESSION_IDLE_MINUTES to 1–SESSION_TTL_MINUTES.');
  }
  const maas = serviceUrl(get('MAAS_BASE_URL'));
  const modelOrigins = new Set([new URL(maas).origin]);
  for (const value of (env.MODEL_ORIGINS || '').split(',').map(s => s.trim()).filter(Boolean)) {
    modelOrigins.add(new URL(serviceUrl(value)).origin);
  }
  return {
    appName, metricsEndpoint, exportInterval,
    autoRenew, renewBeforeMs: renewBefore * 60000, sessionMs: sessionMinutes * 60000, idleMs: idleMinutes * 60000,
    origin, port, keyMinutes, maas, modelOrigins, quota: quotaLookupConfig(env.MAAS_QUOTA_LOOKUP),
    issuer: serviceUrl(get('OIDC_ISSUER')),
    clientId: get('CHATBOT_CLIENT_ID'), clientSecret: get('CHATBOT_CLIENT_SECRET'),
    maasClientId: get('MAAS_CLIENT_ID'), maasSecret: get('MAAS_CLIENT_SECRET')
  };
}
