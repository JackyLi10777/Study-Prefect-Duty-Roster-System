// Public explanation only: no mailbox entry, account lookup, OTP, or enrolment.
// Narrower than the member route allowlist: no query, credentials or privileged path.
export function safeMemberReturn(value) {
  return typeof value === 'string' && /^(?:\/members|\/members\/(?:exchanges|availability-collections)(?:\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?)$/.test(value) ? value : null;
}

export function memberEntryHtml({enabled = false, help = false, failed = false, logout = false, returnTo = '/members'} = {}) {
  const suffix = '?returnTo=' + encodeURIComponent(safeMemberReturn(returnTo) || '/members');
  const title = logout ? '確認登出 · Confirm sign-out' : help ? '成員登入協助 · Member sign-in help' : '成員登入 · Member sign-in';
  const message = failed
    ? '<p role="alert">未能完成身份驗證，尚未建立新的成員登入。請重新開始。</p><p lang="en">Verification did not complete. No new member session was created. Start again.</p>'
    : !enabled && !help && !logout
      ? '<p role="status">成員入口尚未啟用；管理員與訪客入口不受影響。</p><p lang="en">Member access is not enabled. Administrator and guest access is unchanged.</p>'
      : '';
  return `<!doctype html>
<html lang="zh-Hant-HK"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow,noarchive,nosnippet">
<meta name="referrer" content="no-referrer"><meta name="color-scheme" content="light dark">
<title>${title}</title><link rel="icon" href="/favicon.png"><link rel="stylesheet" href="/viewer.css">
<script src="/theme-bootstrap.js"></script>${logout ? '<script src="/member-sign-out.js" defer></script>' : ''}</head><body>
<main class="page-shell"><section class="state-card">
<p>服事經緯 · Service Weave</p><h1>${title}</h1>${message}
${logout ? '<p>登出會使這次網站會話失效，包括已開啟的操作頁面。</p><p lang="en">Signing out invalidates this website session, including already-open work pages.</p><button id="member-sign-out" class="admin-login" type="button">確認登出 · Sign out</button><p id="member-sign-out-status" role="status" aria-live="polite"></p>'
: help ? `<p>收不到驗證碼？請核對自行輸入的信箱並查看垃圾郵件；本網站不會顯示信箱是否在授權名冊中，也不會在此代寄驗證碼。</p>
<p lang="en">No code? Check the address you entered and your spam folder. This site does not disclose directory membership or send codes from this page.</p>
<p>已驗證仍無法使用？請聯絡受信任的管理人員核對。更換信箱、復原帳戶與權限變更不會在此自動完成。</p>
<p lang="en">Verified but cannot continue? Contact the trusted operator. Email rebinding, account recovery and role changes are not automatic.</p>`
: `<p>先驗證你的 @syss.edu.hk 學校信箱，再由主站核對身份綁定及所屬團隊資格。相符者可啟用自己的成員帳戶。</p>
<p lang="en">Verify your @syss.edu.hk school mailbox. The workbench checks the explicit identity binding and TeamMembership before an eligible member can activate their account.</p>
<p>可查看自己的當值與相關申請；有效隊籍亦可查看獲授權的本隊常規週表。登入成功不代表取得管理員或 Head 權限。</p>
<p lang="en">View your own duties and participating requests. Current membership also permits the authorized team's Regular roster. Signing in does not grant administrator or Head authority.</p>`}
<div class="guest-actions">
${enabled && !help && !logout ? `<a class="admin-login" href="/auth/member/verify${suffix}">繼續至信箱驗證 <span lang="en">· Verify mailbox</span></a>` : ''}
${help ? `<a class="admin-login" href="/auth/member${suffix}">返回成員登入 <span lang="en">· Member sign-in</span></a>`
: `<a class="admin-login" href="/auth/member/help${suffix}">登入協助 <span lang="en">· Sign-in help</span></a>`}
<a class="admin-login" href="/">返回入口 <span lang="en">· Back to entrance</span></a>
</div></section></main></body></html>`;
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
