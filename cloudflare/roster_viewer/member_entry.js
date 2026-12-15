// Public explanation only: no mailbox entry, account lookup, OTP, or enrolment.
// A published roster ID selects a week. The origin checks access after sign-in.
export function safeMemberReturn(value) {
  if (typeof value !== 'string') return null;
  if (/^\/members\?publication=ROSTER-[0-9a-f]{32}$/.test(value)) return value;
  return /^(?:\/members|\/members\/(?:exchanges|availability-collections)(?:\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?)$/.test(value) ? value : null;
}

function memberPage(title, content, logout = false) {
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
${content}</main></body></html>`;
}

export function memberExitHtml(cancelled) {
  if (cancelled) {
    return memberPage('已取消登出 · Sign-out cancelled',
      '<p>請返回原本的分頁繼續。</p><p lang="en">Return to the tab you were using to continue.</p>');
  }
  return memberPage('此頁已關閉 · You can close this tab', `
<p>若使用共用電腦，請登出學校帳戶並關閉所有瀏覽器視窗。</p>
<p lang="en">On a shared computer, sign out of your school account and close all browser windows.</p>
<nav><a href="/logout">登出 Cloudflare Access <span lang="en">Sign out of Cloudflare Access</span></a></nav>`);
}

export function memberEntryHtml({enabled = false, help = false, failed = false, logout = false, signOutScope, homeIsSignIn = false, returnTo = null} = {}) {
  const destination = safeMemberReturn(returnTo);
  const suffix = destination ? '?returnTo=' + encodeURIComponent(destination) : '';
  const title = logout ? '確認登出 · Confirm sign-out' : help ? '成員登入協助 · Member sign-in help' : '成員登入 · Member sign-in';
  const message = failed
    ? '<p role="alert">未能驗證學校電郵。請重新登入。</p><p lang="en">We couldn’t verify your school email. Please sign in again.</p>'
    : !enabled && !help && !logout
      ? '<p role="status">成員登入尚未啟用。</p><p lang="en">Member sign-in is not yet available.</p>'
      : '';
  const links = [];
  if (!help && !logout) links.push(`<a href="/auth/member/help${suffix}">登入協助 <span lang="en">Sign-in help</span></a>`);
  if (logout) links.push('<a id="cancel-sign-out" href="/auth/sign-out-cancelled">取消 <span lang="en">Cancel</span></a>');
  else if (!homeIsSignIn) links.push('<a href="/">返回入口 <span lang="en">Back to home</span></a>');
  return memberPage(title, `${message ? `<div class="member-status">${message}</div>` : ''}
${logout ? `<p id="member-sign-out-status" role="status" aria-live="polite" tabindex="-1">同一帳戶在此瀏覽器開啟的分頁也會登出。
<span lang="en">This signs you out of Service Weave in all tabs of this browser.</span></p>
<button id="member-sign-out" data-view-scope="${signOutScope}" class="member-primary" type="button">確認登出 <span lang="en">Sign out</span></button>`
: help ? `<p>收不到驗證碼？請確認已使用登記的學校電郵，並查看垃圾郵件。</p>
<p lang="en">No code? Check your registered school email and spam folder.</p>
<p>驗證後仍未能登入？請聯絡網站管理員。</p>
<p lang="en">Still unable to sign in? Contact the website operator.</p>
<a class="member-primary" href="/auth/member${suffix}">返回成員登入 <span lang="en">Member sign-in</span></a>`
: enabled ? `<a class="member-primary" href="/auth/member/verify${suffix}">驗證學校電郵 <span lang="en">Verify email</span></a>` : ''}
${links.length ? `<nav aria-label="登入選項">${links.join('')}</nav>` : ''}`, logout);
}

export const MEMBER_SIGN_OUT_JS = `document.getElementById('member-sign-out')?.addEventListener('click', async event => {
  const button = event.currentTarget;
  const status = document.getElementById('member-sign-out-status');
  if (button.disabled) return;
  button.disabled = true;
  document.getElementById('cancel-sign-out')?.remove();
  function label(element, zh, en) {
    const english = document.createElement('span');
    english.lang = 'en';
    english.textContent = en;
    element.replaceChildren(zh + ' ', english);
  }
  label(status, '正在登出…', 'Signing out…');
  try {
    const result = await fetch('/auth/logout', {method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: {
      'Accept': 'application/json', 'X-Sing-Yin-View-Scope': button.dataset.viewScope,
    }});
    if (result.status === 409) {
      button.hidden = true;
      label(document.querySelector('h1'), '登出已停止', 'Sign-out stopped');
      label(status, '登入狀態已變更，請關閉此頁。', 'Your sign-in has changed. Close this tab.');
      status.focus();
      return;
    }
    if (!result.ok || (await result.json())?.authenticated !== false) throw new Error('sign-out incomplete');
    window.location.replace('/auth/signed-out');
  } catch {
    label(status, '登出尚未完成。請先重試，才交出這部裝置。', 'Sign-out is incomplete. Please retry before sharing this device.');
    label(button, '重試登出', 'Retry sign-out');
    button.disabled = false;
    button.focus();
  }
});`;
