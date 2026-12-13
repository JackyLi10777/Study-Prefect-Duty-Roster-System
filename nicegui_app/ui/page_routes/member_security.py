"""Account security is separate from team scheduling and technical maintenance."""
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.workflow_navigation import render_page_shortcuts
from nicegui_app.ui.backup_presentation import backup_label
from uuid import uuid4
from copy import deepcopy
from nicegui import ui, run
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import surface, L
from nicegui_app.ui.date_display import history_time_text
from nicegui_app.ui.person_notice import ADMINISTRATOR_NOTICE_LABELS
from nicegui_app.ui.person_labels import person_options
from nicegui_app.ui.account_mutation import AccountMutation
from nicegui_app.ui.account_mutation_receipts import security_receipt_matches


@ui.page("/members/security")
async def member_security():
    with surface(L("個人設定與登入安全", "Personal settings and sign-in security")) as protected:
        protected.classes("sy-personal-settings-page")
        ui.label(L("個人設定與登入安全", "Personal settings and sign-in security")).classes(
            "text-2xl font-semibold").props("role=heading aria-level=1")
        try:
            security = get_member_portal().security()
            data = await run.io_bound(security.page)
        except Exception:
            if not protected.is_deleted:
                ui.label(L("登入不可用，請重新驗證或聯絡管理人員。",
                    "Sign-in is unavailable. Verify again or contact an administrator.")).props(
                    "role=alert data-testid=security-denied")
            return
        if protected.is_deleted:
            return
        shared_controls = getattr(protected, '_trial_navigation_enabled', False)
        if data.get("appointment"):
            _appointment_panel(protected, security, data["appointment"],
                               on_handover=lambda: governance_link.set_visibility(False))
        with ui.column().classes("sy-settings-panel w-full gap-3").props("data-testid=personal-sign-in-status"):
            ui.label(L("我的登入帳戶", "My sign-in account")).classes("text-lg font-semibold")
            ui.label(data["name"]).classes("font-semibold")
            ui.label(L("本站使用已驗證的電郵或登入服務，不另設密碼。更改密碼或驗證方式，請到原有登入服務。",
                "This site uses verified email or a sign-in provider, with no separate site password. Manage passwords and verification with your sign-in provider.")).classes("text-sm")
            for login in data["logins"]:
                with ui.column().classes("w-full gap-1 py-2 border-b"):
                    ui.label(login["email"]).style("overflow-wrap:anywhere")
                    ui.label((L("目前使用的登入", "Current sign-in") if login["current"] else L("其他登入記錄", "Other sign-in record"))
                        + " · " + (L("已驗證", "Verified") if login["verified"] else L("待驗證", "Verification pending"))
                        + " · " + (L("已綁定", "Bound") if login["bound"] else L("已解除綁定", "Unbound"))
                        + " · " + (L("可登入", "Enabled") if login["enabled"] else L("已停用", "Disabled")))
            if data["identityCorrectionVersion"]:
                ui.label(L("身份更正已記錄；登入仍受原帳戶授權限制。", "Identity correction is recorded; sign-in retains its original account authority.")).props(
                    "data-testid=security-canonical-person")
            for notice in data["notices"]:
                kind = notice["kind"]
                label = ADMINISTRATOR_NOTICE_LABELS.get(kind) or _SECURITY_EVENTS.get(kind)
                title = L(*label) if label else L("帳戶相關變更通知", "Account change notice")
                with ui.column().classes("gap-0").props("data-testid=security-notice"):
                    ui.label(title)
                    ui.label(history_time_text(notice["createdAt"])).classes("text-sm")
        with ui.column().classes("sy-settings-panel w-full gap-3").props("data-testid=personal-preferences"):
            ui.label(L("顯示與聲音偏好", "Display and sound preferences")).classes("text-lg font-semibold")
            if shared_controls:
                ui.label(L("頁首可切換語言與深淺色。按調色盤圖示可設定全站配色和各頁背景。外觀及音樂偏好保存在此瀏覽器。",
                    "Use the header to change language or light and dark mode. The palette icon opens site colors and page backgrounds. Appearance and music preferences stay in this browser.")).classes("text-sm")
            else:
                ui.label(L("音樂偏好保存在此瀏覽器。", "Music preferences stay in this browser.")).classes("text-sm")
            ui.label(L("音效偏好按已驗證帳戶保存於此瀏覽器。", "Sound preferences in this browser are scoped to the verified account.")).classes("text-sm")
            from nicegui_app.ui.music import render_personal_music_preferences
            from nicegui_app.ui.sound import render_sound_preferences
            render_personal_music_preferences()
            render_sound_preferences()
        with ui.row().classes("gap-3 flex-wrap"):
            ui.link(L("登入協助", "Sign-in help"), "/auth/member/help").classes("min-h-11")
            ui.link(L("問題回報與我的收據", "Report a problem and my receipts"), "/members/support").classes("min-h-11")
            if not shared_controls:
                from nicegui_app.ui.shell import _sign_out
                ui.button(L("登出目前帳戶", "Sign out"), on_click=_sign_out).props("outline data-testid=personal-sign-out")
        ui.label(L("使用頁首的「登出」結束目前登入。", "Use Sign out in the header to end this session.") if shared_controls
            else L("登出會結束目前登入。", "Signing out ends this session.")).classes("text-sm")
        if data["teamHead"]:
            render_page_shortcuts((
                (L("學年隊籍與交接", "Membership and handover"), "/members/head/memberships"),
                (L("離隊及後續安排", "Departure arrangements"), "/members/head/departures"),
            ), label=L("Head 隊籍工作", "Head membership tasks"))
        if data["systemAdministrator"]:
            governance_link = ui.link(L("系統管理", "System administration"), "/members/security/manage")
            governance_link.classes("min-h-11").props("data-testid=personal-governance-link")


def _appointment_panel(protected, security, review, *, on_handover):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from roster_core.command_backup_policy import receipt_backup_valid

    action = review["action"]
    title = {
        "initial": L("委任首位系統管理員", "Appoint the first system administrator"),
        "handover": L("移交系統管理權", "Hand over system administration"),
        "recovery": L("復原系統管理權", "Recover system administration"),
    }[action]

    def matches(result, attempt):
        return (isinstance(result, dict) and receipt_backup_valid(result)
                and result.get("commandId") == attempt["kwargs"]["command_id"]
                and result.get("fingerprint") == review["fingerprint"] and result.get("action") == action
                and type(result.get("verificationNotBefore")) is int)

    def describe(result):
        when = datetime.fromtimestamp(result["verificationNotBefore"], ZoneInfo("Asia/Hong_Kong"))
        stamp = when.strftime("%d/%m\u00a0%H:%M:%S")
        return L(f"已委任{review['name']}。請接任人於 {stamp} 後重新登入。",
                 f"{review['name']} is now the administrator. Ask them to sign in again after {stamp}.")

    with ui.column().classes("sy-settings-panel w-full gap-3").props("data-testid=admin-appointment"):
        ui.label(title).classes("text-lg font-semibold")
        with ui.column().classes("w-full gap-2") as form:
            if review["previousName"]:
                ui.label(L(f"確認後，{review['previousName']} 即時失去系統管理權。原有職務及當值安排不變。",
                           f"{review['previousName']} will immediately lose administrator access. Roles and duties stay unchanged."))
            ui.label(L("接任人", "New administrator") + " · " + review["name"]).classes("font-semibold")
            for email in review["emails"]:
                ui.label(email).style("overflow-wrap:anywhere")
            ui.label(L("此帳戶可管理全站權限。所有列出的登入均須重新驗證。",
                       "This account can manage access across the site. All listed sign-ins will require fresh verification."))
            consent = ui.checkbox(L("已核實接任人及登入帳戶", "I have verified the recipient and sign-ins")
                                  ).props("data-testid=appointment-confirm")
            submit = ui.button(L("確認委任", "Confirm appointment"), icon="verified_user").props(
                "no-caps data-testid=appointment-apply")
        status = ui.label().props("role=status aria-live=polite data-testid=appointment-status")

        def sync():
            if owner.alive():
                if action == "handover" and owner.settled_receipt is not None:
                    on_handover()
                form.set_visibility(owner.settled_receipt is None)
                submit.set_enabled(bool(consent.value) and not owner.blocked())
                consent.set_enabled(not owner.blocked())

        owner = AccountMutation(protected, status, describe=describe, test_id="appointment", concise=True,
            validator=matches, retry_backup=True, on_idle=sync, receipt_feedback=True)

        async def confirm():
            if not consent.value or owner.blocked():
                return
            submit.disable()
            consent.disable()
            try:
                await owner.submit(security.appoint_administrator, (), dict(fingerprint=review["fingerprint"],
                    confirmed=True, command_id="security:" + uuid4().hex), expected=review, result_path=None)
            finally:
                sync()

        submit.on_click(confirm)
        consent.on_value_change(sync)
        sync()


@ui.page("/members/security/manage")
async def member_security_manage(task: str = ""):
    from nicegui_app.ui.trial_navigation import (
        confirm_native_page_leave, guarded_navigation_link, register_page_leave_guard,
    )
    selected = task if task in {"accounts", "teacher-access", "study"} else ""
    title = L(*{
        "accounts": ("帳戶登入及權限", "Account sign-in and permissions"),
        "teacher-access": ("老師閱表授權", "Teacher reader access"),
        "study": ("導學風紀隊工作範圍", "Study Prefects scope"),
        "": ("系統管理", "System administration"),
    }[selected])
    with surface(title) as protected:
        ui.label(title).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        try:
            portal = get_member_portal()
            security = portal.security()
            data = await run.io_bound(security.page)
        except PermissionError:
            if not protected.is_deleted:
                ui.label(L("登入不可用，請重新驗證或聯絡管理人員。", "Sign-in is unavailable. Verify again or contact an administrator.")).props("role=alert data-testid=security-denied")
            return
        except Exception:
            if not protected.is_deleted:
                ui.label(L("未能讀取管理權限。", "Could not load administrative access.")).props("role=alert")
                ui.link(L("重新載入", "Retry"), "/members/security/manage" + ("?task=" + selected if selected else ""))
            return
        if protected.is_deleted:
            return
        if not data["systemAdministrator"]:
            ui.label(L("此頁需要另行授予的系統管理員權限。",
                "This page requires a separate System Administrator grant.")).props("role=alert data-testid=security-management-denied")
            return
        trial = bool(getattr(protected, '_trial_navigation_enabled', False))
        if selected == "study":
            await study_scope_picker(portal, protected)
            return
        if selected:
            if not trial:
                guarded_navigation_link(ui.link(L("系統管理", "System administration"), "/members/security/manage").classes("min-h-11"))
            guarded_navigation_link(ui.link(L("管理操作說明", "Administration guide"), "/members/help#system-admin").classes("min-h-11"))
            if selected == "accounts":
                ui.label(L("停用登入不會解除信箱綁定；暫停帳戶不會取消隊籍或當值。",
                    "Disabling login retains its email binding. Suspending an account does not cancel memberships or duties.")).classes("text-sm")
                with ui.expansion(L('管理帳戶登入及權限', 'Manage account sign-in and access'), value=True).classes('w-full').props('data-testid=trial-admin-account-panel') as account_panel:
                    owner = await account_controls(security, protected=protected, section=account_panel)
            else:
                from nicegui_app.ui.teacher_reader_controls import reader_controls
                with ui.expansion(L('管理老師閱表權', 'Manage teacher reader access'), value=True).classes('w-full').props('data-testid=trial-admin-reader-panel') as reader_panel:
                    owner = await reader_controls(portal.teacher_readers(), security, protected, section=reader_panel)
            async def leave_task():
                def blocked():
                    return (owner.busy or owner.unresolved() or bool(owner.settled_receipt
                        and owner.settled_receipt.get('backupStatus') == 'pending'))
                if blocked():
                    owner.note(L('請先核對目前操作的結果或處理備份，再離開此工作。',
                        'Review the current outcome or resolve its backup before leaving this task.'))
                    return False
                if not await confirm_native_page_leave():
                    return False
                # A command may start while the browser answers the native
                # leave confirmation. Never discard its page-owned recovery.
                return not protected.is_deleted and not blocked()
            register_page_leave_guard(leave_task)
            return
        groups = (
            ("team-work", L('隊伍工作', 'Team operations'), (
                (L('選擇導學風紀隊工作範圍', 'Choose Study Prefects scope'),
                 '/members/security/manage?task=study', 'admin-task-study'),)),
            ("identity-access", L('人員及帳戶權限', 'People and account access'), (
                (L('帳戶登入及權限', 'Account sign-in and permissions'), '/members/security/manage?task=accounts', 'admin-task-accounts'),
                (L('老師閱表授權', 'Teacher reader access'), '/members/security/manage?task=teacher-access', 'admin-task-teacher-access'),
                (L('身份核對與更正', 'Identity review and correction'), '/members/security/identities', 'admin-task-identities'),
                (L('登入綁定轉移', 'Login binding transfer'), '/members/security/transfers', 'admin-task-transfers'),
                (L('新學年隊籍', 'School-year memberships'), '/members/head/memberships', 'admin-task-memberships'),
                (L('離隊及後續安排', 'Departure arrangements'), '/members/head/departures', 'admin-task-departures'))),
            ("duty-exceptions", L('當值例外', 'Duty exceptions'), (
                (L('出席例外政策、授權及覆核', 'Attendance policy, grants and review'), '/members/security/attendance', 'admin-task-attendance'),
                (L('提案期限例外', 'Deadline exceptions'), '/members/security/deadlines', 'admin-task-deadlines'),
                (L('補當值豁免審核', 'Obligation exceptions'), '/members/security/obligations', 'admin-task-obligations'),
                (L('當值衝突例外', 'Occupancy exceptions'), '/members/security/occupancy', 'admin-task-occupancy'))),
            ("data-operations", L('資料與運作', 'Data and operations'), (
                (L('資料保留與處置', 'Data retention and disposal'), '/members/security/data-lifecycle', 'admin-task-data-lifecycle'),
                (L('跨隊伍資料核對（合成）', 'Cross-team source review (synthetic)'), '/members/security/coordination', 'admin-task-coordination'),
                (L('通知傳送紀錄（合成）', 'Notification delivery records (synthetic)'), '/members/security/delivery', 'admin-task-delivery'))),
        )
        with ui.element('nav').classes('trial-admin-tasks').props('aria-label="'+title+'" data-testid=admin-hub'):
            for identity, label, links in groups:
                section = 'trial-admin-scope' if identity == 'team-work' else 'trial-admin-group'
                with ui.column().classes(section).props('data-testid=admin-hub-'+identity):
                    ui.label(label).classes('text-lg font-semibold').props('role=heading aria-level=2')
                    for name, target, test_id in links:
                        guarded_navigation_link(ui.link(name, target).classes('min-h-11').props('data-testid='+test_id))
        guarded_navigation_link(ui.link(L("管理操作說明", "Administration guide"), "/members/help#system-admin").classes("min-h-11"))


async def study_scope_picker(portal, protected):
    from nicegui_app.ui.navigation import navigate_to
    from nicegui_app.ui.trial_navigation import guarded_navigation_link
    try:
        scope = await run.io_bound(portal.study_work_scope)
    except PermissionError:
        if not protected.is_deleted:
            ui.label(L('目前沒有處理隊伍工作的管理權限。', 'Current administrator access is required for team operations.')).props('role=alert')
        return
    except Exception:
        if not protected.is_deleted:
            ui.label(L('暫時未能讀取可用隊伍及學年。', 'Could not load the available team and school year.')).props('role=alert')
            guarded_navigation_link(ui.link(L('重新讀取', 'Reload scope'), '/members/security/manage?task=study'))
        return
    if protected.is_deleted or not scope['systemAdministrator']:
        return
    year = scope['yearStart']
    ui.label(L(f'導學風紀隊 · {year}–{year+1} 學年', f'Study Prefects · {year}–{year+1}')).classes('text-lg font-semibold')
    ui.label(L('以你的系統管理員身份處理這一學年的隊伍工作，操作會記在你的帳戶。',
               'Team operations for this school year are recorded under your own administrator account.'))
    status = ui.label().props('role=status aria-live=polite')
    pending = False

    async def change_scope():
        nonlocal pending
        if pending or protected.is_deleted:
            return
        pending = True
        button.disable()
        try:
            if scope['selected']:
                await run.io_bound(portal.clear_study_work_scope)
                destination = '/members/security/manage'
            else:
                await run.io_bound(portal.select_study_work_scope, scope['teamId'], year)
                destination = '/members/head/rosters'
        except PermissionError:
            if not protected.is_deleted:
                status.set_text(L('權限或工作範圍已變更，請重新開啟系統管理核對。',
                                  'Access or scope changed. Reopen system administration to review it.'))
        except Exception:
            if not protected.is_deleted:
                status.set_text(L('未能確認目前工作範圍，請重新讀取。', 'Could not confirm the current scope. Reload it to continue.'))
        else:
            if not protected.is_deleted:
                navigate_to(destination)
            return
        if not protected.is_deleted:
            with status.parent_slot:
                guarded_navigation_link(ui.link(L('重新核對工作範圍', 'Reload team scope'), '/members/security/manage?task=study'))

    if scope['selected']:
        guarded_navigation_link(ui.link(L('開啟排表與發布', 'Open roster workspace'), '/members/head/rosters'))
    button = ui.button(L('離開此工作範圍', 'Leave this scope') if scope['selected'] else
                       L('選用此學年並開啟排表', 'Select this school year and open rosters'), on_click=change_scope)


_SECURITY_EVENTS = {
    "administrator_initial": ("已委任首位系統管理員", "First system administrator appointed"),
    "administrator_handover": ("已移交系統管理權", "System administration handed over"),
    "administrator_recovery": ("已復原系統管理權", "System administration recovered"),
    "administrator_revoked": ("已撤銷系統管理權", "System administrator access revoked"),
    "suspend": ("帳戶已暫停", "Account suspended"), "resume": ("帳戶已恢復", "Account resumed"),
    "disable_login": ("登入已停用", "Sign-in disabled"), "enable_login": ("登入已啟用", "Sign-in enabled"),
    "add_login": ("已加入待驗證登入", "Unverified sign-in added"),
    "login_transfer_prepared": ("已登記登入綁定轉移", "Login transfer prepared"),
    "login_transfer_cancelled": ("登入綁定轉移已取消", "Login transfer cancelled"),
    "login_transfer_completed": ("登入綁定轉移已完成", "Login transfer completed"),
    "attendance_capability_changed": ("出席例外權限已變更", "Attendance exception access changed"),
    "data_lifecycle_policy_saved": ("資料保留政策已儲存", "Retention policy saved"),
    "data_lifecycle_hold_changed": ("資料保留安排已變更", "Retention hold changed"),
    "questionnaire_content_disposed": ("問卷內容已處置", "Questionnaire content disposed"),
}


def _security_event_label(kind):
    return L(*_SECURITY_EVENTS.get(kind, ("其他已記錄的安全變更", "Other recorded security change")))


def _session_impact(value, *, committed=False):
    identities = value.get("sessionLoginIds")
    action = value["action"]
    if identities is None or action == "add_login":
        return ""
    if not identities:
        return L("沒有登入的會話柵欄被更改。" if committed else "這項操作不會更改任何登入的會話柵欄。",
                 "No sign-in session cutoff changed." if committed else "This action changes no sign-in session cutoff.")
    if action in {"disable_login", "enable_login"}:
        scope = L("只限所選登入，其他登入可繼續。", "Only the selected sign-in is affected. Other sign-ins can continue.")
    else:
        n = len(identities)
        scope = L(f"此帳戶的 {n} 個已啟用登入受影響。", f"Enabled sign-ins affected for this account: {n}.")
    if action in {"resume", "enable_login"}:
        if committed:
            from datetime import datetime, timezone
            cutoff = datetime.fromtimestamp(value["sessionVerificationNotBefore"], timezone.utc)
            when = cutoff.strftime("%Y-%m-%d %H:%M:%S UTC")
            return scope + L(f" 舊憑據仍然失效。請在 {when} 或之後取得新憑據。",
                             f" Old credentials remain invalid. Obtain a new credential at or after {when}.")
        return scope + L(" 恢復後，須待時鐘偏差的保護時段過後重新驗證；舊憑據仍會失效。",
                         " After access is restored, wait for the clock-skew window, then verify again. Old credentials will remain invalid.")
    return scope + L(" 舊憑據已失效，恢復後須重新驗證。" if committed else " 舊憑據會失效，恢復後須重新驗證。",
                     " Old credentials are invalid and fresh verification is required after restoration." if committed
                     else " Old credentials will be invalid and fresh verification will be required after restoration.")


async def account_controls(security, *, protected, section=None):
    from .member_availability import _history_time, _pager
    state = {"target": None, "review": None, "reviewArgs": None, "command": None,
        "busy": False, "loading": True, "generation": 0, "searchGeneration": 0,
        "searching": False, "searchFailed": False, "page": 1, "historyGeneration": 0}
    status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=security-status").style("overflow-wrap:anywhere")
    def terminal():
        state["generation"] += 1
        state["searchGeneration"] += 1
        state["historyGeneration"] += 1
    mutation = AccountMutation(protected, status, test_id="security", concise=True,
        describe=lambda result: L("帳戶變更已提交，通知已記錄", "Account change committed; notification recorded")
            + f" · v{result['version']} · " + (
                backup_label(result, L("備份已核對", "Backup verified"), L("備份待修復", "Backup repair pending")))
            + (" · " + impact if (impact := _session_impact(result, committed=True)) else ""),
        describe_details=lambda result: L("指令編號 ", "Command ID ") + result["commandId"],
        validator=security_receipt_matches, on_terminal=terminal, on_idle=lambda: sync())
    if section is not None:
        from nicegui_app.ui.head_workbench import keep_recovery_visible
        keep_recovery_visible(section, mutation)

    def sync():
        if not mutation.alive() or state["loading"]:
            return
        locked = state["busy"] or mutation.navigation_locked()
        for control in controls:
            if not control.is_deleted:
                control.set_enabled(not locked)
        results_ready = not state["searching"] and not state.get("searchFailed")
        active_target = not locked and results_ready and state["target"] is not None
        if locked:
            results.props("inert")
        else:
            results.props(remove="inert")
        targets.set_enabled(not locked and results_ready)
        history.set_visibility(active_target)
        history.set_enabled(active_target)
        for control in (action, logins, email, reason, consent):
            control.set_enabled(active_target)
        # Keep the selected intent in view while a request is settling.
        selected = state["target"] is not None
        picking_login = action.value in {"disable_login", "enable_login"}
        adding_email = action.value == "add_login"
        action.set_visibility(selected)
        logins.set_visibility(selected and picking_login)
        email.set_visibility(selected and adding_email)
        reason.set_visibility(selected and bool(action.value))
        reviewable = bool(action.value and (not picking_login or logins.value)
                          and (not adding_email or (email.value or "").strip()))
        reviewed = state["review"] is not None
        preview_button.set_visibility(selected and not reviewed)
        preview_button.set_enabled(active_target and reviewable and not mutation.blocked())
        ui_summary.set_visibility(reviewed)
        consent.set_visibility(reviewed)
        submit.set_visibility(reviewed)
        submit.set_enabled(bool(active_target and not mutation.blocked() and reviewed and consent.value))

    def changed():
        if not mutation.alive() or state["loading"]:
            return
        had_review = state["review"] is not None
        state.update(review=None, reviewArgs=None, command=None)
        ui_summary.set_text("")
        state["generation"] += 1
        consent.set_value(False)
        submit.disable()
        if mutation.unresolved() or had_review:
            mutation.note("")
        sync()

    def clear_history():
        state["historyGeneration"] += 1
        history.close()
        history_kind.set_value("all")
        history_ref.set_value("")
        history_body.clear()
        history.set_visibility(False)

    def clear_target():
        changed()
        clear_history()
        account_details.set_value(False)
        account_details.set_visibility(False)
        account_identifiers.set_text("")
        state["target"] = None
        state["loading"] = True
        try:
            logins.set_options({}, value=None)
            for control in (action, email, reason):
                control.set_value(None if control is action else "")
        finally:
            state["loading"] = False
        mutation.note("")

    def set_accounts(options, selected):
        state["loading"] = True
        try:
            targets.set_options(options, value=selected)
        finally:
            state["loading"] = False

    def query_changed():
        if not mutation.alive() or state["busy"] or mutation.navigation_locked():
            return
        state["searchGeneration"] += 1
        state.update(page=1, searching=False, searchFailed=False)
        results.clear()
        clear_target()
        set_accounts({}, None)
        sync()

    async def search_accounts(page=None):
        if not mutation.alive() or state["busy"] or mutation.navigation_locked():
            return
        state["searchGeneration"] += 1
        turn, term = state["searchGeneration"], search.value or ""
        requested = page if page is not None else state["page"]
        def current():
            return mutation.alive() and turn == state["searchGeneration"] and (search.value or "") == term
        state["searching"] = True
        clear_history()
        results.clear()
        with results:
            ui.label(L("正在搜尋帳戶…", "Searching accounts…"))
        sync()
        try:
            data = await run.io_bound(lambda: security.accounts(query=term, page=requested, with_page=True))
            if not current() or mutation.navigation_locked():
                return
            options = person_options((row["id"], row["name"], "") for row in data["items"])
            selected = targets.value if targets.value in options else None
            if selected is None:
                clear_target()
            set_accounts(options, selected)
            state.update(page=data["page"], searchFailed=False)
            results.clear()
            with results:
                if data["total"]:
                    ui.label(L(f"顯示第 {data['first']} 至 {data['last']} 個帳戶",
                               f"Showing accounts {data['first']}–{data['last']}"))
                    _pager(data, search_accounts, prefix="security-accounts",
                           alive=lambda: current() and not mutation.navigation_locked())
                else:
                    ui.label(L("沒有符合搜尋條件的帳戶。", "No accounts match this search."))
                if requested != data["page"]:
                    ui.label(L("原頁已不存在，現顯示最後可用的一頁。", "The requested page is no longer available. Showing the last available page."))
            if selected is not None:
                prior = state["target"]
                row = next(item for item in data["items"] if item["id"] == selected)
                if prior and prior["id"] == selected and prior["version"] == row["version"] and not mutation.blocked():
                    history.set_visibility(True)
                else:
                    await select_target()
        except PermissionError:
            mutation.deny()
        except Exception:
            if current():
                state["searchFailed"] = True
                changed()
                results.clear()
                with results:
                    if state["target"] is not None:
                        ui.label(L("未能更新帳戶清單。輸入已保留；請重試搜尋，再核對變更。",
                                   "Could not update the account list. Input is retained. Retry the search, then review the change again."))
                    else:
                        ui.label(L("未能讀取帳戶清單。", "Could not load the account list."))
                    ui.button(L("重試搜尋", "Retry search"), on_click=lambda: search_accounts(requested) if current() else None).props("outline")
        finally:
            if current():
                state["searching"] = False
                sync()

    async def select_target():
        if not mutation.alive() or state["loading"] or state.get("searchFailed"):
            return
        if state["busy"] or mutation.navigation_locked():
            return
        clear_target()
        sync()
        selected, generation = targets.value, state["generation"]
        if not selected:
            return
        try:
            target = await run.io_bound(lambda: security.account(selected))
            if not mutation.alive() or targets.value != selected or state["generation"] != generation:
                return
            if target["id"] != selected or type(target["version"]) is not int:
                raise ValueError("Account projection did not match the selected identity")
            state["target"], state["loading"] = target, True
            try:
                logins.set_options({row["id"]: row["email"] for row in target["logins"] if row["bound"]}, value=None)
            finally:
                state["loading"] = False
            account_details.set_visibility(True)
            status_label = {"active": L("使用中", "Active"), "suspended": L("已暫停", "Suspended")}
            status_text = status_label.get(target["status"], L("請核對狀態", "Check status"))
            mutation.note(f"{target['name']} · v{target['version']} · {status_text}")
            mutation.projection_loaded()
        except PermissionError:
            mutation.deny()
        except Exception:
            if mutation.alive() and state["generation"] == generation:
                mutation.note(L("未能讀取所選帳戶。請按「搜尋帳戶」重新核對，或選擇其他帳戶。",
                                "Could not load the selected account. Choose Search accounts to retry, or select another account."))
        finally:
            sync()

    def history_filters_changed():
        if mutation.alive() and history.value:
            state["historyGeneration"] += 1
            history_body.clear()
            with history_body:
                ui.label(L("按「搜尋紀錄」查看結果。", "Choose Search history to see the results."))

    def history_toggle(event):
        if not mutation.alive():
            return
        state["historyGeneration"] += 1
        access_timer.active = bool(event.value)
        history_body.clear()
        if event.value:
            return read_history(1)

    async def recheck_open_history():
        if not mutation.alive() or not history.value or mutation.navigation_locked() or state["busy"]:
            return
        turn = state["historyGeneration"]
        try:
            await run.io_bound(security.recheck_admin_access)
        except PermissionError:
            mutation.deny()
        except Exception:
            if mutation.alive() and turn == state["historyGeneration"] and history.value:
                history.close()
                mutation.note(L("未能核對查閱權限。請重新展開變更紀錄再試。",
                                "Could not verify access. Reopen the change history to retry."))

    async def read_history(page, *, through_sequence=None):
        target = state["target"]
        if (not mutation.alive() or not target or target["id"] != targets.value or not history.value
                or state["searching"] or state.get("searchFailed") or mutation.navigation_locked()):
            return
        state["historyGeneration"] += 1
        turn, account_id = state["historyGeneration"], target["id"]
        selected_kind = history_kind.value
        kind = None if selected_kind == "all" else selected_kind
        reference = (history_ref.value or "").strip()

        def history_open():
            return (mutation.alive() and history.value and targets.value == account_id
                    and state["target"] is not None and state["target"]["id"] == account_id
                    and history_kind.value == selected_kind and (history_ref.value or "").strip() == reference
                    and not mutation.navigation_locked())

        def current():
            return history_open() and turn == state["historyGeneration"]
        history_body.clear()
        with history_body:
            ui.label(L("正在讀取變更紀錄…", "Loading change history…"))
        try:
            data = await run.io_bound(lambda: security.account_events(account_id, page=page, kind=kind,
                reference=reference, through_sequence=through_sequence))
            if not current():
                return
            if data["accountId"] != account_id:
                raise ValueError("History belongs to a different account.")
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            if current():
                history_body.clear()
                with history_body:
                    ui.label(L("未能讀取這個帳戶的變更紀錄。", "Could not load this account’s change history."))
                    ui.button(L("重新讀取紀錄", "Retry history"), on_click=lambda: read_history(
                        page, through_sequence=through_sequence) if current() else None).props("outline")
            return
        history_body.clear()
        with history_body:
            ui.label(L(f"所選帳戶：{target['name']}", f"Selected account: {target['name']}"))
            if data["latestSequence"] > data["throughSequence"]:
                ui.label(L("有較新的事件。按「搜尋紀錄」更新結果。",
                           "Newer events are available. Select Search history to update the results."))
            if not data["items"]:
                if kind or reference:
                    ui.label(L("這個帳戶沒有符合條件的安全事件。", "No security events match these filters for this account."))
                else:
                    ui.label(L("這個帳戶沒有已記錄的安全變更。", "No security changes are recorded for this account."))
                return
            if data["page"] != page:
                ui.label(L("原頁已不存在，現顯示最後一頁。", "The requested page is no longer available. Showing the last page."))
            for entry in data["items"]:
                with ui.column().classes("w-full gap-1 py-2 border-b"):
                    ui.label(_security_event_label(entry["kind"])).classes("font-semibold")
                    ui.label(_history_time(entry["createdAt"]))
                    with ui.element("details").classes("w-full text-sm"):
                        with ui.element("summary"):
                            ui.label(L("操作者及紀錄編號", "Actor and record references"))
                        actor = entry["actorId"] or L("未有記錄", "Not recorded")
                        ui.label(L(f"操作者帳戶：{actor}", f"Actor account: {actor}")).style("overflow-wrap:anywhere")
                        trace = L(f"事件 #{entry['sequence']}", f"Event #{entry['sequence']}")
                        if entry["commandId"]:
                            trace += L(f" · 指令 {entry['commandId']}", f" · Command {entry['commandId']}")
                        ui.label(trace).classes("text-sm").style("overflow-wrap:anywhere")
            _pager(data, lambda p: read_history(p, through_sequence=data["throughSequence"]),
                   prefix="security-history", alive=history_open)

    def arguments():
        return dict(expected_version=state["target"]["version"],
            login_id=logins.value if action.value in {"enable_login", "disable_login"} else None,
            email=email.value if action.value == "add_login" else None)

    async def preview():
        if (not mutation.alive() or state["busy"] or state["searching"] or state.get("searchFailed")
                or mutation.navigation_locked() or mutation.blocked()
                or state["target"] is None or targets.value != state["target"]["id"] or not action.value):
            return
        state["busy"] = True
        generation = state["generation"]
        target_id, selected_action, kwargs = state["target"]["id"], action.value, deepcopy(arguments())
        sync()
        try:
            result = await run.io_bound(lambda: security.preview(target_id, selected_action, **kwargs))
            if not mutation.alive() or state["generation"] != generation:
                return
            if (result["accountId"] != target_id or result["version"] != kwargs["expected_version"]
                    or result["action"] != selected_action or result["loginId"] != kwargs["login_id"]
                    or result["membershipAndDutiesUnchanged"] is not True):
                raise ValueError("Security review does not match the captured intent")
            address = kwargs["email"] or logins.options.get(kwargs["login_id"])
            summary = f"{state['target']['name']} · {action.options[selected_action]}"
            ui_summary.set_text(f"{summary}\n{address}" if address else summary)
            state.update(review=deepcopy(result), reviewArgs=deepcopy(kwargs), command="security:" + uuid4().hex)
            impact = _session_impact(result)
            mutation.note(L("已核對：隊籍及當值維持原狀。請確認後提交。",
                "Reviewed: memberships and duties remain. Confirm to submit.") + (" · " + impact if impact else ""))
        except PermissionError:
            mutation.deny()
        except Exception:
            if mutation.alive() and state["generation"] == generation:
                mutation.note(L("核對未完成，輸入已保留。", "Review failed; your input is retained."))
        finally:
            state["busy"] = False
            sync()

    async def apply():
        if (not mutation.alive() or state["busy"] or state["searching"] or state.get("searchFailed")
                or mutation.navigation_locked() or mutation.blocked() or state["review"] is None or not consent.value):
            return
        captured = deepcopy(state["review"])
        kwargs = deepcopy(state["reviewArgs"])
        if (state["target"] is None or targets.value != captured["accountId"]
                or action.value != captured["action"] or arguments() != kwargs):
            changed()
            mutation.note(L("內容已改變，請重新核對。", "Input changed; review it again."))
            return
        command, selected_reason = state["command"], reason.value or ""
        captured_generation = state["generation"]
        clear_history()
        state["busy"] = True
        sync()

        async def presented(result):
            # The receipt has already settled. Fresh readback must not replace
            # a newer account projection with a historical replay result.
            target = await run.io_bound(lambda: security.account(captured["accountId"]))
            if not mutation.alive():
                return
            prior = state["target"]
            minimum = max(result["version"], prior["version"] if prior and prior["id"] == result["accountId"] else 0)
            if target["id"] != result["accountId"] or type(target["version"]) is not int or target["version"] < minimum:
                raise ValueError("Current account readback regressed")
            if state["generation"] != captured_generation or targets.value != captured["accountId"]:
                # A delayed original result cannot replace later unsent input.
                mutation.projection_loaded()
                return
            state.update(target=target, review=None, reviewArgs=None, command=None)
            state["loading"] = True
            try:
                logins.set_options({row["id"]: row["email"] for row in target["logins"] if row["bound"]}, value=None)
                consent.set_value(False)
            finally:
                state["loading"] = False
            mutation.projection_loaded()
            with status.parent_slot:
                from nicegui_app.ui.trial_navigation import guarded_navigation_link
                guarded_navigation_link(ui.link(L("重新載入帳戶狀態", "Reload account status"),
                    "/members/security/manage?task=accounts"))
        try:
            await mutation.submit(security.apply, (captured["accountId"], captured["action"]),
                dict(**kwargs, fingerprint=captured["fingerprint"], confirmed=True,
                    command_id=command, reason=selected_reason),
                expected={"kind": "security", "review": captured}, after=presented, result_path=None)
        finally:
            state["busy"] = False
            sync()

    with ui.row().classes("sy-person-search w-full items-center gap-3"):
        search = ui.input(L("搜尋姓名", "Search names"), placeholder=L("留空可列出帳戶", "Leave blank to list accounts")).classes("w-full").props("maxlength=120 input-style=font-size:16px")
        search_button = ui.button(L("搜尋帳戶", "Search accounts"), on_click=lambda: search_accounts()).props("outline data-testid=security-search")
        attach_suggestions(search, lambda term: [row["name"] for row in security.accounts(query=term)],
            submit=search_accounts, active=lambda: mutation.alive() and not state["busy"] and not mutation.navigation_locked())
        search.on_value_change(lambda _: query_changed())
    results = ui.column().classes("w-full gap-1").props("aria-live=polite")
    targets = ui.select({}, label=L("選擇帳戶", "Select account"), with_input=True,
                        on_change=lambda _: None if state["loading"] else select_target()).classes("sy-choice-wrap w-full").props("data-testid=security-account", remove="hide-selected fill-input")

    def show_identifier():
        person = state["target"]
        account_identifiers.set_text(L("人員編號 ", "Person ID ") + person["personId"]
                                     if person and account_details.value else "")

    with ui.expansion(L("核對所選帳戶的識別碼", "Check selected account ID")).classes("w-full") as account_details:
        account_identifiers = ui.label().classes("text-sm").style("overflow-wrap:anywhere")
    account_details.set_visibility(False)
    account_details.on_value_change(show_identifier)
    with ui.expansion(L("帳戶安全變更紀錄", "Account security change history")).classes("w-full") as history:
        ui.label(L("只列出以此帳戶為對象的安全事件。目前登入及存取權請以帳戶現況為準。可用事件編號追溯原指令。",
                   "Only recorded security events targeting this account appear here. Check the current account for sign-in and access rights. Each event number identifies its original command.")).classes("text-sm")
        with ui.row().classes("w-full flex-wrap items-end"):
            history_kind = ui.select({"all": L("全部種類", "All types"),
                                      **{key: _security_event_label(key) for key in _SECURITY_EVENTS}},
                                     value="all", label=L("事件種類", "Event type"))
            history_ref = ui.input(L("事件編號或可顯示的指令編號", "Event number or visible command ID"),
                                   placeholder=L("例如 #123，或完整指令編號", "e.g. #123 or a full command ID")).props("maxlength=64").classes("grow")
            ui.button(L("搜尋紀錄", "Search history"), on_click=lambda: read_history(1)).props("outline")
            history_ref.on("keydown.enter", lambda: read_history(1))
        history_body = ui.column().classes("w-full").props("aria-live=polite")
        history_kind.on_value_change(lambda _: history_filters_changed())
        history_ref.on_value_change(lambda _: history_filters_changed())
    access_timer = ui.timer(15, recheck_open_history, active=False)
    history.on_value_change(history_toggle)
    action = ui.radio({"suspend": L("暫停帳戶", "Suspend account"), "resume": L("恢復帳戶", "Resume account"),
        "disable_login": L("停用單一登入", "Disable one login"), "enable_login": L("啟用單一登入", "Enable one login"),
        "add_login": L("加入待驗證信箱", "Add email for verification")}, on_change=changed).props("data-testid=security-action")
    logins = ui.select({}, label=L("選擇登入信箱", "Select login email"), with_input=True, on_change=changed).classes("sy-choice-wrap w-full").props(remove="hide-selected fill-input")
    email = ui.input(L("待驗證的新信箱", "New email to verify"), on_change=changed).classes("w-full").props("type=email data-testid=security-email")
    reason = ui.textarea(L("原因（選填）", "Reason (optional)"), on_change=changed).classes("w-full").props("autogrow rows=2")
    preview_button = ui.button(L("核對變更", "Review change"), on_click=preview).props("outline data-testid=security-preview")
    ui_summary = ui.label().props("role=status data-testid=security-review-change").classes("font-semibold").style("white-space:pre-line;overflow-wrap:anywhere")
    consent = ui.checkbox(L("我確認這項存取權變更", "I confirm this access change"), on_change=lambda: sync()).props("data-testid=security-confirm")
    submit = ui.button(L("確認提交", "Confirm change"), on_click=apply).props("data-testid=security-submit")
    controls = (search, search_button, targets, action, logins, email, reason, consent, preview_button, submit)
    state["loading"] = False
    sync()
    return mutation
