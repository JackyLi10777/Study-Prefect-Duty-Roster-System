"""Data-free sign-in guidance and the local trial's role chooser.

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
    path = Path(__file__).parent / 'assets/brand/service-weave' / f'service-weave-navigation-{theme}-256-v1.png'
    return 'data:image/png;base64,' + b64encode(path.read_bytes()).decode('ascii')


_PURPOSES = {
    'head': ('編排、核對和發布更表', 'Prepare and publish the roster'),
    'member': ('查看當值及申請調更', 'Check duties and request a change'),
    'member_counterpart': ('從通知回覆調更邀請', 'Reply to a request in Notifications'),
    'teacher': ('查閱獲授權的已發布更表', 'View published rosters'),
    'system_administrator': ('管理帳戶和權限', 'Manage accounts and access'),
    'operator': ('維護資料和備份', 'Maintain data and backups'),
}


def trial_sign_in_document(roles, nonce=None, *, help=False, demo_enabled=False, signed_out=False):
    """Only the role chooser carries a current challenge and a sign-in form."""
    if signed_out:
        title = '離開帳戶'
        content = '''<section class="note"><h1>可以關閉此分頁</h1>
<p>如要使用另一個帳戶，請返回登入頁。</p>
<p lang="en">You can close this tab or go back to sign in with another account.</p>
<a class="primary" href="/local">返回登入頁 <span lang="en">Back to sign-in</span></a></section>'''
    elif help:
        title = '登入協助'
        content = '''<section class="note"><h1>登入協助 <span lang="en">Sign-in help</span></h1>
<p>試用時直接選擇角色，毋須輸入校內電郵或密碼。</p>
<p lang="en">Choose a role to try the site. No school email or password is needed.</p>
<h2>表格已過期？</h2><p>返回登入頁，重新選擇角色。已撤銷的權限須另行申請。</p>
<p lang="en">If the form has expired, choose a role again. Revoked access must be granted again.</p>
<h2>不確定剛才有沒有提交？</h2><p>登入後先查閱原有紀錄，避免重複提交。</p>
<p lang="en">If you are unsure whether a submission went through, check the record before trying again.</p>
<a class="primary" href="/local">返回登入頁 <span lang="en">Back to sign-in</span></a></section>'''
    else:
        if not nonce:
            raise ValueError('A current provider challenge is required for the sign-in form.')
        title = '選擇試用角色'
        choices = []
        for role, (label, _) in roles.items():
            purpose, english = _PURPOSES[role]
            key = escape(role, quote=True)
            choices.append(
                f'<button class="role" name="role" value="{key}" aria-describedby="role-purpose-{key}" '
                f'aria-label="{escape(label, quote=True)}"><strong>{escape(label)}</strong>'
                f'<span id="role-purpose-{key}">{purpose}<small lang="en">{english}</small></span>'
                '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m8 5 7 7-7 7"/></svg></button>')
        content = '''<section class="chooser"><div class="intro"><h1>選擇試用角色<span lang="en">Choose a role</span></h1>
<p>請只用模擬資料。切換角色會登出目前的帳戶。</p>
<p lang="en">Use fictional details only. Switching roles signs you out of your current account.</p></div>'''
        content += ('<form method="post" action="/local/login"><input type="hidden" name="csrf" value="'
                    + escape(nonce, quote=True) + '">' + ''.join(choices) + '</form>')
        content += '<nav><a href="/auth/member/help">登入協助 <span lang="en">Sign-in help</span></a>'
        if demo_enabled:
            content += '<a href="/demo">開啟演示模式 <span lang="en">Open demo mode</span></a>'
        content += '</nav></section>'

    return _access_document(title, content, '<div>本機試用<small lang="en">Local trial</small></div>')


def sign_in_required_document() -> str:
    return _access_document("請先登入", '''<section class="note">
<h1>請先登入 <span lang="en">Sign in required</span></h1>
<p>請從學校提供的連結登入，再開啟此頁。</p>
<p lang="en">Use your school’s sign-in link, then return to this page.</p>
</section>''', "")


def _access_document(title: str, content: str, context: str) -> str:
    document = '''<!doctype html><html lang="zh-Hant-HK"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="same-origin">
<meta name="robots" content="noindex,nofollow"><meta name="color-scheme" content="light dark">
<link rel="icon" href="/favicon.ico"><title>''' + title + ''' · 服事經緯 Service Weave</title>
<style>
:root{color-scheme:light dark;--paper:#fff;--ink:#1d3140;--muted:#4c6372;--line:#d6e0e4;--action:#285d76;--tint:#edf5f6}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:var(--paper);font:1rem/1.6 "Source Sans 3","Segoe UI","Noto Sans HK","PingFang HK","Microsoft JhengHei",system-ui,sans-serif;overflow-wrap:anywhere}
main{width:min(100%,67rem);padding:clamp(1rem,4vw,3rem);margin:auto}
header,.brand,.primary,nav,nav a{display:flex;align-items:center;gap:.65rem}
header{justify-content:space-between;padding-bottom:1rem;border-bottom:1px solid var(--line);gap:.75rem}
.brand img{width:2.65rem;height:2.65rem;object-fit:contain}
.brand strong{font-family:"Noto Serif HK","Songti TC",PMingLiU,serif;font-size:1.3rem;letter-spacing:.08em}
.brand span,header small,.role small{display:block;color:var(--muted);font-size:.9rem;line-height:1.45}
header>div:last-child{text-align:right}
h1,h2,p{margin:0;text-wrap:pretty}
h1{font-family:"Noto Serif HK","Songti TC",PMingLiU,serif;font-size:clamp(1.75rem,3vw,2.15rem);line-height:1.4;letter-spacing:.035em}
h2{font-size:1.08rem;margin:1.65rem 0 .36rem}
h1 span{display:block;font:500 1.14rem/1.45 "Source Sans 3","Segoe UI",sans-serif;letter-spacing:0;color:var(--action)}
p[lang=en]{margin-top:.35rem;color:var(--muted);font-size:.95rem;line-height:1.5}
.chooser{display:grid;grid-template-columns:minmax(14rem,30%) minmax(0,1fr);grid-template-rows:max-content 1fr;gap:1.25rem clamp(2rem,6vw,5rem);margin:clamp(2.5rem,8vh,5.4rem) 0}
.intro p:first-of-type,.note p:first-of-type{margin-top:1.6rem}
form{min-width:0;grid-row:span 2}
.role{border:0;border-bottom:1px solid var(--line);width:100%;font:inherit;color:inherit;background:transparent;padding:1.04rem .68rem;cursor:pointer;display:grid;grid-template-columns:minmax(0,42fr) minmax(0,58fr) 1.1rem;text-align:start;align-items:center;gap:.9rem}
.role:first-of-type{border-top:1px solid var(--line)}
.role strong{font-size:1.075rem;line-height:1.4;font-weight:650}
.role svg{width:1.1rem;height:1.1rem;color:var(--action)}
.role small{margin-top:.15rem}
a{color:var(--action);min-height:44px;text-underline-offset:.22em;text-decoration-thickness:1px}
nav{flex-direction:column;align-items:flex-start;align-self:start;gap:.15rem}
nav a{column-gap:.5rem;flex-wrap:wrap;row-gap:0}
nav span{font-size:.93rem}
.primary{margin-top:2rem;display:inline-flex;flex-wrap:wrap;padding:.6rem 1rem;border-radius:.58rem;background:var(--action);color:var(--paper);text-decoration:none}
.note{max-width:36rem;margin:clamp(2rem,9vh,7rem) auto}
a:focus-visible,button:focus-visible{outline:3px solid var(--action);outline-offset:3px;position:relative;z-index:1}
.role:focus-visible,.role:active{background:var(--tint)}
@media(hover:hover){.role:hover{background:var(--tint)}a:hover{text-decoration-thickness:2px}.primary:hover{text-decoration:underline}}
@media(prefers-color-scheme:dark){:root{--paper:#101a20;--ink:#edf3f6;--muted:#b5c7d0;--line:#364952;--action:#a4d6e6;--tint:#1f3540}.brand img{content:url('MARK_DARK')}}
@media(max-width:55rem){
.chooser{display:block;margin:1.6rem 0}
.intro p:first-of-type{margin-top:.9rem}
h1 span{display:inline-block;margin-inline-start:.65rem}
form{margin-top:1.35rem}nav{margin-top:1rem}
}
@media(max-width:35rem){
header{padding-bottom:.85rem}.brand img{width:2.16rem;height:2.16rem}.brand strong{font-size:1.13rem}
.brand span,header small{font-size:.815rem}
.chooser{margin:1.25rem 0}h1{font-size:1.52rem}h1 span{font-size:1rem}
.role{grid-template-columns:minmax(0,1fr) 1.1rem;gap:.22rem .55rem;padding:.9rem .25rem}
.role strong{color:var(--action)}.role svg{grid-column:2;grid-row:1/3}.role small{margin-top:0}
}
@media(forced-colors:active){.role{color:ButtonText;border-bottom:1px solid ButtonText}.primary{border:1px solid LinkText}}
</style></head><body><main><header><div class="brand"><img src="MARK_LIGHT" alt=""><div><strong>服事經緯</strong><span lang="en">Service Weave</span></div></div>
''' + context + '''</header>''' + content + '</main></body></html>'
    return document.replace('MARK_LIGHT', _mark('light')).replace('MARK_DARK', _mark('dark'))
