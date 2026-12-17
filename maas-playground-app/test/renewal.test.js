import test from 'node:test';
import assert from 'node:assert/strict';
import { generateKeyPairSync, sign } from 'node:crypto';
import { once } from 'node:events';
import express from 'express';
import { createApp } from '../app.js';
import { configFromEnv } from '../config.js';

const env = {
  APP_ORIGIN: 'http://localhost:8080', PORT: '8080', CHATBOT_CLIENT_ID: 'chatbot-web',
  CHATBOT_CLIENT_SECRET: 'web-secret', MAAS_CLIENT_ID: 'maas', MAAS_CLIENT_SECRET: 'maas-secret',
  OIDC_ISSUER: 'http://localhost', MAAS_BASE_URL: 'http://localhost',
  KEY_AUTO_RENEW: 'true', KEY_TTL_MINUTES: '60', KEY_RENEW_BEFORE_MINUTES: '5',
  SESSION_TTL_MINUTES: '480', SESSION_IDLE_MINUTES: '30'
};

test('renewal settings validate lifetimes and support legacy Secrets', () => {
  for (const bad of [{ KEY_AUTO_RENEW: 'yes' }, { KEY_RENEW_BEFORE_MINUTES: '60' },
    { KEY_RENEW_BEFORE_MINUTES: '0' }, { SESSION_IDLE_MINUTES: '481' }, { SESSION_TTL_MINUTES: '0' }]) {
    assert.throws(() => configFromEnv({ ...env, ...bad }));
  }
  assert.equal(configFromEnv({ ...env, KEY_AUTO_RENEW: undefined }).autoRenew, false);
});

const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const jwk = { ...publicKey.export({ format: 'jwk' }), kid: 'demo', alg: 'RS256' };
const encode = data => Buffer.from(JSON.stringify(data)).toString('base64url');

async function fixture(t, overrides = {}) {
  let clock = Date.now();
  t.mock.method(Date, 'now', () => clock);
  const mock = express();
  mock.use(express.json(), express.urlencoded({ extended: false }));
  const server = mock.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.close(); server.closeAllConnections(); });
  const origin = 'http://127.0.0.1:' + server.address().port;
  const cfg = configFromEnv({ ...env, APP_ORIGIN: origin, OIDC_ISSUER: origin, MAAS_BASE_URL: origin, ...overrides });
  const state = { refreshes: 0, exchanges: 0, mints: 0, plans: ['standard'], chats: [], discoveries: [] };
  let nonce;
  mock.get('/.well-known/openid-configuration', (_, res) => res.json({
    issuer: origin, authorization_endpoint: origin + '/authorize', token_endpoint: origin + '/token',
    end_session_endpoint: origin + '/end', jwks_uri: origin + '/keys', response_types_supported: ['code'],
    subject_types_supported: ['public'], id_token_signing_alg_values_supported: ['RS256']
  }));
  mock.get('/keys', (_, res) => res.json({ keys: [jwk] }));
  mock.post('/token', async (req, res) => {
    const body = req.body;
    if (body.grant_type === 'authorization_code') {
      const now = Math.floor(clock / 1000);
      const claims = { sub: 'user-1', preferred_username: 'alice', iss: origin, aud: 'chatbot-web',
        nonce, iat: now, exp: now + 300 };
      const payload = encode({ alg: 'RS256', kid: 'demo' }) + '.' + encode(claims);
      return res.json({ token_type: 'Bearer', access_token: 'access-0', refresh_token: 'rotate-0', expires_in: 300,
        id_token: payload + '.' + sign('RSA-SHA256', Buffer.from(payload), privateKey).toString('base64url') });
    }
    if (body.grant_type === 'refresh_token') {
      assert.equal(body.client_id, cfg.clientId);
      assert.equal(body.client_secret, cfg.clientSecret);
      assert.equal(body.refresh_token, 'rotate-' + state.refreshes);
      state.refreshes++;
      if (state.revoked) return res.status(400).json({ error: 'invalid_grant' });
      if (state.wait) await state.wait();
      return res.json({ token_type: 'Bearer', access_token: 'access-' + state.refreshes,
        refresh_token: 'rotate-' + state.refreshes, expires_in: 300 });
    }
    assert.equal(body.subject_token, 'access-' + state.refreshes);
    state.exchanges++;
    res.json({ access_token: 'delegated-' + state.exchanges });
  });
  mock.get('/maas-api/v1/subscriptions', (req, res) => {
    assert.equal(req.headers.authorization, 'Bearer delegated-' + state.exchanges);
    res.json(state.plans.map(id => ({ subscription_id_header: id, roles: ['owner'] })));
  });
  mock.post('/maas-api/v1/api-keys', (req, res) => {
    assert.equal(req.headers.authorization, 'Bearer delegated-' + state.exchanges);
    assert.deepEqual(req.body, { ephemeral: true, subscription: 'standard', expiresIn: '60m' });
    if (state.failMint) return res.sendStatus(503);
    res.json({ key: 'private-' + ++state.mints, subscription: 'standard', expiresAt: new Date(clock + 3600000).toISOString() });
  });
  mock.get('/maas-api/v1/models', (req, res) => {
    state.discoveries.push(req.headers.authorization);
    res.json({ data: state.noModel ? [] : [{ id: 'qwen', url: origin + '/qwen', ready: true }] });
  });
  mock.post('/qwen/v1/chat/completions', (req, res) => {
    state.chats.push({ key: req.headers.authorization, messages: req.body.messages });
    res.json({ choices: [{ message: { content: '5' } }] });
  });
  mock.use(createApp(cfg));
  let cookie;
  async function request(path, data) {
    return fetch(origin + path, { redirect: 'manual', headers: { cookie: cookie || '', origin, 'Content-Type': 'application/json' },
      method: data ? 'POST' : 'GET', body: data ? JSON.stringify(data) : undefined });
  }
  const start = await request('/auth/login');
  cookie = start.headers.get('set-cookie').split(';')[0];
  const params = new URL(start.headers.get('location')).searchParams;
  nonce = params.get('nonce');
  const cb = await request('/auth/callback?code=abc&state=' + params.get('state'));
  assert.equal(cb.headers.get('location'), '/');
  cookie = cb.headers.get('set-cookie').split(';')[0];
  const models = () => request('/api/models?subscription=standard');
  assert.equal((await models()).status, 200);
  const history = [{ role: 'user', content: '2+3?' }, { role: 'assistant', content: '5' }, { role: 'user', content: 'Again' }];
  return Object.assign(state, {
    models, history, advance: minutes => clock += minutes * 60000,
    chat: () => request('/api/chat', { subscription: 'standard', model: 'qwen', messages: history }),
    session: async () => (await request('/api/session')).json(), logout: () => request('/auth/logout', {})
  });
}

test('refresh active SSO, coalesce concurrent renewals and continue chat after key expiry', async t => {
  const f = await fixture(t, { SESSION_IDLE_MINUTES: '120' });
  f.advance(10);
  assert.equal((await f.models()).status, 200);
  assert.equal(f.refreshes, 1);
  assert.equal(f.mints, 1);
  f.advance(45);
  assert.deepEqual((await Promise.all([f.chat(), f.models(), f.models()])).map(r => r.status), [200, 200, 200]);
  assert.equal(f.refreshes, 2);
  assert.equal(f.mints, 2);
  assert.deepEqual(f.chats, [{ key: 'Bearer private-2', messages: f.history }]);
  f.advance(61);
  assert.equal((await f.chat()).status, 200);
  assert.equal(f.chats[1].key, 'Bearer private-3');
  assert.equal(f.discoveries.at(-1), 'Bearer private-3');
  const session = await f.session();
  assert.equal(session.subscriptions[0].keyGeneration, 3);
  assert.doesNotMatch(JSON.stringify(session), /private-|rotate-|access-|delegated-/);
});

test('revoked refresh grant ends the session without minting a key', async t => {
  const f = await fixture(t);
  f.advance(6);
  f.revoked = true;
  assert.equal((await f.chat()).status, 401);
  assert.equal((await f.session()).user, null);
  assert.equal(f.mints, 1);
  assert.equal(f.chats.length, 0);
});

test('renewal rechecks subscription and model access before inference', async t => {
  const f = await fixture(t, { SESSION_IDLE_MINUTES: '120' });
  f.advance(56);
  f.noModel = true;
  assert.equal((await f.chat()).status, 400);
  f.advance(56);
  f.plans = [];
  assert.equal((await f.chat()).status, 403);
  assert.deepEqual((await f.session()).subscriptions, []);
  assert.equal(f.mints, 2);
  assert.equal(f.chats.length, 0);
});

test('a failed mint can recover on the next request without replaying inference', async t => {
  const f = await fixture(t, { SESSION_IDLE_MINUTES: '120' });
  f.advance(56);
  f.failMint = true;
  assert.equal((await f.chat()).status, 502);
  f.failMint = false;
  assert.equal((await f.chat()).status, 200);
  assert.equal(f.chats.length, 1);
  assert.equal(f.chats[0].key, 'Bearer private-2');
});

test('idle expiry and absolute session expiry are independent of key rotation', async t => {
  const idle = await fixture(t);
  idle.advance(30);
  assert.equal((await idle.models()).status, 401);
  idle.advance(-30);
  const absolute = await fixture(t, { SESSION_TTL_MINUTES: '40' });
  absolute.advance(25);
  assert.equal((await absolute.models()).status, 200);
  absolute.advance(15);
  assert.equal((await absolute.models()).status, 401);
});

test('logout during refresh prevents a new key or chat being issued', async t => {
  const f = await fixture(t, { SESSION_IDLE_MINUTES: '120' });
  const started = Promise.withResolvers(), pending = Promise.withResolvers();
  f.wait = () => { started.resolve(); return pending.promise; };
  f.advance(56);
  const response = f.chat();
  await started.promise;
  await f.logout();
  pending.resolve();
  assert.equal((await response).status, 401);
  assert.equal(f.mints, 1);
  assert.equal(f.chats.length, 0);
});
