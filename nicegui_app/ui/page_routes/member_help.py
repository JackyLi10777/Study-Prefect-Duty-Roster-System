"""Small task guide on the Member surface; illustrations load only on demand."""
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.i18n import current_locale, toggle_locale
from nicegui_app.ui.member_surface import L, surface, has_study_work_access
from nicegui_app.ui.member_help_content import GUIDED_STEPS, TOPICS
from nicegui_app.ui.lazy_sections import lazy_expansion
from nicegui_app.ui.reading_navigation import ReadingNavigation, reading_toc
from nicegui_app.ui.html_safety import attr
from pathlib import Path
from nicegui_app.ui.picture_guide import illustration_source, render_guided_steps

_ILLUSTRATIONS = {
    "quick-start": ("home-help", ("先看下一次當值時間。要跟進申請，選「調更申請與回覆」。", "Check your next duty. Select Duty change requests and replies to follow up on a request.")),
    "roster": ("home-help", ("核對日期及版本後，按「查看全隊常規更表」。", "Check the dates and version, then select View the team's weekly roster.")),
    "exchange": ("exchange-start", ("選「對方當值（必選）」並填寫調更原因，再按「核對調更提案」。", "Choose Counterpart duty (required), enter a reason and select Review exchange proposal.")),
    "respond": ("recipient-help", ("核對安排並勾選確認，再按「同意互調」或「不同意」。圖中尚未勾選。", "Review the proposal and tick the confirmation box before choosing Accept exchange or Decline. The example is unchecked.")),
    "reminder": ("request-help", ("按「用 WhatsApp 提醒」核對收件人和訊息。也可按「複製訊息」，貼到 WhatsApp 再傳送。", "Select Remind on WhatsApp to review the recipient and message. You can also select Copy message and paste it into WhatsApp.")),
    "availability": ("availability-help", ("選「請假」，再把「請假範圍」改為「指定時段」。核對哪一更受影響後，按「提交請假申請」。", "Select Request time off and choose Specific time. Review the affected duty, then select Submit time-off request.")),
    "security": ("security-help", ("在「個人設定與登入安全」核對「目前使用的登入」及其驗證狀態。", "Open Personal settings and sign-in security to check the sign-in you are using and its verification status.")),
    "recovery": ("exchange-offline", ("斷線期間不能送出。保持本頁開啟，重連後按「重新核對」，再核對安排並勾選同意。", "Submission is paused while offline. Keep this page open. After reconnecting, select Refresh, check both duties and give consent again.")),
}


_ILLUSTRATIONS = {key: (value,) for key, value in _ILLUSTRATIONS.items()}
_ILLUSTRATIONS.update({
    "return-cover": (
        ("cover-bounded-proposal", ("1. 核對補當值日期、崗位和時段，勾選同意後才按「確認並邀請對方」。圖中尚未送出。", "1. Check the return dates, posts and hours. Tick consent before selecting Confirm and invite counterpart. The example has not been submitted.")),
        ("cover-linked-obligation", ("2. 代崗已生效。替人代崗的一方可按「選一更讓對方接替」，提出補當值日期。", "2. The initial cover has taken effect. Open the same return obligation to see the terms while the return is outstanding.")),
        ("cover-return-awaiting-publication", ("3. 顯示「已同意補當值，待更表發布後生效」時，原有安排維持不變。", "3. The return is approved. It takes effect when Head reviews and publishes the same roster.")),
        ("cover-return-effective", ("4. 「已安排補當值」表示這一更已生效。當值時段結束後才會更新完成狀態。", "4. The return has taken effect and awaits settlement. Check the published record on the same obligation.")),
    ),
    "head": (
        ("head-review", ("1. 「決定原因（選填）」可留空。核對提案並勾選確認後，再按「Head 批准」或「Head 拒絕」。", "1. The decision reason is optional. Review the proposal and tick the confirmation box before choosing Head approve or Head reject.")),
        ("head-approved-pending", ("2. 「已同意，等待套用」表示當值未改變。申請人或對方仍須按「確認更新更表」。", "2. When the status is Agreed, awaiting application, the applicant or counterpart still needs to select Apply to current roster.")),
        ("head-availability-impact", ("3. 在「整組核對：尚未提交」查看所有受影響的更表，確認無誤後按「確認批准並更新更表」。", "3. Check the replacement and version, then select Approve and update roster.")),
    ),
    "system-admin": (
        ("global-waiver-impact", ("1. 按原代崗日期及姓名選擇補當值安排，再按「核對影響」。核對預覽並勾選確認，才可提交行政豁免。原因可選填。", "1. Select the obligation and choose Review impact. Review the preview and tick the confirmation box before submitting the waiver. The reason is optional.")),
        ("global-waiver-recorded", ("2. 收據顯示「行政豁免已記錄」及「不另建備份」。已發布的當值維持原狀。", "2. The waiver receipt shows it has been recorded and no separate backup was created. Published duties remain in place.")),
    ),
})

def illustration(topic, english):
    for name, caption in _ILLUSTRATIONS.get(topic, ()):
        url, item = illustration_source(name, english)
        text = caption[english]
        prefix = "Synthetic mobile example" if english else "合成手機示例"
        ui.label(f"{prefix} · {item['theme']} · {item['captureDate']}").classes("text-sm")
        ui.element("img").props(f'src="{url}" alt="{attr(text)}" loading=lazy width={item["width"]} height={item["height"]}').style(
            "display:block;width:100%;max-width:390px;height:auto;border:1px solid currentColor;border-radius:8px")
        ui.label(text).classes("text-sm")
        ui.link("Open full-size image" if english else "開啟原尺寸圖片", url, new_tab=True)


_TEACHER_TOPICS = (
    ("published-rosters", "teacher", ("查看已發布更表", "Read published rosters"), (
        """1. 選「已發布更表」，核對週次、日期及已發布版本；草稿不會在這裏顯示。
2. 使用「按日閱表」或「整週概覽」，核對相關日期的崗位、房間及時段。
3. 這是唯讀安排；如需更正，請聯絡 Head Study Prefect。閱表權不包含成員的私人通知、私人當值頁面或修改當值的權限。""",
        """1. Open **Published rosters** and check the week, dates and published version. Drafts are not shown.
2. Use **Daily view** or **Week overview** to check the relevant post, room and time.
3. This is read-only information. Contact the Head Study Prefect for corrections. Reader access does not include private Member notifications, private duty pages or permission to change duties.""")),
    ("reader-access", "teacher", ("授權失效或無法核對時", "When reader access cannot be verified"), (
        """若畫面顯示未能核對最新授權，使用原頁的重新核對操作；不要把未核對的舊畫面當作目前安排。

若登入或閱表授權已失效，重新登入只能核對身份，不能自行恢復已撤銷的閱表權。請由網站管理員核對授權；出席例外亦須另有相應授權。""",
        """If current access cannot be verified, use the original page's refresh control. Do not treat an unverified old view as the current arrangement.

If sign-in or reader access has expired, signing in again only verifies identity; it cannot restore revoked access. Ask the website administrator to review the grant. Attendance exceptions also require their own permission.""")),
)


def permitted_topics(context):
    if context.get("readerOnly"):
        return _TEACHER_TOPICS
    roles = {"member"}
    if has_study_work_access(context):
        roles.add("head")
    if context["systemAdministrator"]:
        roles.add("system-admin")
    return tuple(topic for topic in TOPICS if topic[1] in roles)


@ui.page("/members/help")
async def member_help():
    with surface(L("使用說明", "Help"), home=True) as protected:
        def language():
            toggle_locale()
            # A reading page uses same-document history entries for anchors.
            # Force a real document reload, including on WebKit's history path.
            ui.run_javascript("window.location.reload()")
        from nicegui_app.ui.member_workbench import member_chrome
        ui.add_css(Path(__file__).parents[1].joinpath('member_help_workbench.css').read_text(encoding='utf8'))
        protected.classes('member-help-workbench')
        try:
            portal = get_member_portal()
            context = await run.io_bound(portal.help_context)
        except PermissionError:
            ui.label(L("請重新登入以查看適用的操作說明。", "Sign in again to view the applicable guidance.")).props("role=alert data-testid=help-denied")
            ui.link(L("登入協助", "Sign-in help"), "/auth/member/help")
            return
        reader_only = context.get("readerOnly", False)
        title = L("老師閱表說明", "Teacher reader guide") if reader_only else L("成員使用說明", "Member guide")
        ui.page_title(title)
        with member_chrome(protected):
            ui.link(L("返回已發布更表", "Back to published rosters") if reader_only else L("返回我的當值", "Back to my duties"),
                    "/members/rosters" if reader_only else "/members")
            if not getattr(protected, '_trial_navigation_enabled', False):
                ui.button(L("English", "中文"), on_click=language).props("flat data-testid=member-help-language")
        ui.label(title).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        english = current_locale() == "en"
        contacts = None
        if not reader_only:
            try:
                contacts = await run.io_bound(portal.profile_settings().contacts)
            except PermissionError:
                protected.clear()
                with protected:
                    ui.label(L('登入已失效；請重新驗證。', 'Access changed; sign in again.')).props('role=alert')
                return
            except Exception:
                contacts = None
        topics = permitted_topics(context)
        ui.label(L('先選你要處理的事情。展開說明即可查看步驟，不會代你提交或同意任何操作。',
            'Choose your task. Opening guidance shows the steps; it never submits or consents for you.')).classes('help-intro')
        with ui.element('nav').classes('help-task-links').props('aria-label="'+L('按任務找說明','Find guidance by task')+'" data-testid=help-task-links'):
            links = (('published-rosters', '查看已發布更表', 'Read published rosters'),
                     ('reader-access', '授權或核對問題', 'Access and refresh issues')) if reader_only else (
                ('quick-start', '查看我的當值', 'Find my duties'),
                ('availability', '更改可當值日', 'Change availability'),
                ('status', '從通知處理調更及跟進', 'Respond from notifications'),
                ('recovery', '處理斷線或未確認結果', 'Recover safely'))
            if not reader_only and has_study_work_access(context):
                links = (('head-rosters', '建立草稿、發布與下載', 'Create, publish and download a roster'),) + links
            for key, zh, en in links:
                ui.link(L(zh,en), '#'+key).props('data-sy-toc-target='+key)
        with ui.element('aside').classes('help-recovery-summary').props('data-testid=help-recovery-summary'):
            if reader_only:
                ui.label(L('閱表權與其他操作權限分開', 'Reader access is separate from other permissions')).classes('font-semibold')
                ui.label(L('此說明不會建立隊籍、恢復授權或開啟成員私人資料。',
                    'This guide does not create membership, restore access or open private Member data.'))
            else:
                ui.label(L('結果未確認時，先保留原操作', 'If the result is unknown, keep the original action')).classes('font-semibold')
                ui.label(L('不要另建相同申請。留在原頁，使用該頁提供的結果查閱或原操作重試；最新列表不能單獨證明原操作結果。',
                    'Do not create a duplicate. Stay on the original page and use its result lookup or original-action retry when offered. The latest list alone cannot establish that action’s outcome.'))
        ui.link(L('交接速查：更表、網站及備份找誰？', 'Handover directory: roster, website and backup contacts'), '#contacts')
        ui.label(L("本機開發版本：真實 OTP／WhatsApp／實體手機尚未驗收。", "Local development: live OTP, real WhatsApp and physical devices are not verified.")).classes("text-sm").props("role=status")
        navigation = ReadingNavigation()
        reading_toc([(key, title[english]) for key, _, title, _ in topics], translated_labels=True)
        for key, role, title, body in topics:
            def render(key=key, role=role, body=body):
                # Recheck retained callbacks. No identities, grants or private
                # request payloads are sent just to show source-owned help.
                try:
                    live = portal.help_context()
                    if key not in {item[0] for item in permitted_topics(live)}:
                        raise PermissionError("Reader role changed")
                except PermissionError:
                    protected.clear()
                    with protected:
                        ui.label(L("登入或權限已失效；請重新驗證。", "Access changed; verify again.")).props("role=alert data-testid=help-denied")
                    return
                def details():
                    ui.markdown(body[english]).classes("w-full").style("overflow-wrap:anywhere;font-size:1rem;line-height:1.75")
                if key in GUIDED_STEPS:
                    render_guided_steps(key, english)
                    with ui.expansion(L("詳細說明", "Detailed instructions")).classes("w-full"):
                        details()
                else:
                    details()
                    illustration(key, english)
            with ui.element("section").classes("w-full").props(f"id={key}"):
                panel = lazy_expansion(title[english], icon="help_outline", test_id=f"help-{key}", render=render)
                # QItem's pointer handler can blur after before-hide. Restore
                # on the next frame, without stealing focus from another field.
                panel.on("before-hide", js_handler=f"""() => {{
                    const root = document.getElementById('c{panel.id}');
                    const eligible = () => document.activeElement === document.body || root?.contains(document.activeElement);
                    if (!eligible()) return;
                    requestAnimationFrame(() => {{
                        const heading = root?.querySelector('.q-expansion-item__container > .q-item');
                        if (root?.isConnected && eligible() && heading?.getAttribute('aria-expanded') === 'false')
                            heading.focus({{preventScroll:true}});
                    }});
                }}""")
            navigation.register(key, lambda panel=panel: panel.set_value(True))
        navigation.install()
        from nicegui_app.ui.handover_contacts import handover_contacts
        if reader_only:
            from nicegui_app.contact import public_operator_contact
            with ui.element('section').props('id=contacts data-testid=reader-help-contacts').classes('w-full'):
                handover_contacts(audience='reader', contacts={'operator': public_operator_contact()})
            return
        with ui.element('section').props('id=contacts data-testid=member-contact-details').classes('w-full'):
            handover_contacts(audience='head' if has_study_work_access(context) else 'member', contacts=contacts)
        with ui.element('section').props('id=sound-preferences data-testid=member-sound-preferences').classes('w-full'):
            from nicegui_app.ui.trial_navigation import guarded_navigation_link
            guarded_navigation_link(ui.link(L('前往個人設定調整音效', 'Adjust sound in Personal settings'),
                '/members/security').classes('min-h-11').props('data-testid=help-personal-sound-settings'))
