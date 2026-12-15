import {fixtureSession, issuedSession} from './session_contract.js';
import worker, {validateMemberAccessJwt, createAdminSessionToken} from './worker.js';
import {createMemberSession, validateMemberSession, normalizeMemberEmail, normalizeSchoolMemberEmail, MEMBER_COOKIE, memberPathAllowed} from './member_session.js';
import {safeMemberReturn} from './member_entry.js';

Deno.test('Head roster download GET forwards only the signed Member transport and narrow token path', async () => {
  const env=environment(), created=await session(env), seen=[];
  env.ROSTER_ORIGIN={fetch:async req=>{seen.push(req);return new Response('synthetic file',{
    headers:{'Content-Type':'image/jpeg','Cache-Control':'no-store'}});}};
  const headers={Cookie:await fixtureSession(MEMBER_COOKIE, created.token),'X-Sing-Yin-Access-Mode':'admin'};
  const path='/api/generated-download/'+'a'.repeat(43);
  const response=await worker.fetch(request(path,{headers}),env,{});
  assert(response.status===200 && response.headers.get('Cache-Control').includes('no-store'));
  assert(seen.length===1 && new URL(seen[0].url).pathname===path);
  const principal=decode(seen[0].headers.get('X-Sing-Yin-Origin-Principal'));
  assert(principal.mode==='member' && principal.subject===created.payload.subject);
  assert(!seen[0].headers.has('X-Sing-Yin-Access-Mode'));
  for(const method of ['HEAD','POST','PUT','DELETE']) {
    assert(!memberPathAllowed(path,method));
    const denied=await worker.fetch(request(path,{method,headers}),env,{});
    assert([401,403].includes(denied.status));
  }
  for(const value of ['/api/generated-download/a',path+'/extra','/api/admin/shares','/settings','/_nicegui/api/resources/secret']) {
    assert(!memberPathAllowed(value,'GET'));
    const denied=await worker.fetch(request(value,{headers}),env,{});
    assert([401,403].includes(denied.status));
  }
  assert(seen.length===1);
});

Deno.test('collection return accepts only index or canonical UUID and survives verified login', async () => {
  const env=environment(), token=await jwt(claims(env));
  const previous=globalThis.fetch;globalThis.fetch=jwks;
  try {
    for (const path of ['/members/availability-collections','/members/availability-collections/11111111-1111-4111-8111-111111111111']) {
      assert(safeMemberReturn(path)===path);
      const start=await worker.fetch(request(path),env,{});
      assert(new URL(start.headers.get('Location')).searchParams.get('returnTo')===path);
      const verified=await worker.fetch(request('/auth/member/verify?returnTo='+encodeURIComponent(path),
        {headers:{'Cf-Access-Jwt-Assertion':token}}),env,{});
      assert(verified.status===303 && new URL(verified.headers.get('Location')).pathname===path);
    }
  } finally {globalThis.fetch=previous;}
});

Deno.test('a shared roster keeps the exact week across login', async () => {
  const path = '/members?publication=ROSTER-0123456789abcdef0123456789abcdef';
  const env = environment(), token = await jwt(claims(env));
  const start = await worker.fetch(request(path), env, {});
  const next = new URL(start.headers.get('Location'));
  assert(next.pathname === '/auth/member' && next.searchParams.get('returnTo') === path);
  const previous = globalThis.fetch;
  globalThis.fetch = jwks;
  try {
    const response = await worker.fetch(request('/auth/member/verify' + next.search,
      {headers: {'Cf-Access-Jwt-Assertion': token}}), env, {});
    const target = new URL(response.headers.get('Location'));
    assert(response.status === 303 && target.pathname + target.search === path);
  } finally {globalThis.fetch = previous;}
  for (const value of [path.slice(0, -1), path + '&publication=other', path + '&start=1', path.replace('ROSTER-', 'DRAFT-')]) {
    assert(safeMemberReturn(value) === null);
  }
});

Deno.test('collection return rejects encoded external privileged query and duplicate destinations', async () => {
  const env=environment();
  for (const path of ['/members/head/availability-collections','/members/availability-collections/new',
    '/members/availability-collections/AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA',
    '/members/availability-collections?person=other','/members/availability-collections/../head',
    '/members/availability-collections/%2fhead','//outside.test/members/availability-collections',
    '/members/availability-collections#private','/members/availability-collections/']) {
    assert(safeMemberReturn(path)===null,path);
    assert((await worker.fetch(request('/auth/member?returnTo='+encodeURIComponent(path)),env,{})).status===400,path);
  }
  assert((await worker.fetch(request('/auth/member?returnTo=%2Fmembers%2Favailability-collections&returnTo=%2Fmembers'),env,{})).status===400);
});

Deno.test('safe request destination survives entry help and signed login, without action capability', async () => {
  const env = environment(), token = await jwt(claims(env));
  const path = '/members/exchanges/12345678-1234-1234-1234-123456789abc';
  let originCalls = 0;
  env.ROSTER_ORIGIN = {fetch: async () => {originCalls++; return new Response('not invoked');}};
  for (const method of ['GET', 'HEAD']) {
    const start = await worker.fetch(request(path, {method}), env, {});
    const next = new URL(start.headers.get('Location'));
    assert(next.pathname === '/auth/member' && next.searchParams.get('returnTo') === path);
  }
  const suffix = '?returnTo=' + encodeURIComponent(path);
  for (const entry of ['/auth/member', '/auth/member/help']) {
    const response = await worker.fetch(request(entry + suffix), env, {});
    assert((await response.text()).includes(encodeURIComponent(path)));
  }
  const previousFetch = globalThis.fetch;
  globalThis.fetch = jwks;
  try {
    const response = await worker.fetch(request('/auth/member/verify' + suffix, {headers: {'Cf-Access-Jwt-Assertion': token}}), env, {});
    assert(response.status === 303 && new URL(response.headers.get('Location')).pathname === path);
    assert(originCalls === 0, 'Navigation/login must not perform a request command');
  } finally {globalThis.fetch = previousFetch;}
});

Deno.test('member return destination rejects external encoded privileged and duplicate input', async () => {
  const env = environment();
  for (const value of ['https://evil.test', '//evil.test', '/members/../settings', '/members/head',
    '/members/exchanges/new', '/members?token=secret', '/members#secret', '/members%2fhead', '/members\\head',
    '/members\n', '/members/exchanges/%252e%252e']) {
    assert(safeMemberReturn(value) === null, value);
    const response = await worker.fetch(request('/auth/member?returnTo=' + encodeURIComponent(value)), env, {});
    assert(response.status === 400, value);
  }
  assert((await worker.fetch(request('/auth/member?returnTo=%2Fmembers&returnTo=%2Fmembers'), env, {})).status === 400);
});

function assert(value, message = 'assertion failed') { if (!value) throw new Error(message); }
async function rejects(action) {
  let error;
  try { await action(); } catch (caught) { error = caught; }
  assert(error, 'expected rejection');
}
const encode = value => btoa(String.fromCharCode(...value)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
const json = value => encode(new TextEncoder().encode(JSON.stringify(value)));
const decode = token => JSON.parse(atob(token.split('.')[0].replaceAll('-', '+').replaceAll('_', '/')));
const pair = await crypto.subtle.generateKey({name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256',
  modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1])}, true, ['sign', 'verify']);
const jwk = {...await crypto.subtle.exportKey('jwk', pair.publicKey), kid: 'member-test', alg: 'RS256', use: 'sig'};
function environment() {
  return {
    ACCESS_TEAM_DOMAIN: `https://test-${crypto.randomUUID()}.cloudflareaccess.com`, ACCESS_AUD: 'admin-test-aud',
    MEMBER_ACCESS_ENABLED: '1', MEMBER_ACCESS_AUD: 'member-test-aud', AUTH_EPOCH: 7,
    MEMBER_SESSION_SECRET: 'test-only-member-session-key-0123456789', // pragma: allowlist secret -- synthetic fixture
    ADMIN_SESSION_SECRET: 'test-only-admin-session-key-0123456789', // pragma: allowlist secret -- synthetic fixture
    GUEST_SESSION_SECRET: 'test-only-guest-session-key-0123456789', // pragma: allowlist secret -- synthetic fixture
    ORIGIN_PRINCIPAL_SECRET: 'test-only-origin-principal-key-0123456789', // pragma: allowlist secret -- synthetic fixture
    ADMIN_IDENTITY_ALLOWLIST: JSON.stringify({emails: ['operator@example.test']}),
    MEMBER_AUTH_RATE_LIMITER: {limit: async () => ({success: true})},
  };
}
function claims(env, changes = {}) {
  const now = Math.floor(Date.now() / 1000);
  return {iss: env.ACCESS_TEAM_DOMAIN, aud: [env.MEMBER_ACCESS_AUD], type: 'app',
    sub: 'provider-subject-test', email: 'Synthetic.Member+tag@syss.edu.hk', iat: now, nbf: now - 1, exp: now + 600, ...changes};
}
async function jwt(payload) {
  const input = `${json({alg: 'RS256', kid: jwk.kid, typ: 'JWT'})}.${json(payload)}`;
  return `${input}.${encode(new Uint8Array(await crypto.subtle.sign('RSASSA-PKCS1-v1_5', pair.privateKey,
    new TextEncoder().encode(input))))}`;
}
const jwks = () => new Response(JSON.stringify({keys: [jwk]}));
function request(path, init) { return new Request('https://roster.example.test' + path, init); }
async function session(env) { return createMemberSession(claims(env), env); }

Deno.test('member JWT verifies a distinct audience and signature, never the admin allowlist', async () => {
  const env = environment();
  const valid = await jwt(claims(env));
  const result = await validateMemberAccessJwt(valid, env, {fetcher: jwks});
  assert(result.payload.email === 'Synthetic.Member+tag@syss.edu.hk');
  for (const change of [{aud: [env.ACCESS_AUD]}, {iss: 'https://forged.example.test'},
    {exp: 1}, {nbf: Math.floor(Date.now() / 1000) + 60}, {type: 'service'}, {sub: ''},
    {email: 'not-an-email'}, {email: '成员@example.test'}, {email_verified: false}]) {
    const token = await jwt(claims(env, change));
    await rejects(() => validateMemberAccessJwt(token, env, {fetcher: jwks}));
  }
  const pieces = valid.split('.');
  pieces[1] = json(claims(env, {email: 'synthetic-other@syss.edu.hk'}));
  await rejects(() => validateMemberAccessJwt(pieces.join('.'), env, {fetcher: jwks}));
  await rejects(() => validateMemberAccessJwt(valid, {...env, MEMBER_ACCESS_ENABLED: '0'}, {fetcher: jwks}));
  await rejects(() => validateMemberAccessJwt(valid, {...env, MEMBER_ACCESS_AUD: env.ACCESS_AUD}, {fetcher: jwks}));
});

Deno.test('school member admission requires an exact domain without changing shared normalization', async () => {
  const env = environment();
  assert(normalizeMemberEmail('External@example.test') === 'external@example.test');
  assert(normalizeSchoolMemberEmail(' Synthetic.Member+tag@SYSS.EDU.HK ') === 'synthetic.member+tag@syss.edu.hk');
  const staff = claims(env, {email: 'Synthetic.Teacher@SINGYIN.EDU.HK', sub: 'staff-subject'});
  const verified = await validateMemberAccessJwt(await jwt(staff), env, {fetcher: jwks});
  const token = await createMemberSession(verified.payload, env);
  const stored = await validateMemberSession(token.token, env);
  assert(stored.mode === 'member' && stored.login.subject === staff.sub);
  assert(!('role' in stored) && !JSON.stringify(stored).includes('@'));
  for (const email of ['synthetic@example.test', 'synthetic@syss.edu.hk.evil.test',
    'synthetic@sub.singyin.edu.hk', 'synthetic@singyin.edu.hk.test', 'synthetic@othersingyin.edu.hk',
    'synthetic@sub.syss.edu.hk', 'synthetic@evilsyss.edu.hk', 'synthetic@syss.edu.hk.',
    'synthetic@syss.edu.hк', 'synthetic@syss.edu.hk\u0000']) {
    const payload = claims(env, {email});
    const token = await jwt(payload);
    await rejects(() => validateMemberAccessJwt(token, env, {fetcher: jwks}));
    await rejects(() => createMemberSession(payload, env));
  }
});

Deno.test('member cookie contains no email and rejects tampering, expiry, epoch and audience drift', async () => {
  const env = environment();
  const created = await session(env);
  const payload = await validateMemberSession(created.token, env);
  assert(payload.mode === 'member' && /^member:[a-f0-9]{64}$/.test(payload.subject));
  assert(payload.v === 4 && payload.login.issuer === env.ACCESS_TEAM_DOMAIN && payload.login.subject === claims(env).sub);
  assert(payload.login.issuedAt === claims(env).iat);
  for (const iat of [undefined, -1, true, claims(env).iat+120]) {
    await rejects(() => createMemberSession(claims(env, {iat}), env));
  }
  const other = await createMemberSession(claims(env, {sub: 'a-different-verified-provider-subject'}), env);
  assert(other.payload.subject !== payload.subject && other.payload.login.mailbox === payload.login.mailbox);
  assert(!JSON.stringify(payload).includes('@'));
  assert(payload.exp === claims(env).exp);
  await rejects(() => validateMemberSession(created.token + 'x', env));
  await rejects(() => validateMemberSession(created.token, {...env, AUTH_EPOCH: 8}));
  await rejects(() => validateMemberSession(created.token, {...env, MEMBER_ACCESS_AUD: 'changed-aud'}));
  await rejects(() => validateMemberSession(created.token, env, {nowMillis: payload.exp * 1000}));
  await rejects(() => validateMemberSession(created.token, {...env, MEMBER_ACCESS_ENABLED: '0'}));
});

Deno.test('member gateway signs only a private principal and blocks admin, download and cross-origin paths', async () => {
  const env = environment(), created = await session(env), seen = [];
  env.ROSTER_ORIGIN = {fetch: async req => { seen.push(req); return new Response('private'); }};
  const headers = {Cookie: await fixtureSession(MEMBER_COOKIE, created.token) + '; unrelated=ok', 'X-Sing-Yin-Access-Mode': 'admin'};
  const result = await worker.fetch(request('/members', {headers}), env, {});
  assert(result.status === 200);
  const principal = decode(seen[0].headers.get('X-Sing-Yin-Origin-Principal'));
  assert(principal.mode === 'member' && principal.subject === created.payload.subject);
  assert(principal.v === 3 && principal.login.subject === created.payload.login.subject);
  assert(principal.login.issuedAt === created.payload.login.issuedAt);
  assert(!seen[0].headers.get('Cookie').includes(created.token));
  assert(!seen[0].headers.has('X-Sing-Yin-Access-Mode'));
  for (const path of ['/settings', '/rosters', '/api/admin/shares', '/_nicegui/api/resources/secret', '/members-evil']) {
    const denied = await worker.fetch(request(path, {headers}), env, {});
    assert([401, 403].includes(denied.status), path);
  }
  const cross = await worker.fetch(request('/members', {method: 'POST', headers: {...headers, Origin: 'https://evil.test'}}), env, {});
  assert(cross.status === 403 && seen.length === 1);
  const home = await worker.fetch(request('/', {headers}), env, {});
  const homeLocation = new URL(home.headers.get('Location'));
  assert(homeLocation.pathname === '/members' && homeLocation.search === '?start=1');
});

Deno.test('login establishes only member session after genuine-signature validation and strips caller fields', async () => {
  const env = environment(), token = await jwt(claims(env));
  const previousFetch = globalThis.fetch;
  globalThis.fetch = jwks;
  try {
    const result = await worker.fetch(request('/auth/member/verify', {headers: {
      'Cf-Access-Jwt-Assertion': token, 'X-Member-Id': 'forged', 'X-Member-Role': 'head'}}), env, {});
    assert(result.status === 303);
    assert(new URL(result.headers.get('Location')).pathname === '/members');
    assert(new URL(result.headers.get('Location')).search === '?start=1');
    const duties = await worker.fetch(request('/auth/member/verify?returnTo=%2Fmembers',
      {headers: {'Cf-Access-Jwt-Assertion': token}}), env, {});
    assert(duties.status === 303 && new URL(duties.headers.get('Location')).pathname === '/members');
    assert(new URL(duties.headers.get('Location')).search === '');
    const cookies = result.headers.getSetCookie();
    await issuedSession(result, MEMBER_COOKIE);
    assert(cookies.some(c => c.startsWith('__Host-SingYinAdminSession=;')));
    assert(result.headers.get('Cache-Control').includes('no-store'));
    const forged = await worker.fetch(request('/auth/member/verify?member_id=1', {headers: {'Cf-Access-Jwt-Assertion': token}}), env, {});
    assert(forged.status === 400);
    const admin = await worker.fetch(request('/auth/login', {headers: {'Cf-Access-Jwt-Assertion': token}}), env, {});
    assert(admin.status === 403);
  } finally { globalThis.fetch = previousFetch; }
});

Deno.test('school entry shows one sign-in and reserves administrator sign-in for the maintenance-only entry', async () => {
  const env = environment();
  for (const path of ['/', '/view', '/?guest=1']) {
    const html = await (await worker.fetch(request(path), env, {})).text();
    const entry = html.match(/<nav class="mobile-entry-actions"[^>]*>([\s\S]*?)<\/nav>/)?.[1];
    assert(entry && (entry.match(/href="\/auth\/member\/verify"/g) || []).length === 1, path);
    assert(!entry.includes('href="/auth/member"') && entry.indexOf('mobileMemberLogin') < entry.indexOf('mobileGuestEnter'));
    assert(!html.includes('mobileAdminLogin') && !html.includes('href="/auth/login"') && !entry.includes('secondary-access'), path);
  }
  const disabled = await (await worker.fetch(request('/'), {...env, MEMBER_ACCESS_ENABLED: '0'}, {})).text();
  assert(disabled.includes('mobileAdminLogin') && disabled.includes('href="/auth/login"') && !disabled.includes('mobileMemberLogin') && !disabled.includes('secondary-access'));
});

Deno.test('member login is default off, rate limited and has a truthful no-send recovery page', async () => {
  const env = environment();
  const entry = await worker.fetch(request('/auth/member'), env, {});
  const html = await entry.text();
  assert(html.includes('href="/auth/member/verify"') && html.includes('href="/auth/member/help"'));
  assert(!html.includes('@syss.edu.hk') && !html.includes('@singyin.edu.hk'));
  assert(html.includes('href="/"') && !html.includes('Website contact is not configured.'));
  const internal = {...env, SING_YIN_RELEASE_PROFILE: 'internal', SING_YIN_UNIFIED_GUEST: '0',
    SING_YIN_PUBLIC_ROSTER_VIEWER_ENABLED: '0'};
  for (const path of ['/', '/auth/member', '/auth/member/help']) {
    const page = await worker.fetch(request(path), internal, {});
    const body = await page.text();
    assert(page.status === 200 && !body.includes('href="/"'), path);
    assert(body.includes(path.endsWith('/help') ? 'href="/auth/member"' : 'href="/auth/member/verify"'), path);
  }
  const disabled = await worker.fetch(request('/auth/member'), {...env, MEMBER_ACCESS_ENABLED: '0'}, {});
  assert(disabled.status === 200 && (await disabled.text()).includes('尚未啟用'));
  env.MEMBER_AUTH_RATE_LIMITER = {limit: async () => ({success: false})};
  assert((await worker.fetch(request('/auth/member/verify'), env, {})).status === 429);
  delete env.MEMBER_AUTH_RATE_LIMITER;
  assert((await worker.fetch(request('/auth/member/verify'), env, {})).status === 503);
  const help = await worker.fetch(request('/auth/member/help'), env, {});
  assert(help.status === 200 && !(await help.text()).includes('驗證碼已寄出'));
});

Deno.test('a stale member view cannot sign out a later member session', async () => {
  const env = environment(), first = await session(env), second = await session(env), seen = [];
  env.ROSTER_ORIGIN = {fetch: async req => {seen.push(req); return new Response(null, {status: 204});}};
  const input = new TextEncoder().encode(['sy-view-v1', 'member', first.payload.sid].join('\x00'));
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', input));
  const scope = Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
  const logout = async created => worker.fetch(request('/auth/logout', {method: 'POST', headers: {
    Cookie: await fixtureSession(MEMBER_COOKIE, created.token), Origin: 'https://roster.example.test',
    Accept: 'application/json', 'X-Sing-Yin-View-Scope': scope,
  }}), env, {});
  const confirmation = await worker.fetch(request('/logout', {
    headers: {Cookie: await fixtureSession(MEMBER_COOKIE, first.token)},
  }), env, {});
  const html = await confirmation.text();
  assert(html.includes('data-view-scope="' + scope + '"') && !html.includes(first.payload.sid));
  const changed = await logout(second);
  assert(changed.status === 409 && !changed.headers.has('Set-Cookie') && seen.length === 0);
  const final = await logout(first);
  assert(final.status === 200 && seen.length === 1);
  const updates = final.headers.getSetCookie().map(value => value.split('=')[0]);
  const replacement = await fixtureSession(MEMBER_COOKIE, second.token);
  assert(updates.includes((await fixtureSession(MEMBER_COOKIE, first.token)).split('=')[0]));
  assert(replacement.split('; ').every(pair => !updates.includes(pair.split('=')[0])));
  assert(!seen[0].headers.has('X-Sing-Yin-View-Scope'));
  assert(decode(seen[0].headers.get('X-Sing-Yin-Origin-Principal')).sid === first.payload.sid);
});

Deno.test('member logout waits for origin revocation and preserves cookie on failure', async () => {
  const env = environment(), created = await session(env), seen = [];
  const headers = {Cookie: await fixtureSession(MEMBER_COOKIE, created.token), Origin: 'https://roster.example.test'};
  const legacy = await worker.fetch(request('/logout', {headers}), env, {});
  assert(legacy.status === 200 && !legacy.headers.has('Set-Cookie') && (await legacy.text()).includes('id="member-sign-out"'));
  env.ROSTER_ORIGIN = {fetch: async req => {seen.push(req); return new Response(null, {status: 503});}};
  const failed = await worker.fetch(request('/auth/logout', {method: 'POST', headers}), env, {});
  assert(failed.status === 503 && !failed.headers.has('Set-Cookie'));
  assert(new URL(seen[0].url).pathname === '/api/auth/session/revoke');
  assert(decode(seen[0].headers.get('X-Sing-Yin-Origin-Principal')).mode === 'member');
  env.ROSTER_ORIGIN.fetch = async () => new Response(null, {status: 204});
  const success = await worker.fetch(request('/auth/logout', {method: 'POST', headers}), env, {});
  assert(success.status === 303 && success.headers.getSetCookie().some(c => c.startsWith(MEMBER_COOKIE+'=;')));
  const jsonResult = await worker.fetch(request('/auth/logout', {method: 'POST', headers: {...headers, Accept: 'application/json'}}), env, {});
  assert(jsonResult.status === 200 && !jsonResult.headers.has('Location'));
  assert((await jsonResult.json()).authenticated === false);
});

Deno.test('member login revokes the prior admin session before changing cookies; failure is recoverable', async () => {
  const env = environment(), token = await jwt(claims(env));
  const admin = await createAdminSessionToken('operator@example.test', claims(env).exp, env);
  const headers = {'Cf-Access-Jwt-Assertion': token, Cookie: await fixtureSession('__Host-SingYinAdminSession',admin.token)};
  let calls = 0;
  env.ROSTER_ORIGIN = {fetch: async req => {calls++; assert(decode(req.headers.get('X-Sing-Yin-Origin-Principal')).mode === 'admin');
    return new Response(null, {status: 503});}};
  const previousFetch = globalThis.fetch;
  globalThis.fetch = jwks;
  try {
    const failed = await worker.fetch(request('/auth/member/verify', {headers}), env, {});
    assert(failed.status === 403 && !failed.headers.has('Set-Cookie') && calls === 1);
    env.ROSTER_ORIGIN.fetch = async () => new Response(null, {status: 204});
    const passed = await worker.fetch(request('/auth/member/verify', {headers}), env, {});
    assert(passed.status === 303);
  } finally { globalThis.fetch = previousFetch; }
});

Deno.test('stale member cookie never falls back to admin; disabled member access still permits sign-out', async () => {
  const env = environment(), member = await session(env);
  const admin = await createAdminSessionToken('operator@example.test', claims(env).exp, env);
  const Cookie = await fixtureSession(MEMBER_COOKIE,member.token+'broken')+'; '+
    (await fixtureSession('__Host-SingYinAdminSession',admin.token)).split(';')[0];
  let proxied = false;
  env.ROSTER_ORIGIN = {fetch: async () => {proxied = true; return new Response('admin');}};
  assert((await worker.fetch(request('/rosters', {headers: {Cookie}}), env, {})).status === 403);
  for (const page of ['exchanges', 'availability-collections']) {
    const path = '/members/' + page + '/11111111-1111-4111-8111-111111111111';
    const response = await worker.fetch(request(path, {headers: {Cookie}}), env, {});
    assert(response.status === 403);
    assert((await response.text()).includes('/auth/member/verify?returnTo=' + encodeURIComponent(path)));
    const query = await worker.fetch(request(path + '?returnTo=/members', {headers: {Cookie}}), env, {});
    assert(!(await query.text()).includes('?returnTo='));
  }
  assert(!proxied);
  const disabled = await worker.fetch(request('/auth/logout', {method: 'POST', headers: {
    Cookie: await fixtureSession(MEMBER_COOKIE,member.token), Origin: 'https://roster.example.test'}}), {...env, MEMBER_ACCESS_ENABLED: '0'}, {});
  assert(disabled.status === 303 && !proxied);
});
Deno.test('Member picture guides reach the signed origin for reading only', async () => {
  const env = environment(), member = await session(env), seen = [];
  const headers = {Cookie: await fixtureSession(MEMBER_COOKIE, member.token)};
  env.ROSTER_ORIGIN = {fetch: async req => {
    seen.push(req);
    return new Response(null, {headers: {'Content-Type': 'image/png'}});
  }};
  for (const [method, file] of [['GET', 'home-help-zh.png'], ['HEAD', 'availability-help-en.png']]) {
    const path = '/assets/help/' + file + '?v=0123456789abcdef';
    const response = await worker.fetch(request(path, {headers, method}), env, {});
    assert(response.status === 200, method + ' guide returned ' + response.status);
    const forwarded = seen.at(-1);
    assert(forwarded.method === method && new URL(forwarded.url).pathname === path.split('?')[0]);
    assert(decode(forwarded.headers.get('X-Sing-Yin-Origin-Principal')).mode === 'member');
  }
  for (const path of ['/assets/help/copy-clarifications.manifest.json', '/assets/help/nested/home-help-zh.png']) {
    assert((await worker.fetch(request(path, {headers}), env, {})).status === 403);
  }
  assert(!memberPathAllowed('/assets/help/home-help-zh.png', 'POST'));
  assert(seen.length === 2);
});

// The form's one public NiceGUI dependency is not a general library grant.
Deno.test('availability validator library is an exact read-only Member asset', () => {
  const asset='/_nicegui/3.17.1/libraries/94a880270ed7807c5a4d7b7ec78ecfeb/availability_form_validation.js';
  if (!memberPathAllowed(asset,'GET') || !memberPathAllowed(asset,'HEAD')) throw new Error('Required form dependency denied');
  for (const path of [asset.replace('validation','private'),asset+'/other',asset.replace(/\/libraries\/[0-9a-f]{32}\//,'/libraries/../')]) {
    if (memberPathAllowed(path,'GET')) throw new Error('Unrelated library admitted');
  }
  if (memberPathAllowed(asset,'POST')) throw new Error('Asset write admitted');
});

Deno.test('member revocation precedes residual admin cleanup, and failure cannot claim sign-out', async () => {
  const env = environment(), member = await session(env);
  const admin = await createAdminSessionToken('operator@example.test', claims(env).exp, env);
  const prior = await fixtureSession('__Host-SingYinAdminSession', admin.token);
  const selected = await fixtureSession(MEMBER_COOKIE, member.token);
  const headers = {Origin: 'https://roster.example.test', Accept: 'application/json',
    Cookie: prior.split(';')[0] + '; ' + selected};
  const calls = [];
  env.ROSTER_ORIGIN = {fetch(req) {
    calls.push(decode(req.headers.get('X-Sing-Yin-Origin-Principal')).mode);
    return new Response(null, {status: calls.length === 2 ? 503 : 204});
  }};
  const logout = () => worker.fetch(request('/auth/logout', {method: 'POST', headers}), env, {});
  const first = await logout();
  assert(first.status === 503 && !first.headers.has('Set-Cookie') && !first.headers.has('Location'));
  assert((await first.json()).authenticated !== false && calls.join() === 'member,admin');
  const retry = await logout();
  assert(retry.status === 200 && calls.join() === 'member,admin,member,admin');
  const receipt = await retry.json();
  assert(receipt.authenticated === false && receipt.redirect === '/auth/signed-out');
  for (const pair of [prior, selected]) {
    assert(retry.headers.getSetCookie().some(line => line.startsWith(pair.split('=')[0] + '=;') && line.includes('Max-Age=0;')));
  }
});
