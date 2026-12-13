import {fixtureSession, issuedSession} from './session_contract.js';
import worker, {createAdminSessionToken, createGuestSessionToken, stripAccessCredentials} from './worker.js';
import {createMemberSession, MEMBER_COOKIE} from './member_session.js';
import {createTurnstileClient} from './turnstile_client.js';

const assert = (value, message = 'Turnstile assertion failed') => { if (!value) throw new Error(message); };
const equal = (a, b) => assert(a === b, `${String(a)} !== ${String(b)}`);
const HOST = 'viewer.example.test';
const VERIFY = 'https://challenges.cloudflare.com/turnstile/v0/siteverify';
const supportBody = JSON.stringify({category: 'other', expected_behavior: 'Synthetic expected', actual_behavior: 'Synthetic actual', reproduction_steps: '', impact: '', source: 'public_entrance'});
function environment(extra = {}) {
  const allow = {limit: async () => ({success: true})};
  return {
    TURNSTILE_ENABLED: '1', TURNSTILE_SITE_KEY: 'synthetic-site-key-123', TURNSTILE_HOSTNAME: HOST,
    TURNSTILE_SECRET_KEY: 'synthetic-turnstile-secret-never-real-123', // pragma: allowlist secret -- synthetic fixture
    GUEST_SESSION_SECRET: 'synthetic-guest-signing-secret-never-real-123', // pragma: allowlist secret -- synthetic fixture
    ADMIN_SESSION_SECRET: 'synthetic-admin-signing-secret-never-real-123', // pragma: allowlist secret -- synthetic fixture
    ORIGIN_PRINCIPAL_SECRET: 'synthetic-origin-signing-secret-never-real-123', // pragma: allowlist secret -- synthetic fixture
    MEMBER_SESSION_SECRET: 'synthetic-member-signing-secret-never-real-123', // pragma: allowlist secret -- synthetic fixture
    ACCESS_TEAM_DOMAIN: 'https://synthetic.cloudflareaccess.com', ACCESS_AUD: 'synthetic-admin-audience',
    MEMBER_ACCESS_ENABLED: '1', MEMBER_ACCESS_AUD: 'synthetic-member-audience',
    ADMIN_IDENTITY_ALLOWLIST: JSON.stringify({emails: ['synthetic@syss.edu.hk']}),
    ORIGIN_PRINCIPAL_KID: 'synthetic-v1', AUTH_EPOCH: 1,
    GUEST_START_RATE_LIMITER: allow, PUBLIC_SUPPORT_RATE_LIMITER: allow, PUBLIC_VIEW_RATE_LIMITER: allow,
    ...extra,
  };
}
function request(path, {token = 'synthetic-token', method = 'POST', headers = {}, body, origin = `https://${HOST}`} = {}) {
  return new Request(`https://${HOST}${path}`, {method, headers: {
    Origin: origin, Accept: 'application/json', 'CF-Connecting-IP': '192.0.2.21',
    ...(token === null ? {} : {'CF-Turnstile-Response': token}), ...headers,
  }, ...(body === undefined ? {} : {body})});
}
const accepted = action => new Response(JSON.stringify({success: true, hostname: HOST, action}));
async function mockVerify(handler, run) {
  const previous = globalThis.fetch;
  let calls = 0;
  globalThis.fetch = async (url, init) => {
    equal(String(url), VERIFY); equal(init.method, 'POST'); equal(init.redirect, 'error');
    const fields = new URLSearchParams(init.body);
    equal([...fields.keys()].sort().join(','), 'response,secret');
    equal(fields.get('secret'), environment().TURNSTILE_SECRET_KEY);
    assert(init.signal instanceof AbortSignal);
    calls += 1;
    return handler(url, init, calls);
  };
  try { await run(() => calls); } finally { globalThis.fetch = previous; }
}
// These inputs are complete response bodies or policies. In both cases
// even a single reference to the provider must fail the test.
function noChallengeReference(text) {
  const host = new URL(VERIFY).hostname;
  assert(!text.toLowerCase().includes(host), 'Unexpected Turnstile reference');
}
function noCookie(result) { assert(!result.headers.has('Set-Cookie'), 'Refusal changed cookies'); }

Deno.test('Turnstile OFF keeps public HTML and established asset bytes and hashes unchanged', async () => {
  await mockVerify(() => { throw new Error('Unexpected provider request'); }, async calls => {
    for (const path of ['/', '/view', '/support', '/?guest=1', '/viewer.js', '/support-feedback.js', '/viewer.css', '/theme-bootstrap.js']) {
      const off = await worker.fetch(request(path, {method: 'GET'}), {TURNSTILE_ENABLED: '0', TURNSTILE_SITE_KEY: '<ignored>'}, {});
      const absent = await worker.fetch(request(path, {method: 'GET'}), {}, {});
      equal(off.status, absent.status);
      equal(off.headers.get('Content-Security-Policy'), absent.headers.get('Content-Security-Policy'));
      const left = await off.text(), right = await absent.text();
      // Entry references are intentionally fresh per request.
      equal(left.replace(/GW-[A-Z0-9-]+/g, 'GW-REFERENCE'), right.replace(/GW-[A-Z0-9-]+/g, 'GW-REFERENCE'));
      noChallengeReference(left);
      assert(!left.includes('id="humanCheck"'));
    }
    const guest = await worker.fetch(request('/auth/guest/start', {token: null}), environment({TURNSTILE_ENABLED: '0'}), {});
    equal(guest.status, 201); equal(calls(), 0);
  });
});

Deno.test('Turnstile page config and CSP are confined to two anonymous pages', async () => {
  const env = environment();
  for (const path of ['/support', '/?guest=1']) {
    const result = await worker.fetch(request(path, {method: 'GET'}), env, {});
    equal(result.status, 200);
    const html = await result.text(), csp = result.headers.get('Content-Security-Policy');
    assert(html.includes('id="humanCheck"') && html.includes(env.TURNSTILE_SITE_KEY) && html.includes(HOST));
    assert(!html.includes(env.TURNSTILE_SECRET_KEY));
    assert(csp.includes("script-src 'self' https://challenges.cloudflare.com"));
    assert(csp.includes('frame-src https://challenges.cloudflare.com'));
    assert(csp.includes("connect-src 'self'") && !csp.includes('unsafe-inline'));
    assert(/src="\/(viewer|support-feedback)-turnstile\.js\?v=[a-f0-9]{64}"/.test(html));
    const head = await worker.fetch(request(path, {method: 'HEAD'}), env, {});
    equal(await head.text(), ''); equal(head.headers.get('Content-Security-Policy'), csp);
  }
  for (const path of ['/', '/view', '/auth/member', '/auth/member/help']) {
    const result = await worker.fetch(request(path, {method: 'GET'}), env, {});
    assert(!(await result.text()).includes('id="humanCheck"'));
    noChallengeReference(result.headers.get('Content-Security-Policy'));
  }
  const session = await createGuestSessionToken(env);
  env.ROSTER_ORIGIN = {fetch: async () => new Response('authenticated-support', {headers: {'Content-Security-Policy': "default-src 'self'"}})};
  const authenticated = await worker.fetch(request('/support', {method: 'GET', headers: {Cookie: await fixtureSession('__Host-SingYinGuestSession',session.token)}}), env, {});
  equal(await authenticated.text(), 'authenticated-support');
  equal(authenticated.headers.get('Content-Security-Policy'), "default-src 'self'");
});

Deno.test('Turnstile configuration errors are closed only on protected surfaces', async () => {
  await mockVerify(() => { throw new Error('Unexpected provider request'); }, async calls => {
    for (const extra of [{TURNSTILE_ENABLED: ''}, {TURNSTILE_ENABLED: 'true'}, {TURNSTILE_SECRET_KEY: ''},
      {TURNSTILE_SITE_KEY: '<script>'}, {TURNSTILE_HOSTNAME: '*.example.test'}, {TURNSTILE_HOSTNAME: HOST.toUpperCase()},
      {TURNSTILE_HOSTNAME: 'https://' + HOST}]) {
      for (const path of ['/auth/guest/start', '/api/support/incidents']) {
        const result = await worker.fetch(request(path, {body: path.includes('/api/') ? supportBody : undefined}), environment(extra), {});
        equal(result.status, 503); noCookie(result);
      }
      equal((await worker.fetch(request('/', {method: 'GET'}), environment(extra), {})).status, 200);
      equal((await worker.fetch(request('/view', {method: 'GET'}), environment(extra), {})).status, 200);
    }
    equal(calls(), 0);
  });
});

Deno.test('Turnstile request controls reject before Siteverify and never change sessions', async () => {
  await mockVerify(() => { throw new Error('Unexpected provider request'); }, async calls => {
    for (const path of ['/auth/guest/start', '/api/support/incidents']) {
      const body = path.includes('/api/') ? supportBody : undefined;
      for (const token of [null, '', 'x'.repeat(2049), 'one,two', 'one two']) {
        const result = await worker.fetch(request(path, {token, body, headers: {Cookie: `${MEMBER_COOKIE}=synthetic-invalid-cookie`}}), environment(), {});
        equal(result.status, 403); noCookie(result);
      }
      for (const options of [{origin: 'https://other.example.test'}, {method: 'DELETE'}]) {
        const result = await worker.fetch(request(path, options), environment(), {});
        assert(result.status === 403 || result.status === 405); noCookie(result);
      }
      const limited = {limit: async () => ({success: false})};
      const result = await worker.fetch(request(path, {body}), environment({GUEST_START_RATE_LIMITER: limited, PUBLIC_SUPPORT_RATE_LIMITER: limited}), {});
      equal(result.status, 429); noCookie(result);
    }
    const oversized = await worker.fetch(request('/api/support/incidents', {body: 'x'.repeat(16385)}), environment(), {});
    equal(oversized.status, 413);
    const guestBody = await worker.fetch(request('/auth/guest/start', {body: 'unexpected'}), environment(), {});
    equal(guestBody.status, 400);
    equal(calls(), 0);
  });
});

Deno.test('Turnstile strict Siteverify decisions bind both action and exact hostname', async () => {
  for (const path of ['/auth/guest/start', '/api/support/incidents']) {
    const action = path.includes('/api/') ? 'public_support' : 'guest_start';
    for (const payload of [{success: false}, {success: true, hostname: HOST, action: 'other'},
      {success: true, hostname: 'other.example.test', action}, {success: true, hostname: HOST.toUpperCase(), action},
      {success: 'true', hostname: HOST, action}, {success: true}, [], null]) {
      await mockVerify(() => new Response(JSON.stringify(payload)), async calls => {
        let originCalls = 0;
        const result = await worker.fetch(request(path, {body: path.includes('/api/') ? supportBody : undefined}),
          environment({ROSTER_ORIGIN: {fetch: () => { originCalls++; throw new Error('Refusal reached origin'); }}}), {});
        assert(result.status === 403 || result.status === 503); noCookie(result);
        equal(calls(), 1); equal(originCalls, 0);
      });
    }
  }
});

Deno.test('Turnstile provider errors malformed oversized and stalled responses fail closed', async () => {
  for (const handler of [() => new Response('unavailable', {status: 503}), () => new Response('not JSON'),
    () => new Response('x'.repeat(16385)), () => {throw new Error('synthetic network failure');}]) {
    await mockVerify(handler, async () => {
      const result = await worker.fetch(request('/auth/guest/start'), environment(), {});
      equal(result.status, 503); noCookie(result);
    });
  }
  const previousTimeout = globalThis.setTimeout, previousClear = globalThis.clearTimeout;
  let fireTimeout, cleared = false, signal;
  globalThis.setTimeout = (callback, duration) => {equal(duration, 10000); fireTimeout = callback; return 123;};
  globalThis.clearTimeout = id => {equal(id, 123); cleared = true;};
  try {
    await mockVerify((_url, init) => {signal = init.signal; queueMicrotask(() => fireTimeout()); return new Promise(() => {});}, async () => {
      const result = await worker.fetch(request('/auth/guest/start'), environment(), {});
      equal(result.status, 503); noCookie(result); assert(signal.aborted && cleared);
    });
  } finally {globalThis.setTimeout = previousTimeout; globalThis.clearTimeout = previousClear;}
});

Deno.test('Turnstile successful Guest start preserves cookies and a later revocation failure sets none', async () => {
  await mockVerify(() => accepted('guest_start'), async () => {
    const env = environment();
    const result = await worker.fetch(request('/auth/guest/start'), env, {});
    equal(result.status, 201); await issuedSession(result, '__Host-SingYinGuestSession');
    const now = Math.floor(Date.now() / 1000);
    const session = await createMemberSession({email: 'synthetic@syss.edu.hk', sub: 'synthetic-subject',
      iss: env.ACCESS_TEAM_DOMAIN, iat: now, exp: now + 600}, env);
    let revocations = 0;
    env.ROSTER_ORIGIN = {fetch: async req => {equal(new URL(req.url).pathname, '/api/auth/session/revoke');
      assert(!req.headers.has('CF-Turnstile-Response')); revocations++; return new Response('', {status: 503});}};
    const refused = await worker.fetch(request('/auth/guest/start', {headers: {Cookie: await fixtureSession(MEMBER_COOKIE,session.token)}}), env, {});
    assert(refused.status >= 400); noCookie(refused); equal(revocations, 1);
  });
});

Deno.test('Turnstile successful Support preserves body and principal while stripping token; origin failure is uncertain', async () => {
  await mockVerify(() => accepted('public_support'), async () => {
    let originCalls = 0;
    const env = environment({ROSTER_ORIGIN: {fetch: async req => {
      originCalls++; equal(await req.text(), supportBody);
      assert(!req.headers.has('CF-Turnstile-Response')); assert(req.headers.has('X-Sing-Yin-Origin-Principal'));
      return new Response(JSON.stringify({status: 'saved', incidentId: 'INC-20261015-ABCDEF12'}), {status: 201});
    }}});
    const result = await worker.fetch(request('/api/support/incidents', {body: supportBody, headers: {'Content-Type': 'application/json'}}), env, {});
    equal(result.status, 201); equal(originCalls, 1); noCookie(result);
    env.ROSTER_ORIGIN.fetch = async () => {originCalls++; throw new Error('Synthetic lost origin reply');};
    const uncertain = await worker.fetch(request('/api/support/incidents', {body: supportBody}), env, {});
    equal(uncertain.status, 503); equal(originCalls, 2); noCookie(uncertain);
    const client = await (await worker.fetch(request('/support-feedback-turnstile.js', {method: 'GET'}), env, {})).text();
    assert(client.includes("server_persistence: persisted ? true : 'unconfirmed'"));
    assert(client.includes('humanCheck.reset()') && client.includes('submitButton.disabled || !form.reportValidity()'));
    assert(!client.includes('form.reset()'));
  });
  const stripped = stripAccessCredentials(new Headers({'CF-Turnstile-Response': 'sensitive-token', 'Content-Type': 'application/json'}));
  assert(!stripped.has('CF-Turnstile-Response')); equal(stripped.get('Content-Type'), 'application/json');
});

function browserFixture({hash = '', provider = true} = {}) {
  const listeners = new Map(), documentListeners = new Map(), callbacks = [], timers = new Map();
  const elements = {humanCheck: {dataset: {sitekey: 'synthetic-site-key-123', hostname: HOST, action: 'guest_start'}},
    humanCheckStatus: {textContent: ''}, humanCheckRetry: {addEventListener: (_name, callback) => {elements.retry = callback;}}};
  let nextTimer = 0, removed = 0, appended = 0;
  const host = {
    location: {hostname: HOST, hash}, Event,
    setTimeout: callback => {timers.set(++nextTimer, callback); return nextTimer;}, clearTimeout: id => timers.delete(id),
    addEventListener: (name, callback) => {const previous = listeners.get(name); listeners.set(name, event => {previous?.(event); callback(event);});},
    document: {getElementById: id => elements[id], createElement: () => ({remove() {}}),
      head: {appendChild() {appended++;}}, dispatchEvent: event => documentListeners.get(event.type)?.(event),
      addEventListener: (name, callback) => documentListeners.set(name, callback)},
    ...(provider ? {turnstile: {render: (_container, options) => {callbacks.push(options); return callbacks.length;}, remove: () => {removed++;}}} : {}),
  };
  return {host, elements, callbacks, timers, listeners, get removed() {return removed;}, get appended() {return appended;}};
}

Deno.test('Turnstile client consumes once ignores late callbacks and renews after expiry retry and BFCache', async () => {
  const fixture = browserFixture(), {host, callbacks, elements, listeners, timers} = fixture;
  const client = createTurnstileClient(host);
  const first = client.takeToken(); callbacks[0].callback('first'); equal(await first, 'first');
  callbacks[0].callback('duplicate');
  await client.takeToken().then(() => {throw new Error('Reused token');}, () => {});
  client.reset(); equal(callbacks.length, 2);
  const second = client.takeToken(); callbacks[0].callback('late'); callbacks[1].callback('second'); equal(await second, 'second');
  callbacks[1]['expired-callback'](); equal(callbacks.length, 3);
  const waiting = client.takeToken(); const refused = waiting.then(() => {throw new Error('Unverified token');}, () => {});
  callbacks[2]['error-callback'](); await refused;
  elements.retry(); equal(callbacks.length, 4);
  listeners.get('pagehide')({}); equal(timers.size, 0);
  listeners.get('pageshow')({persisted: true}); equal(callbacks.length, 5);
  const restored = client.takeToken(); callbacks[4].callback('restored'); equal(await restored, 'restored');
  listeners.get('pagehide')({}); equal(timers.size, 0);
});

Deno.test('Turnstile client blocks share fragments and bounds loader and token waits without form access', async () => {
  const blocked = browserFixture({hash: '#synthetic-share-secret', provider: false});
  const blockedClient = createTurnstileClient(blocked.host); equal(blocked.appended, 0);
  await blockedClient.takeToken().then(() => {throw new Error('Fragment bypass');}, () => {});
  equal(blocked.timers.size, 0);
  const fixture = browserFixture({provider: false});
  const client = createTurnstileClient(fixture.host); equal(fixture.appended, 1);
  const waiting = client.takeToken().then(() => {throw new Error('Unverified token');}, () => {});
  for (const callback of [...fixture.timers.values()]) callback();
  await waiting;
  fixture.listeners.get('pagehide')({}); equal(fixture.timers.size, 0);
});

Deno.test('Turnstile client handles synchronous render callback failure and token without stale widgets or waits', async () => {
  const failed = browserFixture();
  const removed = [];
  failed.host.turnstile = {render: (_container, callbacks) => {callbacks['error-callback'](); return 'stale';}, remove: id => removed.push(id)};
  const client = createTurnstileClient(failed.host);
  await client.takeToken().then(() => {throw new Error('Failed render accepted');}, () => {});
  assert(removed.includes('stale')); equal(failed.timers.size, 0);
  const ready = browserFixture();
  ready.host.turnstile.render = (_container, callbacks) => {callbacks.callback('synchronous-token'); return 'ready';};
  const immediate = createTurnstileClient(ready.host);
  equal(await immediate.takeToken(), 'synchronous-token'); equal(ready.timers.size, 0);
  ready.listeners.get('pagehide')({});
});

async function executedSupportFixture(fetchResult, verifyImmediately = true, asset = '/support-feedback-turnstile.js') {
  const fixture = browserFixture(), {host, elements, callbacks} = fixture;
  elements.humanCheck.dataset.action = 'public_support';
  const submitted = [];
  host.document.documentElement = {dataset: {}};
  host.document.getElementById = id => {
    if (!elements[id]) elements[id] = {
      dataset: {}, textContent: '', hidden: true, disabled: false, value: 'Synthetic input retained', listeners: new Map(),
      addEventListener(name, callback) {this.listeners.set(name, callback);},
      setAttribute() {}, removeAttribute() {}, scrollIntoView() {}, reportValidity: () => true,
    };
    return elements[id];
  };
  host.document.getElementById('supportEmail').dataset.email = 'synthetic@example.test';
  const render = host.turnstile.render;
  host.turnstile.render = (container, options) => {
    const id = render(container, options);
    if (verifyImmediately) options.callback('synthetic-token-' + id);
    return id;
  };
  const script = await (await worker.fetch(request(asset, {method: 'GET'}), environment(), {})).text();
  const context = {globalThis: host, document: host.document, window: host, location: host.location,
    matchMedia: () => ({matches: false, addEventListener() {}}), requestAnimationFrame: callback => callback(),
    fetch: async (url, init) => {equal(url, '/api/support/incidents'); submitted.push(init); return fetchResult(url, init);},
    setTimeout: host.setTimeout, clearTimeout: host.clearTimeout};
  const inspect = new Function(...Object.keys(context), script + '\nreturn () => preparedReport;')(...Object.values(context));
  const submit = () => elements.publicSupportForm.listeners.get('submit')({preventDefault() {}});
  const reset = () => {
    elements.publicSupportForm.listeners.get('reset')();
    // Model the browser default reset after its reset event.
    for (const id of ['supportExpected', 'supportActual', 'supportSteps', 'supportImpact']) elements[id].value = '';
  };
  return {...fixture, submitted, inspect, submit, reset, callbacks};
}

Deno.test('Turnstile composed Support renders uncertainty and retains inputs after a lost origin reply', async () => {
  const fixture = await executedSupportFixture(() => {throw new Error('Synthetic lost reply after possible persistence');});
  try {
    const first = fixture.submit(); await fixture.submit(); await first;
    equal(fixture.submitted.length, 1);
    const payload = JSON.parse(fixture.submitted[0].body);
    equal(Object.keys(payload).sort().join(','), 'actual_behavior,category,expected_behavior,impact,reproduction_steps,source');
    assert(!fixture.submitted[0].body.includes('synthetic-token'));
    equal(fixture.elements.supportActual.value, 'Synthetic input retained');
    equal(fixture.inspect().collection.server_persistence, 'unconfirmed');
    assert(fixture.elements.supportStatus.textContent.includes('Server storage is unconfirmed'));
    assert(!fixture.elements.supportStatus.textContent.includes('Not stored'));
    equal(fixture.elements.supportResult.hidden, false);
  } finally {fixture.listeners.get('pagehide')({});}
});

Deno.test('Turnstile composed Support clear invalidates pending verification and late origin completion', async () => {
  const waiting = await executedSupportFixture(() => {throw new Error('Must not submit before verification');}, false);
  try {
    const pending = waiting.submit(); waiting.reset(); await pending;
    equal(waiting.submitted.length, 0); equal(waiting.inspect(), null);
    equal(waiting.elements.supportResult.hidden, true); equal(waiting.elements.supportActual.value, '');
  } finally {waiting.listeners.get('pagehide')({});}
  let finish;
  const late = await executedSupportFixture(() => new Promise(resolve => {finish = resolve;}));
  try {
    const pending = late.submit(); await Promise.resolve();
    equal(late.submitted.length, 1);
    late.reset(); assert(late.submitted[0].signal.aborted);
    finish(new Response(JSON.stringify({status: 'saved', incidentId: 'INC-20261015-ABCDEF12'}), {status: 201}));
    await pending;
    equal(late.inspect(), null); equal(late.elements.supportResult.hidden, true);
    assert(late.elements.supportStatus.textContent.includes('clearing does not withdraw'));
    equal(late.elements.supportActual.value, '');
  } finally {late.listeners.get('pagehide')({});}
});

for (const mode of ['admin', 'guest']) {
  Deno.test(`Turnstile refusal cannot revoke a retained ${mode} session`, async () => {
    const env = environment();
    const previous = mode === 'admin'
      ? await createAdminSessionToken('synthetic@syss.edu.hk', Math.floor(Date.now() / 1000) + 600, env)
      : await createGuestSessionToken(env);
    const name = mode === 'admin' ? '__Host-SingYinAdminSession' : '__Host-SingYinGuestSession';
    const headers = {Cookie: await fixtureSession(name,previous.token)};
    let originCalls = 0;
    env.ROSTER_ORIGIN = {fetch() {originCalls++; throw new Error('Unverified replacement reached origin');}};
    await mockVerify(() => new Response(JSON.stringify({success: false})), async calls => {
      const result = await worker.fetch(request('/auth/guest/start', {headers}), env, {});
      equal(result.status, 403); noCookie(result); equal(calls(), 1); equal(originCalls, 0);
    });
  });
  for (const revokeStatus of [204, 503, 'throw']) {
    Deno.test(`Turnstile precedes ${mode} revocation and Guest cookies require acknowledgement ${revokeStatus}`, async () => {
      const env = environment(), order = [];
      const previous = mode === 'admin'
        ? await createAdminSessionToken('synthetic@syss.edu.hk', Math.floor(Date.now() / 1000) + 600, env)
        : await createGuestSessionToken(env);
      const name = mode === 'admin' ? '__Host-SingYinAdminSession' : '__Host-SingYinGuestSession';
      env.ROSTER_ORIGIN = {fetch(originRequest) {
        order.push('revoke');
        equal(originRequest.method, 'POST'); equal(new URL(originRequest.url).pathname, '/api/auth/session/revoke');
        assert(!originRequest.headers.has('CF-Turnstile-Response'));
        if (revokeStatus === 'throw') throw new Error('synthetic unavailable origin');
        return new Response(null, {status: revokeStatus});
      }};
      await mockVerify(() => {order.push('verify'); return accepted('guest_start');}, async calls => {
        const result = await worker.fetch(request('/auth/guest/start', {
          headers: {Cookie: await fixtureSession(name,previous.token)},
        }), env, {});
        equal(order.join(','), 'verify,revoke'); equal(calls(), 1);
        if (revokeStatus === 204) {
          equal(result.status, 201); await issuedSession(result, '__Host-SingYinGuestSession');
        } else {assert(result.status >= 400); noCookie(result);}
      });
    });
  }
}


for (const asset of ['/support-feedback.js', '/support-feedback-turnstile.js']) {
  for (const outcome of ['lost-reply', 'malformed-201', 'invalid-id', 'unavailable', 'unexpected-200', 'missing-status', 'wrong-type-status', 'contradictory-status']) {
    Deno.test(`Support ${asset} keeps ${outcome} unknown without replacement retry`, async () => {
      const fixture = await executedSupportFixture(() => {
        if (outcome === 'lost-reply') throw new Error('Synthetic lost reply after possible commit');
        if (outcome === 'malformed-201') return new Response('{', {status: 201});
        if (outcome === 'missing-status') return new Response(JSON.stringify({incidentId: 'INC-20261017-ABCDEF12'}), {status: 201});
        if (outcome === 'wrong-type-status') return new Response(JSON.stringify({status: true, incidentId: 'INC-20261017-ABCDEF12'}), {status: 201});
        if (outcome === 'contradictory-status') return new Response(JSON.stringify({status: 'not_saved', incidentId: 'INC-20261017-ABCDEF12'}), {status: 201});
        if (outcome === 'invalid-id') return new Response(JSON.stringify({status: 'saved', incidentId: 'FB-not-a-server-receipt'}), {status: 201});
        if (outcome === 'unexpected-200') return new Response(JSON.stringify({status: 'saved', incidentId: 'INC-20261017-ABCDEF12'}), {status: 200});
        return new Response(JSON.stringify({error: 'support_temporarily_unavailable'}), {status: 503});
      }, true, asset);
      try {
        const first = fixture.submit(); await fixture.submit(); await first;
        await Promise.resolve(); await Promise.resolve();
        equal(fixture.submitted.length, 1);
        equal(fixture.inspect().collection.server_persistence, 'unconfirmed');
        equal(fixture.elements.supportActual.value, 'Synthetic input retained');
        assert(fixture.elements.supportStatus.textContent.includes('Server storage is unconfirmed'));
        assert(!fixture.elements.supportStatus.textContent.includes('Not stored'));
        assert(fixture.elements.supportResultGuidanceEn.textContent.includes('may create a duplicate'));
        equal(fixture.elements.supportResult.hidden, false);
      } finally {fixture.listeners.get('pagehide')?.({});}
    });
  }
  Deno.test(`Support ${asset} recognizes only a valid saved 201 receipt`, async () => {
    const fixture = await executedSupportFixture(() => new Response(JSON.stringify({
      status: 'saved', incidentId: 'INC-20261017-ABCDEF12',
    }), {status: 201}), true, asset);
    try {
      await fixture.submit(); equal(fixture.submitted.length, 1);
      equal(fixture.inspect().collection.server_persistence, true);
      equal(fixture.inspect().incident_id, 'INC-20261017-ABCDEF12');
      assert(fixture.elements.supportStatus.textContent.includes('Saved securely'));
    } finally {fixture.listeners.get('pagehide')?.({});}
  });
}


// Completion does not depend on an optional operator email projection.
for (const asset of ['/support-feedback.js', '/support-feedback-turnstile.js']) {
  for (const outcome of ['saved', 'unknown']) {
    Deno.test(`Support ${asset} presents ${outcome} without an operator email`, async () => {
      const fixture = await executedSupportFixture(() => {
        if (outcome === 'unknown') throw new Error('Synthetic lost reply after possible commit');
        return new Response(JSON.stringify({status: 'saved', incidentId: 'INC-20261017-ABCDEF12'}), {status: 201});
      }, true, asset);
      fixture.elements.supportEmail.dataset.email = '';
      try {
        await fixture.submit();
        equal(fixture.submitted.length, 1);
        equal(fixture.elements.supportBuild.disabled, false);
        equal(fixture.elements.supportResult.hidden, false);
        equal(fixture.elements.supportActual.value, 'Synthetic input retained');
        if (outcome === 'saved') {
          equal(fixture.inspect().collection.server_persistence, true);
          equal(fixture.elements.supportIncidentId.textContent, 'INC-20261017-ABCDEF12');
          assert(fixture.elements.supportStatus.textContent.includes('Saved securely'));
        } else {
          equal(fixture.inspect().collection.server_persistence, 'unconfirmed');
          assert(fixture.elements.supportStatus.textContent.includes('Server storage is unconfirmed'));
          assert(fixture.elements.supportResultGuidanceEn.textContent.includes('may create a duplicate'));
        }
      } finally {fixture.listeners.get('pagehide')?.({});}
    });
  }
}
