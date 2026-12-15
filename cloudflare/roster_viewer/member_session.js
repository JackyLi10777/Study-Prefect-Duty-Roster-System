// A separate cookie/key/purpose for verified members. No directory or role data
// lives at the edge; the origin rechecks the authorized binding on every action.
export const MEMBER_COOKIE = '__Host-SingYinMemberSession';
const STUDENT_DOMAIN = 'syss.edu.hk';
const STAFF_DOMAIN = 'singyin.edu.hk';
const MAX_AGE = 8 * 60 * 60;
const encoder = new TextEncoder();
export class MemberAccessError extends Error {
  constructor(reason = 'member_session_invalid') { super(reason); this.reason = reason; }
}

export function memberConfiguration(env) {
  if (env.MEMBER_ACCESS_ENABLED !== '1') throw new MemberAccessError('member_access_disabled');
  const audience = env.MEMBER_ACCESS_AUD;
  if (typeof audience !== 'string' || !audience
      || audience.length > 512 || /\s/.test(audience) || audience === env.ACCESS_AUD) {
    throw new MemberAccessError('member_access_configuration');
  }
  return {audience};
}

export function normalizeMemberEmail(value) {
  if (typeof value !== 'string' || value.trim().length > 254 || /[^\x00-\x7f]/.test(value)
      || !/^[^@\s\x00-\x1f]+@[^@\s\x00-\x1f]+\.[^@\s\x00-\x1f]+$/.test(value.trim())) {
    throw new MemberAccessError('member_email_invalid');
  }
  return value.trim().toLowerCase();
}

// Member admission is separate from shared mailbox identity normalization.
// A verified school mailbox still needs an explicit Origin binding/membership.
export function normalizeSchoolMemberEmail(value) {
  const email = normalizeMemberEmail(value);
  const domain = email.split('@')[1];
  if (domain !== STUDENT_DOMAIN && domain !== STAFF_DOMAIN) throw new MemberAccessError('member_email_domain');
  return email;
}
function epoch(env) {
  const value = String(env.AUTH_EPOCH ?? 1);
  if (!/^[1-9][0-9]{0,9}$/.test(value) || Number(value) > 2147483647) {
    throw new MemberAccessError('auth_epoch_configuration');
  }
  return Number(value);
}
async function key(env, usage) {
  const value = env.MEMBER_SESSION_SECRET;
  const simple = typeof value === 'string' ? value.toLowerCase().replace(/[^a-z0-9]/g, '') : '';
  if (typeof value !== 'string' || value !== value.trim() || value.length < 32 || value.length > 512
      || new Set(simple).size < 2 || /^(changeme|example|examplesecret|managedsecret|notarealsecret|placeholder|yoursecret|yoursecrethere)+$/.test(simple)
      || [env.ADMIN_SESSION_SECRET, env.GUEST_SESSION_SECRET, env.ORIGIN_PRINCIPAL_SECRET].includes(value)) {
    throw new MemberAccessError('member_session_secret_configuration');
  }
  return crypto.subtle.importKey('raw', encoder.encode(value), {name: 'HMAC', hash: 'SHA-256'}, false, usage);
}
function encode(value) { return btoa(String.fromCharCode(...value)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, ''); }
function decode(value) {
  if (!value || !/^[A-Za-z0-9_-]+$/.test(value)) throw new MemberAccessError();
  try { return Uint8Array.from(atob(value.replaceAll('-', '+').replaceAll('_', '/')), c => c.charCodeAt(0)); }
  catch { throw new MemberAccessError(); }
}

// Call only after the Access JWT has passed issuer/audience/signature verification.
export async function createMemberSession(verifiedClaims, env, options = {}) {
  const {audience} = memberConfiguration(env);
  const now = Math.floor((options.nowMillis ?? Date.now()) / 1000);
  const email = normalizeSchoolMemberEmail(verifiedClaims.email);
  const hashed = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(email)));
  if (typeof verifiedClaims.iss !== 'string' || !verifiedClaims.iss || verifiedClaims.iss.length > 320
      || typeof verifiedClaims.sub !== 'string' || !verifiedClaims.sub || verifiedClaims.sub.length > 320) throw new MemberAccessError();
  const identityHash = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(JSON.stringify([verifiedClaims.iss, verifiedClaims.sub]))));
  const exp = Math.min(now + MAX_AGE, verifiedClaims.exp);
  if (!Number.isSafeInteger(now) || !Number.isSafeInteger(exp) || exp <= now
      || !Number.isSafeInteger(verifiedClaims.iat) || verifiedClaims.iat < 0 || verifiedClaims.iat > now + 60
      || verifiedClaims.iat >= verifiedClaims.exp) throw new MemberAccessError();
  const payload = {v: 4, mode: 'member', aud: audience, iss: env.ACCESS_TEAM_DOMAIN,
    subject: 'member:' + Array.from(identityHash, b => b.toString(16).padStart(2, '0')).join(''),
    login: {issuer: verifiedClaims.iss, subject: verifiedClaims.sub, issuedAt: verifiedClaims.iat,
      mailbox: 'member:' + Array.from(hashed, b => b.toString(16).padStart(2, '0')).join('')},
    sid: encode(crypto.getRandomValues(new Uint8Array(16))), iat: now, exp, epoch: epoch(env)};
  if (['light', 'dark'].includes(options.themeHandoff)) payload.theme = options.themeHandoff;
  const data = encode(encoder.encode(JSON.stringify(payload)));
  const signature = new Uint8Array(await crypto.subtle.sign('HMAC', await key(env, ['sign']), encoder.encode(data)));
  return {token: `${data}.${encode(signature)}`, payload};
}

export async function validateMemberSession(token, env, options = {}) {
  const {audience} = memberConfiguration(env);
  if (typeof token !== 'string' || token.length > 2048) throw new MemberAccessError();
  const parts = token.split('.');
  if (parts.length !== 2) throw new MemberAccessError();
  const bytes = decode(parts[0]), signature = decode(parts[1]);
  if (bytes.length > 1024 || signature.length !== 32 || !await crypto.subtle.verify('HMAC',
      await key(env, ['verify']), signature, encoder.encode(parts[0]))) throw new MemberAccessError();
  let payload;
  try { payload = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes)); }
  catch { throw new MemberAccessError(); }
  const shape = payload && typeof payload === 'object' ? Object.keys(payload).sort().join(',') : '';
  const now = Math.floor((options.nowMillis ?? Date.now()) / 1000);
  if (!['aud,epoch,exp,iat,iss,login,mode,sid,subject,v', 'aud,epoch,exp,iat,iss,login,mode,sid,subject,theme,v'].includes(shape)
      || payload.v !== 4 || payload.mode !== 'member' || payload.aud !== audience || payload.iss !== env.ACCESS_TEAM_DOMAIN
      || typeof payload.subject !== 'string' || !/^member:[a-f0-9]{64}$/.test(payload.subject)
      || typeof payload.sid !== 'string' || !/^[A-Za-z0-9_-]{22}$/.test(payload.sid)
      || !Number.isSafeInteger(payload.iat) || !Number.isSafeInteger(payload.exp)
      || payload.iat > now + 60 || payload.exp <= now || payload.exp <= payload.iat || payload.exp - payload.iat > MAX_AGE
      || payload.epoch !== epoch(env) || (payload.theme !== undefined && !['light', 'dark'].includes(payload.theme))) {
    throw new MemberAccessError();
  }
  if (!payload.login || Object.keys(payload.login).sort().join(',') !== 'issuedAt,issuer,mailbox,subject'
      || !Number.isSafeInteger(payload.login.issuedAt) || payload.login.issuedAt < 0 || payload.login.issuedAt > payload.iat + 60
      || typeof payload.login.issuer !== 'string' || !payload.login.issuer || payload.login.issuer.length > 320
      || typeof payload.login.subject !== 'string' || !payload.login.subject || payload.login.subject.length > 320
      || !/^member:[a-f0-9]{64}$/.test(payload.login.mailbox)) throw new MemberAccessError();
  const identityHash = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(JSON.stringify([payload.login.issuer, payload.login.subject]))));
  if (payload.subject !== 'member:' + Array.from(identityHash, b => b.toString(16).padStart(2, '0')).join('')) throw new MemberAccessError();
  return payload;
}

export function memberCookie(token, expiresAt) {
  const maxAge = Math.max(0, Math.min(MAX_AGE, expiresAt - Math.floor(Date.now() / 1000)));
  return `${MEMBER_COOKIE}=${encodeURIComponent(token)}; Max-Age=${maxAge}; Expires=${new Date(expiresAt * 1000).toUTCString()}; Path=/; HttpOnly; Secure; SameSite=Lax`;
}
export function clearMemberCookie() { return memberCookie('', 0); }

export function memberPathAllowed(path, method) {
  if (path === '/members' || path.startsWith('/members/')) return true;
  // The origin rechecks the stored ticket's current Head, session and source.
  // This transport exception grants no general export or administrative role.
  if (method === 'GET' && /^\/api\/generated-download\/[A-Za-z0-9_-]{32,96}$/.test(path)) return true;
  // Transport is still bound to the origin's page context and checked callbacks.
  if (path === '/_nicegui_ws/socket.io/' || path === '/_nicegui_ws/socket.io') return true;
  if (!['GET', 'HEAD'].includes(method)) return false;
  return path === '/assets/runtime/music/sing-yin-music-controller.js'
    || /^\/_nicegui\/[^/]+\/libraries\/[a-f0-9]{32}\/availability_form_validation\.js$/.test(path)
    || /^\/_nicegui\/[^/]+\/(static|components)\//.test(path)
    || /^\/assets\/help\/[a-z0-9]+(?:-[a-z0-9]+)*-(?:zh|en)\.png$/.test(path)
    || /^\/assets\/(brand|workflow|atmosphere|fonts|css|materials|motion|vendor)\//.test(path);
}
