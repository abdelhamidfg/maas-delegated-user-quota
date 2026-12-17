import assert from 'node:assert/strict';
import test from 'node:test';
import { lookupRemainingTokens } from '../quota.js';

const baseUrl = 'http://limitador.test';
const userField = 'auth.identity.userid';
const subscriptionField = 'auth.identity.selected_subscription_key';
const route = 'llm/model-route';
const subscriptionKey = 'tenant/basic@llm/model';
const marker = 'tokenlimit.tokens_500_per_4m__f1cd9541';
const lookup = {
  baseUrl, route, subscriptionKey, username: 'sara',
  tokenRateLimits: [{ limit: 500, window: '4m' }]
};

function tokenRule(namespace = route) {
  return {
    name: 'tokens-500-per-4m', namespace, max_value: 500, seconds: 240,
    variables: [`descriptors[0]["${subscriptionField}"]`, `descriptors[0]["${userField}"]`],
    conditions: [`descriptors[0]["${marker}"] == "1"`]
  };
}

// The simulated service exposes only the two read-only operations. Keep a log of
// unexpected calls because the quota lookup intentionally absorbs upstream errors.
function mockLimitador(t, { rules, check }) {
  const unexpected = [];
  const probes = [];
  t.mock.method(globalThis, 'fetch', async (input, options) => {
    const request = new Request(input, options);
    const url = new URL(request.url);
    if (url.origin === baseUrl && request.method === 'GET' && url.pathname.startsWith('/limits/')) {
      return Response.json(rules(decodeURIComponent(url.pathname.slice('/limits/'.length))));
    }
    if (url.origin === baseUrl && request.method === 'POST' && url.pathname === '/check') {
      const probe = await request.json();
      probes.push(probe);
      return new Response(null, { status: check(probe) });
    }
    unexpected.push([request.method, request.url]);
    return new Response(null, { status: 404 });
  });
  t.after(() => assert.deepEqual(unexpected, []));
  return probes;
}

test('read-only checks distinguish current balances across users, subscriptions and model routes', async t => {
  const otherRoute = 'llm/other-route';
  const cases = [
    { route, subscriptionKey, username: 'sara', balance: 318 },
    { route, subscriptionKey, username: 'john', balance: 0 },
    { route, subscriptionKey: 'tenant/premium@llm/model', username: 'sara', balance: 500 },
    { route: otherRoute, subscriptionKey: 'tenant/basic@llm/other', username: 'sara', balance: 1 }
  ];
  const probes = mockLimitador(t, {
    rules: namespace => [tokenRule(namespace)],
    check: ({ namespace, values, delta }) => {
      const match = cases.find(item => item.route === namespace &&
        item.subscriptionKey === values[subscriptionField] && item.username === values[userField]);
      if (values[marker] !== '1' || !match) return 200; // Limitador admits unmatched descriptors.
      return delta <= match.balance ? 200 : 429;
    }
  });
  const results = await Promise.all(cases.map(item => lookupRemainingTokens({ ...lookup, ...item })));
  assert.deepEqual(results, cases.map(item => item.balance));
  for (const { values, delta } of probes) {
    assert.deepEqual(Object.keys(values).sort(), [userField, subscriptionField, marker].sort());
    assert.ok(Number.isSafeInteger(delta) && delta >= 0);
  }
});

test('missing, mismatched or ambiguous rules leave the balance unknown', async t => {
  let rules;
  const probes = mockLimitador(t, { rules: () => rules, check: () => 429 });
  const valid = tokenRule();
  for (rules of [
    {}, [], [tokenRule('llm/other-route')], [{ ...valid, seconds: 60 }],
    [{ ...valid, variables: [`descriptors[0]["${userField}"]`] }],
    [{ ...valid, conditions: [] }],
    [valid, { ...valid, conditions: [valid.conditions[0].replace('f1cd9541', '0123abcd')] }]
  ]) {
    assert.equal(await lookupRemainingTokens(lookup), undefined);
  }
  rules = [valid];
  const tokenRateLimits = [...lookup.tokenRateLimits, { limit: 1000, window: '1h' }];
  assert.equal(await lookupRemainingTokens({ ...lookup, tokenRateLimits }), undefined);
  assert.deepEqual(probes, []);
});

test('the tightest active window determines the effective remaining tokens', async t => {
  const hourlyMarker = 'tokenlimit.tokens_1000_per_1h__11223344';
  const hourly = {
    ...tokenRule(), name: 'tokens-1000-per-1h', max_value: 1000, seconds: 3600,
    conditions: [`descriptors[0]["${hourlyMarker}"] == "1"`]
  };
  mockLimitador(t, {
    rules: () => [tokenRule(), hourly],
    check: ({ values, delta }) => {
      if (values[marker] === '1' && delta > 420) return 429;
      if (values[hourlyMarker] === '1' && delta > 18) return 429;
      return 200;
    }
  });
  const tokenRateLimits = [...lookup.tokenRateLimits, { limit: 1000, window: '1h' }];
  assert.equal(await lookupRemainingTokens({ ...lookup, tokenRateLimits }), 18);
});

test('a concurrent debit invalidates a partially measured balance', async t => {
  let balance = 318;
  mockLimitador(t, {
    rules: () => [tokenRule()],
    check: ({ delta }) => {
      const status = delta <= balance ? 200 : 429;
      if (delta === 318) balance = 5;
      return status;
    }
  });
  const result = await lookupRemainingTokens(lookup);
  assert.equal(balance, 5, 'the debit interleaved with an active lookup');
  assert.ok(result === undefined || result === 5, 'discard the stale boundary or verify the new balance');
});

test('an unmatched descriptor or failed limiter check yields no numeric balance', async t => {
  let status;
  const probes = mockLimitador(t, { rules: () => [tokenRule()], check: () => status });
  for (status of [200, 503]) {
    assert.equal(await lookupRemainingTokens(lookup), undefined);
  }
  assert.ok(probes.some(probe => probe.delta > 500), 'verify that the configured limit actually applies');
});
