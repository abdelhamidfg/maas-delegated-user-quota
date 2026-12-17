import express from 'express';
import * as oidc from 'openid-client';
import { randomBytes } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { complete, discoverModels, exchange, loadSubscriptions, RequestError } from './maas.js';

export function createApp(config, telemetry) {
  const app = express();
  app.disable('x-powered-by');
  const sessions = new Map();
  const cookie = {
    httpOnly: true, sameSite: 'lax', secure: config.origin.startsWith('https:'), path: '/'
  };
  const cookieName = cookie.secure ? '__Host-playground' : 'playground';
  const callback = config.origin + '/auth/callback';
  let providerPromise;

  function provider() {
    if (!providerPromise) {
      const execute = [oidc.enableNonRepudiationChecks];
      if (config.issuer.startsWith('http:')) execute.push(oidc.allowInsecureRequests);
      providerPromise = oidc.discovery(new URL(config.issuer), config.clientId, config.clientSecret,
        oidc.ClientSecretPost(config.clientSecret), { execute, timeout: 10 }).catch(error => {
        providerPromise = undefined;
        throw error;
      });
    }
    return providerPromise;
  }

  function saveSession(req, res, value, ttl) {
    sessions.delete(req.sessionId);
    if (sessions.size >= 10000) throw new RequestError(503, 'The playground is busy. Try again shortly.');
    const id = randomBytes(32).toString('base64url');
    sessions.set(id, { ...value, expires: Date.now() + ttl });
    res.cookie(cookieName, id, { ...cookie, maxAge: ttl });
  }
  function expired(session) {
    return Date.now() >= session.expires || Date.now() >= session.idleUntil;
  }
  function active(req) {
    return sessions.get(req.sessionId) === req.session && !expired(req.session);
  }
  function requireLogin(req) {
    sessions.delete(req.sessionId);
    throw new RequestError(401, 'Your session has ended. Sign in again.');
  }
  function refreshAt(tokens) {
    // Keep active Keycloak sessions alive even if the MaaS key outlives the
    // provider's idle timeout. Never refresh while a user is inactive.
    return Date.now() + Math.min(tokens.expires_in * 1000 || config.idleMs / 2,
      tokens.refresh_expires_in * 500 || Infinity, config.idleMs / 2);
  }
  async function refresh(req, renewKeys) {
    const session = req.session;
    const client = await provider();
    let tokens;
    try {
      tokens = await oidc.refreshTokenGrant(client, session.refreshToken);
    } catch (err) {
      if (err.error === 'invalid_grant' || err.error === 'access_denied') requireLogin(req);
      throw new RequestError(503, 'Keycloak could not refresh your session. Please try again.');
    }
    if (!active(req) || (tokens.id_token && tokens.claims().sub !== session.subject)) requireLogin(req);
    // Save a rotated refresh token before the exchange, which may fail independently.
    session.refreshToken = tokens.refresh_token ?? session.refreshToken;
    session.idToken = tokens.id_token ?? session.idToken;
    session.refreshAt = refreshAt(tokens);
    if (!renewKeys) return;
    const token = await exchange(config, client.serverMetadata().token_endpoint, tokens.access_token);
    if (!active(req)) requireLogin(req);
    const updated = await loadSubscriptions(config, token, session.subscriptions, () => active(req));
    if (!active(req)) requireLogin(req);
    session.subscriptions = updated;
  }
  const cleanup = setInterval(() => {
    for (const [id, session] of sessions) if (expired(session)) sessions.delete(id);
  }, 60000);
  cleanup.unref();

  app.get('/healthz', (_req, res) => res.sendStatus(200));
  app.use((req, res, next) => {
    res.set({
      'Cache-Control': 'no-store',
      'Referrer-Policy': 'strict-origin',
      'X-Content-Type-Options': 'nosniff',
      'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self' " + new URL(config.issuer).origin
    });
    if (req.method === 'POST' && req.headers.origin !== config.origin) {
      return res.status(403).json({ error: 'Please submit this request from the playground.' });
    }
    const prefix = cookieName + '=';
    req.sessionId = req.headers.cookie?.split(/;\s*/).find(c => c.startsWith(prefix))?.slice(prefix.length);
    req.session = sessions.get(req.sessionId);
    if (req.session && expired(req.session)) {
      sessions.delete(req.sessionId);
      req.session = undefined;
    }
    next();
  });

  app.get('/auth/login', async (req, res) => {
    const client = await provider();
    const state = oidc.randomState();
    const nonce = oidc.randomNonce();
    const verifier = oidc.randomPKCECodeVerifier();
    const codeChallenge = await oidc.calculatePKCECodeChallenge(verifier);
    saveSession(req, res, { state, nonce, verifier }, 5 * 60000);
    res.redirect(oidc.buildAuthorizationUrl(client, {
      scope: 'openid profile', redirect_uri: callback, response_type: 'code',
      code_challenge_method: 'S256', code_challenge: codeChallenge, state, nonce
    }).href);
  });

  app.get('/auth/callback', async (req, res) => {
    const transaction = req.session;
    if (!transaction?.state) return res.redirect('/?error=login');
    sessions.delete(req.sessionId);
    const client = await provider();
    const tokens = await oidc.authorizationCodeGrant(client, new URL(req.originalUrl, config.origin), {
      expectedState: transaction.state, expectedNonce: transaction.nonce,
      pkceCodeVerifier: transaction.verifier, idTokenExpected: true
    });
    const claims = tokens.claims();
    const user = claims.preferred_username || claims.name || claims.sub;
    const token = await exchange(config, client.serverMetadata().token_endpoint, tokens.access_token);
    const started = Date.now();
    const subscriptions = await loadSubscriptions(config, token);
    const refreshToken = config.autoRenew ? tokens.refresh_token : undefined;
    const ttl = started + (refreshToken ? config.sessionMs : config.keyMinutes * 60000) - Date.now();
    if (ttl <= 0) throw new RequestError(502, 'Subscription setup timed out. Sign in again.');
    saveSession(req, res, {
      user, subject: claims.sub, idToken: tokens.id_token, subscriptions, refreshToken,
      refreshAt: refreshAt(tokens), idleUntil: Date.now() + config.idleMs
    }, ttl);
    res.redirect('/');
  });

  app.post('/auth/logout', async (req, res) => {
    sessions.delete(req.sessionId);
    res.clearCookie(cookieName, cookie);
    if (!req.session?.idToken) return res.redirect(303, '/');
    const client = await provider();
    res.redirect(303, oidc.buildEndSessionUrl(client, {
      id_token_hint: req.session.idToken, post_logout_redirect_uri: config.origin + '/'
    }).href);
  });

  app.get('/api/session', (req, res) => {
    if (!req.session?.user) return res.json({ appName: config.appName, user: null });
    const { user, subscriptions } = req.session;
    res.json({
      appName: config.appName, user, subscriptions: Array.from(subscriptions.values(), sub => ({
        id: sub.id, name: sub.name, description: sub.description, priority: sub.priority,
        refs: sub.refs.map(ref => ref.displayName), error: sub.error,
        keyGeneration: sub.generation, keyExpiresAt: sub.expires
      }))
    });
  });

  app.use('/api', (req, res, next) => {
    if (!req.session?.user) return res.status(401).json({ error: 'Your session has ended. Sign in again.' });
    next();
  });
  async function subscription(req, id) {
    const session = req.session;
    if (!session.subscriptions.has(id)) throw new RequestError(403, 'Choose a subscription from your account.');
    session.idleUntil = Date.now() + config.idleMs;
    if (session.refreshToken) {
      // One in-flight grant per session, including when two subscriptions are used together.
      if (!session.pending) {
        const renewBy = Date.now() + config.renewBeforeMs;
        const due = [...session.subscriptions.values()].some(s => s.expires <= renewBy) ||
          Boolean(session.subscriptions.get(id).error);
        if (due || session.refreshAt <= Date.now()) {
          session.pending = refresh(req, due).finally(() => { session.pending = undefined; });
        }
      }
      if (session.pending) await session.pending;
      if (!active(req)) requireLogin(req);
    }
    const sub = session.subscriptions.get(id);
    if (!sub) throw new RequestError(403, 'Choose a subscription from your account.');
    if (sub.error) throw new RequestError(502, sub.error);
    if (sub.expires <= Date.now()) throw new RequestError(401, 'Your subscription key expired. Sign in again.');
    return sub;
  }
  app.get('/api/models', async (req, res) => {
    const sub = await subscription(req, req.query.subscription);
    res.json({ models: await discoverModels(config, sub) });
  });
  app.post('/api/chat', express.json({ limit: '512kb' }), async (req, res) => {
    const { subscription: id, model: modelId, messages } = req.body || {};
    if (!Array.isArray(messages) || !messages.length || messages.length > 101 ||
      messages.at(-1)?.role !== 'user' || !messages.every((m, i) =>
        m?.role === (i % 2 === 0 ? 'user' : 'assistant') && typeof m.content === 'string' && m.content.trim())) {
      throw new RequestError(400, 'Send a conversation ending with a user message.');
    }
    const history = messages.map(({ role, content }) => ({ role, content }));
    const sub = await subscription(req, id);
    // A new key must rediscover allowed models before an existing chat can continue.
    if (!sub.models && sub.generation > 1) await discoverModels(config, sub);
    if (!active(req)) requireLogin(req);
    const model = sub.models?.get(modelId);
    if (!model) throw new RequestError(400, 'Choose an available model from this subscription.');
    res.json(await complete(sub, model, history, telemetry));
  });
  app.use(express.static(fileURLToPath(new URL('./public/', import.meta.url))));
  app.use((_req, res) => res.sendStatus(404));
  app.use((err, req, res, _next) => {
    const known = err instanceof RequestError;
    if (req.path.startsWith('/auth/')) {
      // Upstream exceptions may contain tokens. Log only the stage and safe status.
      console.error('Authentication request failed', req.path, known ? err.message : err.code || err.name);
      let stage = 'login';
      if (known && err.message.startsWith('Keycloak token exchange')) stage = 'exchange';
      if (known && err.message.startsWith('MaaS')) stage = 'subscriptions';
      return res.redirect('/?error=' + stage);
    }
    if (err.type === 'entity.too.large') return res.status(413).json({ error: 'Conversation is too long. Start a new chat.' });
    if (err.type === 'entity.parse.failed') return res.status(400).json({ error: 'Invalid JSON request.' });
    res.status(known ? err.status : 500).json({
      error: known ? err.message : 'The request could not be completed.',
      remainingTokens: known && req.path === '/api/chat' ? err.remainingTokens : undefined
    });
  });
  return app;
}
