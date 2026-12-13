"""Data-free sign-in presentation for the explicitly launched synthetic trial.

The existing provider owns challenges, signed sessions, revocation and CSRF.
Nothing in this module authenticates a school account or selects a live IdP.
"""
from html import escape
from base64 import b64encode
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=2)
def _mark(theme):
    # The unauthenticated page must not fetch a protected asset: an asset's
    # sign-in redirect would replace the form challenge in this same browser.
    path = Path(__file__).parent / 'assets/brand/service-weave' / f'service-weave-mark-{theme}-v1.png'
    return 'data:image/png;base64,' + b64encode(path.read_bytes()).decode('ascii')


_PURPOSES = {
    'head': ('排表、核對與發布', 'Prepare, review and publish rosters'),
    'member': ('查看當值、通知與申請', 'Duties, notifications and requests'),
    'member_counterpart': ('查看通知及回覆調更', 'View notifications and reply to requests'),
    'teacher': ('閱覽獲授權的已發布週表', 'Read authorized published rosters'),
    'system_administrator': ('管理身份、權限及政策', 'Identity, permissions and policy'),
    'operator': ('資料維護與原完整工具', 'Data maintenance and full operator tools'),
}


def trial_sign_in_document(roles, nonce=None, *, help=False, demo_enabled=False):
    """Render only the provider's server-owned role list and one current nonce."""
    if help:
        content = '''<section class="panel"><p class="eyebrow">SIGN-IN HELP · 登入協助</p>
<h1>先確認您正在使用哪個環境</h1>
<p>這是明確啟動的本機合成試用。選擇角色會建立有期限的簽署工作階段；切換前會撤銷原會話，重新登入不會恢復已被撤銷的閱表權。</p>
<ol><li>返回登入頁，選擇需要試用的角色。</li><li>若表單已過期，重新開啟登入頁取得新表單，不要重送舊操作。</li><li>若剛才提交結果不明，登入後先讀回原操作，避免重複提交。</li></ol>
<p>正式環境沿用信箱／既有身份提供者驗證，不在此收集密碼、寄送驗證碼或更改身份綁定。</p>
<a class="primary" href="/local">返回試用登入 · Back to sign-in</a></section>'''
    else:
        if not nonce:
            raise ValueError('A current provider challenge is required for the sign-in form.')
        cards = []
        for role, (label, _) in roles.items():
            purpose, english = _PURPOSES[role]
            cards.append(f'<button class="role" name="role" value="{escape(role, quote=True)}" '
                f'aria-label="{escape(label, quote=True)}" aria-describedby="role-purpose-{escape(role, quote=True)}">'
                f'<strong>{escape(label)}</strong><span id="role-purpose-{escape(role, quote=True)}">{purpose}</span><small lang="en">{english}</small>'
                '<span class="arrow" aria-hidden="true">↗</span></button>')
        content = '''<section class="panel"><p class="eyebrow">YOUR OPERATIONS DESK · 校務操作桌</p>
<h1>選擇角色，開始試用</h1><p class="intro">在同一個網站，完成排表、發布與收通知的完整旅程。</p>
<p class="trial-label">本機合成試用 · Local synthetic trial</p>
<p>所有姓名、帳戶及當值均屬測試資料。沒有學校帳戶、對外寄送或公開服務。</p>'''
        content += '<form method="post" action="/local/login"><input type="hidden" name="csrf" value="' + escape(nonce, quote=True) + '"><div class="roles">' + ''.join(cards) + '</div></form>'
        content += '<p class="footnote">切換角色前會撤銷原工作階段。權限仍按目前授權核對，不會因選擇角色而恢復。</p><a href="/auth/member/help">登入協助 · Sign-in help</a>'
        if demo_enabled:
            content += '<p><a href="/demo">演示模式 <span lang="en">· Demo mode</span></a>（登入後開啟）</p>'
        content += '</section>'
    document = '''<!doctype html><html lang="zh-Hant-HK"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="same-origin">
<meta name="robots" content="noindex,nofollow"><meta name="color-scheme" content="light dark">
<link rel="icon" href="/favicon.ico"><title>服事經緯 · 登入 Service Weave</title>
<style>
:root{color-scheme:light dark;--ground:#f3f5f4;--surface:#fff;--ink:#243b45;--muted:#566b74;--line:#d5dfe2;--action:#28596b;--tint:#e9f1f3}
*{box-sizing:border-box}body{margin:0;background:var(--ground);color:var(--ink);font:16px/1.75 system-ui,-apple-system,"Noto Sans TC",sans-serif}
a{color:var(--action);text-underline-offset:4px}a:focus-visible,button:focus-visible{outline:3px solid var(--action);outline-offset:4px}
.shell{max-width:1120px;margin:auto;padding:clamp(24px,6vw,72px)}.brand{display:flex;align-items:center;gap:14px;margin-bottom:40px}.brand img{width:44px;height:52px;object-fit:contain}.brand strong{font-size:21px;letter-spacing:.06em}.brand small{display:block;color:var(--muted);font-size:13px}
.panel{padding:clamp(24px,4vw,48px);border:1px solid var(--line);border-radius:24px;background:var(--surface)}.eyebrow{color:var(--muted);font-size:12px;font-weight:650;letter-spacing:.1em}h1{font-size:clamp(26px,4vw,38px);line-height:1.35;margin:8px 0 16px;letter-spacing:-.02em}p{max-width:70ch}.intro{font-size:18px}.trial-label{display:inline-block;font-size:13px;border-radius:6px;padding:4px 10px;background:var(--tint);color:var(--action)}
.roles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:28px 0}.role{position:relative;text-align:left;border:1px solid var(--line);background:var(--surface);border-radius:12px;padding:20px 40px 20px 20px;color:var(--ink);font:inherit;cursor:pointer;min-height:120px}.role:hover{background:var(--tint);border-color:var(--action)}.role strong,.role span,.role small{display:block}.role strong{font-size:17px}.role small,.footnote{color:var(--muted);font-size:13px}.arrow{position:absolute;top:20px;right:18px;color:var(--action)}.primary{display:inline-flex;align-items:center;min-height:44px;padding:8px 16px;background:var(--action);color:var(--surface);border-radius:8px;text-decoration:none}
@media(prefers-color-scheme:dark){:root{--ground:#121d23;--surface:#1b2a32;--ink:#e1ebee;--muted:#b2c2c9;--line:#40545f;--action:#a7d5e4;--tint:#243d49}.brand img{content:url('MARK_DARK')}}
@media(max-width:600px){.roles{grid-template-columns:1fr}.brand{margin-bottom:24px}.shell{padding:20px}.panel{padding:24px 20px;border-radius:16px}.role{min-height:108px}}
</style></head><body><main class="shell"><header class="brand"><img src="MARK_LIGHT" alt="服事經緯軟件標誌"><div><strong>服事經緯</strong><small>Service Weave · Sing Yin Study Prefects</small></div></header>''' + content + '</main></body></html>'
    return document.replace('MARK_LIGHT', _mark('light')).replace('MARK_DARK', _mark('dark'))
