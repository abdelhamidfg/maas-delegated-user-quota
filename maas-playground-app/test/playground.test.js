import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { generateKeyPairSync, sign, createHash } from 'node:crypto';
import { once } from 'node:events';
import express from 'express';
import { createApp } from '../app.js';
import { configFromEnv } from '../config.js';

async function listen(t, app) {
  const server = http.createServer(app);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => new Promise(resolve => {
    server.close(resolve);
    server.closeAllConnections();
  }));
  return { server, origin: `http://127.0.0.1:${server.address().port}` };
}

test('browser SSO, maas-client exchange, scoped keys, model quotas, chat history and logout', async t => {
  const mock = express();
  mock.use(express.urlencoded({ extended: false }), express.json());
  const { origin: upstream } = await listen(t, mock);
  const { server, origin } = await listen(t);
  const quotaRoute = 'model-routing/limitador-route';
  const cfg = configFromEnv({
    PORT: '8080', KEY_TTL_MINUTES: '60', OIDC_ISSUER: upstream, MAAS_BASE_URL: upstream,
    APP_NAME: 'chatbot-web', APP_ORIGIN: origin, CHATBOT_CLIENT_ID: 'chatbot-app', MAAS_CLIENT_ID: 'maas',
    CHATBOT_CLIENT_SECRET: 'test-chat', MAAS_CLIENT_SECRET: 'test-maas',
    MAAS_QUOTA_LOOKUP: JSON.stringify({
      baseUrl: upstream, subscriptionNamespace: 'tenant-subscriptions', routes: { 'dedicated/model-ref': quotaRoute }
    })
  });
  const observations = [];
  server.on('request', createApp(cfg, { record: (...args) => observations.push(args) }));
  const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const json64 = value => Buffer.from(JSON.stringify(value)).toString('base64url');
  const jwk = { ...publicKey.export({ format: 'jwk' }), kid: 'test-key', alg: 'RS256' };
  let authRequest;
  const minted = [];
  const requests = [];
  const plans = ['basic', 'premium'];
  const sharedLimits = {
    basic: [{ limit: 100, window: '1m' }],
    premium: [{ limit: 500, window: '1m' }, { limit: 20000, window: '24h' }]
  };
  let remainingHeader;
  let chatStatus = 200;
  const quotaOwner = 'maas-key-owner';
  const marker = 'tokenlimit.tokens_30_per_1h__0123abcd';
  let availableTokens = 19;
  let ruleInstalled = true;
  let ruleReads = 0;
  let quotaChecks = 0;

  mock.get('/.well-known/openid-configuration', (_req, res) => res.json({
    issuer: upstream, authorization_endpoint: upstream + '/authorize', token_endpoint: upstream + '/token',
    end_session_endpoint: upstream + '/end', jwks_uri: upstream + '/keys', response_types_supported: ['code'],
    subject_types_supported: ['public'], id_token_signing_alg_values_supported: ['RS256']
  }));
  mock.get('/keys', (_req, res) => res.json({ keys: [jwk] }));
  mock.post('/token', (req, res) => {
    if (req.body.grant_type === 'authorization_code') {
      assert.equal(req.body.client_id, 'chatbot-app');
      assert.equal(req.body.client_secret, 'test-chat');
      assert.equal(req.body.redirect_uri, origin + '/auth/callback');
      assert.equal(req.body.code, 'login-code');
      assert.equal(createHash('sha256').update(req.body.code_verifier).digest('base64url'), authRequest.get('code_challenge'));
      const now = Math.floor(Date.now() / 1000);
      const claims = { sub: 'john-id', preferred_username: 'john', iss: upstream, aud: 'chatbot-app',
        nonce: authRequest.get('nonce'), iat: now, exp: now + 300 };
      const payload = json64({ alg: 'RS256', kid: jwk.kid }) + '.' + json64(claims);
      return res.json({ token_type: 'Bearer', access_token: 'user-token',
        id_token: payload + '.' + sign('RSA-SHA256', Buffer.from(payload), privateKey).toString('base64url') });
    }
    assert.equal(req.headers.authorization, 'Basic ' + Buffer.from('maas:test-maas').toString('base64'));
    assert.deepEqual(req.body, {
      grant_type: 'urn:ietf:params:oauth:grant-type:token-exchange', subject_token: 'user-token',
      subject_token_type: 'urn:ietf:params:oauth:token-type:access_token'
    });
    res.json({ access_token: 'exchanged-token' });
  });
  mock.get('/maas-api/v1/subscriptions', (req, res) => {
    assert.equal(req.headers.authorization, 'Bearer exchanged-token');
    res.json(plans.map((id, i) => ({ subscription_id_header: id, priority: i,
      subscription_description: id + ' plan', model_refs: [
        { name: 'model-ref', namespace: 'shared', token_rate_limits: sharedLimits[id] },
        { name: 'model-ref', namespace: 'dedicated', token_rate_limits: [{ limit: 30, window: '1h' }] },
        { name: 'unlimited-ref', unlimited: true }
      ] })));
  });
  mock.post('/maas-api/v1/api-keys', (req, res) => {
    assert.equal(req.headers.authorization, 'Bearer exchanged-token');
    const { subscription } = req.body;
    assert.deepEqual(req.body, { ephemeral: true, subscription, expiresIn: '60m' });
    minted.push(subscription);
    res.json({ key: 'secret-' + subscription, subscription, id: 'key-' + subscription });
  });
  mock.get('/maas-api/v1/api-keys/:id', (req, res) => {
    assert.equal(req.headers.authorization, 'Bearer exchanged-token');
    // The basic key has inconsistent metadata. It must still work for inference.
    res.json({ id: req.params.id, subscription: 'premium', username: quotaOwner });
  });
  mock.get('/maas-api/v1/models', (req, res) => {
    const plan = plans.find(id => req.headers.authorization === 'Bearer secret-' + id);
    assert.ok(plan);
    res.json({ data: [
      { id: plan + '/served', owned_by: 'dedicated/model-ref', url: upstream + '/llm/' + plan, ready: true },
      { id: 'shared/served', owned_by: 'shared/model-ref', ready: true },
      { id: 'unlimited', owned_by: 'shared/unlimited-ref', ready: true },
      { id: 'model-ref', ready: true },
      { id: 'offline', url: upstream + '/offline', ready: false }] });
  });
  mock.post('/llm/:id/v1/chat/completions', (req, res) => {
    assert.equal(req.headers.authorization, 'Bearer secret-' + req.params.id);
    assert.equal(req.body.model, req.params.id + '/served');
    requests.push(req.body.messages);
    if (remainingHeader !== undefined) res.set('X-RateLimit-Remaining', remainingHeader);
    if (chatStatus === 429) return res.sendStatus(429);
    res.json({ usage: { prompt_tokens: 12, completion_tokens: 4 }, choices: [{ message: { role: 'assistant', content: 'Reply from ' + req.params.id } }] });
  });
  mock.get('/limits/:namespace', (req, res) => {
    ruleReads++;
    assert.equal(req.params.namespace, quotaRoute);
    assert.equal(req.headers.authorization, undefined);
    res.json(ruleInstalled ? [{
      namespace: quotaRoute, name: 'tokens-30-per-1h', seconds: 3600, max_value: 30,
      variables: ['descriptors[0]["auth.identity.userid"]', 'descriptors[0]["auth.identity.selected_subscription_key"]'],
      conditions: ['descriptors[0]["' + marker + '"] == "1"']
    }] : []);
  });
  mock.post('/check', (req, res) => {
    quotaChecks++;
    assert.equal(req.headers.authorization, undefined);
    const { namespace, values, delta } = req.body;
    assert.equal(namespace, quotaRoute);
    assert.deepEqual(values, {
      'auth.identity.userid': quotaOwner,
      'auth.identity.selected_subscription_key': 'tenant-subscriptions/premium@dedicated/model-ref',
      [marker]: '1'
    });
    assert.ok(Number.isSafeInteger(delta) && delta >= 0);
    res.sendStatus(delta <= availableTokens ? 200 : 429);
  });

  const get = (path, cookie) => fetch(origin + path, { headers: cookie ? { cookie } : {}, redirect: 'manual' });
  for (const [path, type] of [['/', 'text/html'], ['/style.css', 'text/css'], ['/ui.js', 'javascript']]) {
    const asset = await get(path);
    assert.equal(asset.status, 200, path);
    assert.ok(asset.headers.get('content-type').includes(type), path);
    assert.ok((await asset.text()).length > 0, path);
  }
  const cookieOf = res => res.headers.get('set-cookie').split(';')[0];
  const start = await get('/auth/login');
  assert.equal(start.status, 302);
  authRequest = new URL(start.headers.get('location')).searchParams;
  assert.equal(authRequest.get('client_id'), 'chatbot-app');
  assert.equal(authRequest.get('code_challenge_method'), 'S256');
  const callback = await get('/auth/callback?code=login-code&state=' + authRequest.get('state'), cookieOf(start));
  assert.equal(callback.headers.get('location'), '/');
  const cookie = cookieOf(callback);
  assert.notEqual(cookie, cookieOf(start));
  assert.deepEqual(minted.sort(), plans);
  const session = await (await get('/api/session', cookie)).json();
  assert.equal(session.user, 'john');
  assert.equal(session.appName, 'chatbot-web');
  assert.equal(session.subscriptions[1].description, 'premium plan');
  assert.doesNotMatch(JSON.stringify(session), /secret-|exchanged-token|user-token|maas-key-owner|limitador-route/);
  const chat = (plan, model, messages) => fetch(origin + '/api/chat', { method: 'POST',
    headers: { origin, cookie, 'Content-Type': 'application/json' },
    body: JSON.stringify({ subscription: plan, model, messages }) });
  const prompt = [{ role: 'user', content: 'Hello' }];
  for (const plan of plans) {
    const { models } = await (await get('/api/models?subscription=' + plan, cookie)).json();
    assert.doesNotMatch(JSON.stringify(models), /quotaLookup|maas-key-owner|limitador-route/);
    const byId = new Map(models.map(model => [model.id, model]));
    assert.deepEqual([...byId.keys()], [plan + '/served', 'shared/served', 'unlimited', 'model-ref']);
    assert.deepEqual(byId.get(plan + '/served').tokenRateLimits, [{ limit: 30, window: '1h' }]);
    assert.deepEqual(byId.get('shared/served').tokenRateLimits, sharedLimits[plan]);
    assert.equal(byId.get('unlimited').unlimited, true);
    assert.equal(byId.get('model-ref').tokenRateLimits, null, 'ambiguous unqualified reference');
    assert.notEqual(byId.get('model-ref').unlimited, true);
  }
  assert.equal((await chat('basic', 'premium/served', prompt)).status, 400);
  const history = [...prompt, { role: 'assistant', content: 'Hello John' }, { role: 'user', content: 'Continue' }];
  remainingHeader = '24';
  assert.deepEqual(await (await chat('premium', 'premium/served', history)).json(),
    { reply: 'Reply from premium', remainingTokens: 24 });
  assert.deepEqual(requests, [history]);
  assert.equal(observations.length, 1);
  assert.deepEqual(observations[0].slice(0, 3), ['premium', 'premium/served', 200]);
  assert.deepEqual(observations[0][4], { prompt_tokens: 12, completion_tokens: 4 });
  for (const value of [undefined, 'invalid', '-1', '1.5']) {
    remainingHeader = value;
    const response = await chat('basic', 'basic/served', prompt);
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { reply: 'Reply from basic' });
  }
  chatStatus = 429;
  remainingHeader = '0';
  const limited = await chat('premium', 'premium/served', prompt);
  assert.equal(limited.status, 429);
  assert.equal(observations.at(-1)[2], 429);
  const error = await limited.json();
  assert.match(error.error, /429/);
  assert.equal(error.remainingTokens, 0);
  assert.equal(ruleReads, 0, 'valid headers and unverified key owners skip the lookup');
  assert.equal(quotaChecks, 0);

  remainingHeader = undefined;
  chatStatus = 200;
  const headerless = await chat('premium', 'premium/served', prompt);
  assert.equal(headerless.status, 200);
  assert.deepEqual(await headerless.json(), { reply: 'Reply from premium', remainingTokens: 19 });
  assert.ok(quotaChecks > 0);

  availableTokens = 0;
  chatStatus = 429;
  const exhausted = await chat('premium', 'premium/served', prompt);
  assert.equal(exhausted.status, 429);
  assert.deepEqual(await exhausted.json(), { error: error.error, remainingTokens: 0 });

  ruleInstalled = false;
  chatStatus = 200;
  const earlierChecks = quotaChecks;
  const unconfigured = await chat('premium', 'premium/served', prompt);
  assert.equal(unconfigured.status, 200);
  assert.deepEqual(await unconfigured.json(), { reply: 'Reply from premium' });
  assert.equal(quotaChecks, earlierChecks, 'a missing rule must not be queried');
  const logout = await fetch(origin + '/auth/logout', { method: 'POST', headers: { origin, cookie }, redirect: 'manual' });
  assert.equal(new URL(logout.headers.get('location')).pathname, '/end');
  assert.equal((await get('/api/models?subscription=basic', cookie)).status, 401);
  assert.equal((await (await get('/api/session', cookie)).json()).user, null);
});
