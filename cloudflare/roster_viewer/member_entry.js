import {STUDENT_DOMAIN, STAFF_DOMAIN} from './member_session.js';

// Public explanation only: no mailbox entry, account lookup, OTP, or enrolment.
// Narrower than the member route allowlist: no query, credentials or privileged path.
export function safeMemberReturn(value) {
  return typeof value === 'string' && /^(?:\/members|\/members\/(?:exchanges|availability-collections)(?:\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?)$/.test(value) ? value : null;
}

export function memberEntryHtml({enabled = false, help = false, failed = false, logout = false, returnTo = '/members'} = {}) {
  const suffix = '?returnTo=' + encodeURIComponent(safeMemberReturn(returnTo) || '/members');
  const title = logout ? '確認登出 · Confirm sign-out' : help ? '成員登入協助 · Member sign-in help' : '成員登入 · Member sign-in';
  const message = failed
    ? '<p role="alert">未能驗證學校電郵。請重新登入。</p><p lang="en">We couldn’t verify your school email. Please sign in again.</p>'
    : !enabled && !help && !logout
      ? '<p role="status">成員登入尚未啟用。</p><p lang="en">Member sign-in is not yet available.</p>'
      : '';
  const [zh, en] = title.split(' · ');
  return `<!doctype html>
<html lang="zh-Hant-HK"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow,noarchive,nosnippet">
<meta name="referrer" content="no-referrer"><meta name="color-scheme" content="light dark">
<title>${title}</title><link rel="icon" href="/favicon.png"><link rel="stylesheet" href="/viewer.css">
<script src="/theme-bootstrap.js"></script>${logout ? '<script src="/member-sign-out.js" defer></script>' : ''}</head>
<body class="member-entry"><main class="member-gate">
<header><img src="/favicon.png" alt="" width="42" height="42"><strong>服事經緯 <span lang="en">Service Weave</span></strong></header>
<h1>${zh} <span lang="en">${en}</span></h1>
${message ? `<div class="member-status">${message}</div>` : ''}
${logout ? `<p>登出後，已開啟的頁面也會登出。</p>
<p lang="en">This will sign you out of all open tabs on this browser.</p>
<button id="member-sign-out" class="member-primary" type="button">確認登出 <span lang="en">Sign out</span></button>
<p id="member-sign-out-status" role="status" aria-live="polite"></p>`
: help ? `<p>收不到驗證碼？請核對學校電郵地址，並查看垃圾郵件。</p>
<p lang="en">No code? Check your school email address and your spam folder.</p>
<p>已驗證但未能登入？請聯絡網站管理員核對帳戶。</p>
<p lang="en">If you still can’t sign in after verification, ask the website operator to check your account.</p>
<a class="member-primary" href="/auth/member${suffix}">返回成員登入 <span lang="en">Member sign-in</span></a>`
: enabled ? `<p>請使用已登記的學校電郵。</p>
<p lang="en">Use your registered school email address.</p>
<dl>
<dt>學生 <span lang="en">Students</span></dt><dd>@${STUDENT_DOMAIN}</dd>
<dt>教職員 <span lang="en">Staff</span></dt><dd>@${STAFF_DOMAIN}</dd>
</dl>
<a class="member-primary" href="/auth/member/verify${suffix}">驗證學校電郵 <span lang="en">Verify email</span></a>` : ''}
<nav aria-label="登入選項">
${help ? '' : `<a href="/auth/member/help${suffix}">登入協助 <span lang="en">Sign-in help</span></a>`}
<a href="/">返回入口 <span lang="en">Back to home</span></a>
</nav></main></body></html>`;
}

export const MEMBER_SIGN_OUT_JS = `document.getElementById('member-sign-out')?.addEventListener('click', async event => {
  const button = event.currentTarget;
  const status = document.getElementById('member-sign-out-status');
  if (button.disabled) return;
  button.disabled = true;
  status.textContent = '正在安全登出 · Signing out';
  try {
    const result = await fetch('/auth/logout', {method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: {'Accept': 'application/json'}});
    if (!result.ok) throw new Error('sign-out incomplete');
    window.location.replace('/');
  } catch {
    status.textContent = '尚未完成登出，請重試。 · Sign-out did not complete. Please retry.';
    button.disabled = false;
    button.focus();
  }
});`;
