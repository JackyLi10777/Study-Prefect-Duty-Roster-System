"""Small task guide on the Member surface; illustrations load only on demand."""
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.i18n import current_locale, toggle_locale
from nicegui_app.ui.member_surface import L, surface, has_study_work_access
from nicegui_app.ui.member_help_content import GUIDED_STEPS, TOPICS
from nicegui_app.ui.lazy_sections import lazy_expansion
from nicegui_app.ui.reading_navigation import ReadingNavigation, reading_toc
from nicegui_app.ui.workflow_navigation import render_page_shortcuts
from pathlib import Path
from nicegui_app.ui.picture_guide import illustration, render_guided_steps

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
            if not getattr(protected, '_trial_navigation_enabled', False):
                ui.button(L("English", "中文"), on_click=language).props("flat data-testid=member-help-language")
        ui.label(title).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        back = (L("返回已發布更表", "Back to published rosters"), "/members/rosters") if reader_only else (
            L("返回我的當值", "Back to my duties"), "/members")
        render_page_shortcuts((back,), label=L("使用說明相關入口", "Guide shortcuts"))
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
        with ui.element('nav').classes('sy-page-shortcuts help-task-links').props('aria-label="'+L('按任務找說明','Find guidance by task')+'" data-testid=help-task-links'):
            links = (('published-rosters', '查看已發布更表', 'Read published rosters'),
                     ('reader-access', '授權或核對問題', 'Access and refresh issues')) if reader_only else (
                ('roster', '查看我的當值', 'Find my duties'),
                ('availability', '更改可當值日', 'Change availability'),
                ('status', '從通知回覆調更', 'Reply to requests'),
                ('recovery', '斷線與重試', 'Connection lost or no result'))
            if not reader_only and has_study_work_access(context):
                links = (('head-rosters', '建立草稿、發布與下載', 'Create, publish and download a roster'),) + links
            for key, zh, en in links:
                ui.link(L(zh,en), '#'+key).props(f'data-sy-toc-target={key} tabindex=0')
            ui.link(L('當值及網站聯絡人', 'Roster and website contacts'), '#contacts').props('tabindex=0')
        with ui.element('aside').classes('help-recovery-summary').props('data-testid=help-recovery-summary'):
            if reader_only:
                ui.label(L('閱表權與其他操作權限分開', 'Reader access is separate from other permissions')).classes('font-semibold')
                ui.label(L('此說明不會建立隊籍、恢復授權或開啟成員私人資料。',
                    'This guide does not create membership, restore access or open private Member data.'))
            else:
                ui.label(L('提交後未見結果？', 'No result after submitting?')).classes('font-semibold')
                ui.label(L('留在原頁查閱結果，或按提示重試原操作。即使清單未更新，也不要重複提交。',
                    'Stay on the page to check the result or retry the original action when offered. Even if the list is unchanged, do not start another request.'))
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
                if key in ('quick-start', 'published-rosters'):
                    ui.label(L("本機試用版尚未驗證實際收取登入驗證碼、WhatsApp 傳送及手機實機操作。",
                               "This local trial has not verified live sign-in codes, WhatsApp delivery or use on a physical phone.")).classes("text-sm")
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
