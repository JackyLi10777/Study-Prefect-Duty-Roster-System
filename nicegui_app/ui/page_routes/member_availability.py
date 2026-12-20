"""Member availability and Head review/maintenance; all writes use narrow services."""
from nicegui_app.ui.date_display import date_range_text, history_time_text
from uuid import uuid4
from copy import deepcopy

from nicegui import run, ui

from nicegui_app.runtime import get_member_portal
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.command_outcome import failure_outcome
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.member_availability_editor import (
    AvailabilityEditor, days_label, render_affected, render_dated_impact, restriction_label,
)
from nicegui_app.ui.member_availability_coordination import CoordinationEditor
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.availability_tasks import render_head_availability_tasks
from nicegui_app.ui.inbox_navigation import InboxOrigin, render_inbox_receipt_return
from nicegui_app.ui.person_labels import person_label
from nicegui_app.ui.head_review_workbench import review_chrome, review_heading, effective_comparison, request_context
from nicegui_app.ui.workflow_navigation import render_page_shortcuts
from nicegui_app.ui.member_availability_outcomes import (
    availability_receipt_matches, availability_receipt_summary, availability_receipt_details,
)


def _confirmed_weekdays(snapshot):
    """An empty week is a confirmed choice. None means no confirmed answer yet."""
    questionnaire = snapshot['questionnaire']
    if questionnaire['automaticEligible']:
        return snapshot['days']
    if (questionnaire['state'] == 'none_available' or
            questionnaire.get('recurringSource', {}).get('kind') == 'none_available'):
        return ()
    return None


def _status(value):
    return {"pending": L("等候 Head 批准，原有安排維持不變", "Awaiting Head; existing eligibility retained"),
        "approved": L("已批准更改可當值日", "Reduction approved"), "rejected": L("申請未獲批准，原有的可當值日維持不變。", "Reduction request declined. Availability already in effect is unchanged."),
        "withdrawn": L("申請已撤回；已生效的可當值日不變。", "Request withdrawn. Availability already in effect is unchanged.")}[value]


def _pager(snapshot, navigate, *, prefix, alive=lambda: True, empty=None):
    client = ui.context.client
    async def go(page):
        if not alive():
            return
        await navigate(page)
        if not alive():
            return
        await client.run_javascript(f"document.querySelector('[data-testid=\"{prefix}-page\"], [data-testid=\"{prefix}-empty\"]')?.focus({{preventScroll:true}});")
    if not snapshot["total"]:
        if empty:
            ui.label(empty).props(f"role=status tabindex=-1 data-testid={prefix}-empty")
        return
    if snapshot["pages"] <= 1:
        ui.label(L(f"共 {snapshot['total']} 項", "1 item" if snapshot["total"] == 1 else f"{snapshot['total']} items")).props(
            f"role=status tabindex=-1 data-testid={prefix}-page")
        return
    with ui.row().classes("w-full items-center gap-2"):
        back = ui.button(L("上一頁", "Previous"), on_click=lambda: go(snapshot["page"] - 1)).props(f"flat data-testid={prefix}-previous")
        back.set_enabled(snapshot["page"] > 1)
        ui.label(L(f"第 {snapshot['page']}／{snapshot['pages']} 頁 · 共 {snapshot['total']} 項", f"Page {snapshot['page']}/{snapshot['pages']} · {snapshot['total']} items")).props(f"role=status tabindex=-1 data-testid={prefix}-page")
        forward = ui.button(L("下一頁", "Next"), on_click=lambda: go(snapshot["page"] + 1)).props(f"flat data-testid={prefix}-next")
        forward.set_enabled(snapshot["page"] < snapshot["pages"])


def _history_time(value):
    """Keep the shared history presentation used by existing route consumers."""
    return history_time_text(value)


def _request_status(record):
    state = record.get("restrictionState")
    if state:
        return {"active": L("已批准 · 限制生效中", "Approved · restriction in effect"),
                "timezone_needed": L("已批准 · 請 Head 設定校方時區後再核對結束時間。",
                                     "Approved · Ask the Head to set the school time zone, then check the end time."),
                "expired": L("已批准 · 限制已到期", "Approved · restriction ended"),
                "released": L("已由本人解除限制", "Restriction lifted by member")}[state]
    return _status(record["status"])


def _record_details(record):
    ui.label(_request_status(record)).classes("font-medium")
    if record["origin"] == "head_maintenance":
        ui.label(L("由 Head 更改，並非代你提交申請或表示同意。", "Changed by the Head. No request or consent was submitted on your behalf.")).classes("text-sm")
    scope = record.get("scope")
    if scope:
        period = date_range_text(scope['start'], scope['end'])
        if scope['start'] != scope['end']:
            period += " · " + days_label(record["removals"])
        profile = L("常規週表", "Regular roster") if scope["ruleProfile"] == "weekly" else "CP Test Revision"
        ui.label(period + " · " + profile)
        ui.label(restriction_label(record) if scope.get("restriction") else L("整日", "Whole day")).classes(
            "font-semibold whitespace-pre-line").props("data-testid=availability-request-scope")
    else:
        ui.label(L("申請改為不可當值：", "Requested reduction: ") + days_label(record["removals"]))
    if record["reason"]:
        ui.label(record["reason"]).style("overflow-wrap:anywhere")
    with ui.row().classes("items-center gap-3 text-sm").props("data-testid=availability-history-details"):
        ui.label(_history_time(record["createdAt"]))
        ui.label(L("版本：", "Version: ") + str(record["version"]))
    decision = record.get("decision") or {}
    if decision.get("publishedAction") == "COORDINATE":
        reviewed = decision["coordination"]
        ui.label(L(f"Head 已更新 {reviewed['changedPublications']} 份更表；並非由成員申請互調。", f"The Head updated {reviewed['changedPublications']} rosters; this was not a member exchange request.")).props("data-testid=coordination-history")
        with ui.expansion(L("核對協調結果與版本", "Review coordinated outcomes and versions")).classes("w-full") as details:
            detail_body = ui.column().classes("w-full gap-2")
        mounted = False
        def show_details(event):
            nonlocal mounted
            if mounted or not event.value:
                return
            mounted = True
            with detail_body:
                for item in reviewed["assignments"]:
                    ui.label(f"{date_range_text(item['date'], item['date'])} · {item['beforeName']} → {item['afterName'] or L('未安排人選', 'Unassigned')} · v{item['version']} → v{item['resultVersion']}").style("overflow-wrap:anywhere")
                ui.label(L("這是該次提交的收據，不表示之後沒有其他修訂；下載須使用目前版本。", "This is that submission's receipt, not proof of no later corrections. Downloads must use the current version."))
        details.on_value_change(show_details)


def _withdrawal_receipt_matches(result, request_id, version, command):
    return availability_receipt_matches(result, {'args': (request_id,),
        'kwargs': {'expected_version': version, 'command_id': command}, 'expected': {'kind': 'withdrawal'}})


@ui.page("/members/availability")
async def availability_page():
    with surface(L("我的可當值日", "My availability")) as main:
        from nicegui_app.ui.member_workbench import member_chrome
        member_chrome(main)
        from nicegui_app.ui.picture_guide import picture_guide_button
        from nicegui_app.ui.trial_navigation import guarded_navigation_link
        from nicegui_app.ui.workflow_navigation import page_shortcuts
        with ui.row().classes("w-full items-center availability-heading"):
            ui.label(L("我的可當值日", "My availability")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
            with page_shortcuts(L("可當值日相關入口", "Availability shortcuts")):
                guarded_navigation_link(ui.link(L("返回我的當值", "Back to my duties"), "/members"))
                picture_guide_button("availability")
        try:
            portal = get_member_portal()
            current = await run.io_bound(portal.my_availability)
        except PermissionError:
            ui.label(L("請使用仍有效的成員身份重新驗證。", "Verify with an active member identity.")).props("role=alert")
            return
        if main.is_deleted:
            return
        if current.get('schedulingPaused'):
            ui.label(L("Head 已暫停為你編更。已發布的當值維持不變。",
                       "The Head has paused new duties for you. Your published duties still apply.")).props(
                "role=status data-testid=member-scheduling-paused")
        questionnaire = current.get('questionnaire', {})
        with ui.element("div").classes("w-full availability-frame"):
            settings = ui.column().classes("availability-settings")
            timeline = ui.column().classes("availability-timeline")
        with settings:
            if questionnaire.get('managed'):
                with ui.column().classes('w-full member-availability-intro'):
                    ui.label(L("每週安排", "Weekly availability")).classes("text-lg font-semibold").props("role=heading aria-level=2")
                    pending = questionnaire.get('state') == 'application_pending'
                    confirmed = _confirmed_weekdays(current)
                    if confirmed:
                        effective = L("目前生效：", "Currently effective: ") + days_label(confirmed)
                    elif confirmed is not None:
                        effective = L('目前沒有可當值日。', 'You have no available days.')
                    else:
                        effective = L('本學年尚未確認每週可當值日。', 'No weekly availability has been confirmed for this school year.')
                    ui.label(effective).props("data-testid=member-recurring-effective")
                    if pending:
                        ui.label(L('問卷更改待 Head 跟進，尚未生效。', 'The Head needs to review your changes before they take effect.'))
                    ui.link(L('前往本學年問卷', 'Go to this year’s questionnaire'),
                        '/members/availability-collections/' + questionnaire['collectionId'])
        with timeline:
            ui.label(L("申請及調整紀錄", "Requests and adjustments")).classes("text-lg font-semibold").props("role=heading aria-level=2")
            receipt = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=availability-withdrawal-receipt')
            recovery = ui.column().classes('w-full gap-2').props('data-testid=availability-withdrawal-recovery')
        withdrawals, editors, dialogs = {}, [], set()
        weekly = None
        def dispose_siblings():
            for editor in tuple(editors):
                try:
                    editor.dispose()
                except Exception:
                    pass
            for dialog in tuple(dialogs):
                if not dialog.is_deleted:
                    try:
                        dialog.close()
                        if not dialog.is_deleted:
                            dialog.delete()
                    except Exception:
                        pass
            dialogs.clear()
        with timeline:
            lifetime = MemberMutation(main, receipt, describe=availability_receipt_summary, concise=True, describe_details=availability_receipt_details,
                test_id="availability-lifetime", validator=availability_receipt_matches, on_terminal=dispose_siblings)
        history_page, loading, history_sequence = 1, False, 0

        def refresh_recovery():
            if not lifetime.alive() or recovery.is_deleted:
                return
            recovery.clear()
            with recovery:
                for original in withdrawals.values():
                    if original.get('state') != 'unknown':
                        continue
                    ui.label(L('原撤回結果未明。', 'Original withdrawal outcome unknown.'))
                    if original.get("createdAt"):
                        ui.label(_history_time(original["createdAt"]))
                    ui.button(L('核對並重試撤回申請', 'Review and retry original withdrawal'),
                        on_click=original['reopen']).classes('min-h-11').props('data-testid=availability-withdrawal-retry')
                    ui.label(L('暫時未能確定申請是否已撤回。請留在本頁重試。如申請已撤回，系統會顯示上次的結果。',
                        'Stay on this page and retry. If the withdrawal went through, you will see the original receipt.'))

        dated_editor = None

        async def restored(_):
            if dated_editor is not None and not dated_editor.unresolved():
                dated_editor.invalidate()
            await refresh_history()

        async def release(record, sequence):
            if lifetime.blocked() or loading or sequence != history_sequence:
                return
            await lifetime.submit(portal.release_duty_restriction, (record["id"],),
                {"expected_version": record["version"], "command_id": f"restore-duty:{uuid4().hex}"},
                expected={"kind": "release", "scope": record["scope"]},
                after=restored, result_path=None)

        async def refresh_history(page=None):
            nonlocal history_page, loading, history_sequence
            if not lifetime.alive() or history.is_deleted:
                return
            history_sequence += 1
            sequence = history_sequence
            loading = True
            try:
                snapshot = await run.io_bound(lambda: portal.my_availability_request_page(page=page or history_page))
                if not lifetime.alive() or history.is_deleted or sequence != history_sequence:
                    return
                history_page = snapshot["page"]
                lifetime.projection_loaded()
                if weekly:
                    weekly.pending_days(snapshot.get("pendingWeekdays", ()))
                history.clear()
                with history:
                    for record in snapshot["items"]:
                        with ui.column().classes("w-full gap-1 py-2").props("data-testid=availability-request"):
                            _record_details(record)
                            if record.get("restrictionState") == "active":
                                ui.button(L("解除這項限制", "Lift this restriction"), icon="event_available",
                                    on_click=lambda record=record: release(record, sequence)).props(
                                        "outline no-caps data-testid=availability-lift-restriction").classes("min-h-11")
                            if record["status"] == "pending":
                                def confirmation(record=record):
                                    if not lifetime.alive() or history.is_deleted:
                                        return
                                    client = ui.context.client
                                    presentation = {'hidden': False, 'settled': False, 'started': False}
                                    with ui.dialog().props("role=alertdialog") as dialog, ui.card().classes("w-full max-w-sm"):
                                        ui.label(L("確定撤回申請？已新增的可當值日會保留。", "Withdraw this reduction request? Saved additions remain available."))
                                        feedback = ui.label().props("role=status")
                                        # An unresolved original intent survives this dialog's closure on this page.
                                        intent = withdrawals.get(record['id']) or {
                                            'requestId': record['id'], 'version': record['version'], 'createdAt': record.get('createdAt'),
                                            'command': f'availability-withdraw:{uuid4().hex}', 'busy': False}
                                        # Keep only the captured identity/version and opener; later history
                                        # replacement cannot remove this page-owned recovery affordance.
                                        intent['reopen'] = lambda reopen=confirmation, identity=intent['requestId'], version=intent['version']: reopen({'id': identity, 'version': version})
                                        async def finish_presentation():
                                            if (not presentation['hidden'] or not presentation['settled']
                                                    or presentation['started'] or not lifetime.alive()):
                                                return
                                            presentation['started'] = True
                                            try:
                                                # Clearing history also deletes this dialog's parent canary.
                                                # Wait for the existing hide event before clearing that parent.
                                                await refresh_history()
                                            except PermissionError:
                                                lifetime.deny()
                                            except Exception:
                                                lifetime.note(L('已撤回申請，畫面未能更新。請重新載入，毋須再次撤回。',
                                                    'Withdrawal committed, but presentation refresh failed. Reload; do not repeat the action.'))
                                            if lifetime.alive() and not receipt.is_deleted:
                                                try:
                                                    await client.run_javascript(
                                                        f'document.getElementById({receipt.html_id!r})?.focus({{preventScroll:true}})')
                                                except PermissionError:
                                                    lifetime.deny()
                                                except Exception:
                                                    lifetime.note(L('已撤回申請，畫面未能更新。請重新載入，毋須再次撤回。',
                                                        'Withdrawal committed, but presentation refresh failed. Reload; do not repeat the action.'))
                                        async def withdraw():
                                            if not lifetime.alive() or intent['busy'] or intent.get('receipt') is not None:
                                                return
                                            withdrawals[intent['requestId']] = intent
                                            recovering = intent.get('state') == 'unknown'
                                            intent['busy'], intent['state'] = True, 'in_flight'
                                            confirm.disable()
                                            committed = None
                                            try:
                                                observed_denial = False
                                                try:
                                                    result = await run.io_bound(lambda: portal.withdraw_availability(
                                                        intent['requestId'], expected_version=intent['version'], command_id=intent['command']))
                                                except Exception as error:
                                                    proof = failure_outcome(error)
                                                    if not _withdrawal_receipt_matches(proof.receipt, intent['requestId'], intent['version'], intent['command']):
                                                        intent['state'] = ('not_committed' if not recovering and
                                                            proof.evidence in {'not_started', 'not_committed'} else 'unknown')
                                                        raise
                                                    result = proof.receipt
                                                    observed_denial = isinstance(error, PermissionError)
                                                if not _withdrawal_receipt_matches(result, intent['requestId'], intent['version'], intent['command']):
                                                    raise ValueError('Withdrawal receipt does not match the captured command')
                                                committed = intent['receipt'] = deepcopy(result)
                                                intent['state'] = 'committed'
                                                lifetime.settled_receipt = deepcopy(result)
                                                presentation['settled'] = True
                                                if observed_denial:
                                                    lifetime.deny()
                                                if not lifetime.alive():
                                                    return
                                                lifetime.note("")
                                                if not dialog.is_deleted:
                                                    dialog.close()
                                                await finish_presentation()
                                            except PermissionError:
                                                lifetime.deny()
                                            except Exception:
                                                if not lifetime.alive():
                                                    return
                                                if committed is not None:
                                                    lifetime.note(L('已撤回申請，畫面未能更新。請重新載入，毋須再次撤回。',
                                                        'Withdrawal committed, but presentation refresh failed. Reload; do not repeat the action.'))
                                            finally:
                                                intent['busy'] = False
                                                if intent['state'] == 'in_flight':
                                                    intent['state'] = 'unknown'
                                                if intent['state'] == 'not_committed' and withdrawals.get(intent['requestId']) is intent:
                                                    # Closing and reviewing a fresh record may now capture a new intent.
                                                    withdrawals.pop(intent['requestId'])
                                                if lifetime.alive() and not confirm.is_deleted and committed is None:
                                                    if not feedback.is_deleted:
                                                        feedback.set_text(L('未能撤回申請。請核對資料後再試。',
                                                            'This attempt did not withdraw the request. Review again before confirming.')
                                                            if intent['state'] == 'not_committed' else L('暫時未能確定申請是否已撤回，請在本頁重試。',
                                                                'Result unconfirmed; retry uses the original command.'))
                                                    confirm.enable()
                                                if lifetime.alive():
                                                    try:
                                                        refresh_recovery()
                                                    except Exception:
                                                        lifetime.note(L('未能更新撤回結果，請保留此頁以便核對。',
                                                            'Recovery controls could not update; keep this page and the original command.'))
                                        ui.button(L("返回", "Back"), on_click=dialog.close).props("flat")
                                        confirm = ui.button(L("確認撤回申請", "Confirm withdrawal"), on_click=withdraw)
                                    dialogs.add(dialog)
                                    async def closed():
                                        if presentation['hidden']:
                                            return
                                        presentation['hidden'] = True
                                        dialogs.discard(dialog)
                                        if not dialog.is_deleted:
                                            dialog.delete()
                                        await finish_presentation()
                                    dialog.on("hide", closed)
                                    dialog.open()
                                ui.button(L("撤回申請", "Withdraw request"), on_click=confirmation).props("flat")
                    _pager(snapshot, refresh_history, prefix="availability-history", alive=lifetime.alive,
                           empty=L("尚無紀錄。", "No records yet."))
            except PermissionError:
                lifetime.deny()
            except Exception:
                if sequence == history_sequence:
                    lifetime.note(L("紀錄未能更新；目前畫面可能已過時。", "History could not refresh; the current view may be stale."))
            finally:
                if sequence == history_sequence:
                    loading = False

        async def dated_saved():
            # An added date creates no request. Keep the current history page
            # and its active restriction controls in place.
            if dated_editor.settled_receipt["status"] == "pending_head":
                await refresh_history(1)

        with settings:
            if not questionnaire.get('managed'):
                ui.label(L("每週安排", "Weekly availability")).classes("text-lg font-semibold").props("role=heading aria-level=2")
                with ui.column().classes("w-full gap-2 member-availability-editor") as editor_root:
                    weekly = AvailabilityEditor(portal, current, protected=editor_root, parent=lifetime, refresh_history=refresh_history)
                    editors.append(weekly)
            with ui.expansion(L("指定日期請假／新增可當值日", "Request time off / add available dates")).classes("w-full").props("data-testid=dated-availability-open") as dated:
                dated_body = ui.column().classes("w-full gap-2")
        mounted = False
        async def mount_dated(event):
            nonlocal mounted, dated_editor
            if not lifetime.alive() or not event.value or mounted:
                return
            mounted = True
            from nicegui_app.ui.member_dated_availability import DatedAvailabilityEditor
            try:
                options = await run.io_bound(portal.availability_post_options)
            except PermissionError:
                lifetime.deny()
                return
            except Exception:
                mounted = False
                if lifetime.alive():
                    dated.set_value(False)
                    lifetime.note(L("未能載入崗位，請重新展開。", "Duties could not load. Reopen to try again."))
                return
            if lifetime.alive() and not dated_body.is_deleted:
                with dated_body:
                    dated_editor = DatedAvailabilityEditor(portal, on_saved=dated_saved, post_options=options, owner=lifetime)
                    editors.append(dated_editor)
        dated.on_value_change(mount_dated)
        with timeline:
            history = ui.column().classes("w-full member-availability-history")
        await refresh_history()


@ui.page("/members/head/availability")
async def head_availability_page():
    await _render_head_availability()


@ui.page("/members/head/availability/requests/{request_id}")
async def head_availability_request(request_id: str):
    await _render_head_availability(request_id=request_id)


async def _render_head_availability(*, request_id=None):
    with surface(L("可當值日管理", "Availability management")) as main:
        inbox = InboxOrigin.from_task()
        review_chrome(main, None, ())
        try:
            portal = get_member_portal()
            initial = await run.io_bound(portal.head_availability_request_page)
        except PermissionError:
            ui.label(L("此頁只供受信任且有效的 Head 使用。", "This page requires active, authorized Head access.")).props("role=alert")
            return
        if main.is_deleted:
            return
        render_head_availability_tasks(main, 'requests', blocked=lambda:
            not mutation.alive() or state['saving'] or mutation.navigation_locked())
        render_page_shortcuts(((L("可當值日說明", "Availability help"), "/members/help#availability"),),
            label=L("可當值日相關入口", "Availability shortcuts"))
        receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=head-availability-receipt")
        receipt_return = ui.row().classes("empty:hidden")
        with ui.element('div').classes('head-review-layout'):
            with ui.column().classes('head-review-queue'):
                review_heading(L('申請列表', 'Requests'))
                filters = ui.select({"pending": L("待審核", "Pending"), "all": L("全部紀錄", "All records"),
            "approved": L("已批准", "Approved"), "rejected": L("未批准", "Declined"), "withdrawn": L("已撤回", "Withdrawn")},
                    value="pending", label=L("紀錄狀態", "Record status")).classes("w-full").props("data-testid=head-availability-filter")
                queue = ui.column().classes("w-full gap-2")
            panel = ui.column().classes("head-review-panel gap-2").props("data-testid=head-availability-panel")
        state = {"sequence": 0, "selected": None, "selected_version": None, "newer_version": None,
                 "reason": None, "saving": False, "opening": 0, "coordination": None, "update_button": None}

        def dispose_review():
            state["sequence"] += 1
            state["opening"] += 1
            if state["coordination"] is not None:
                state["coordination"].dispose()
        mutation = MemberMutation(main, receipt, describe=availability_receipt_summary, concise=True, describe_details=availability_receipt_details,
            validator=availability_receipt_matches, test_id="head-availability", on_terminal=dispose_review,
            retry_backup=True)

        def observe_new_version(record):
            if (state["selected"] == record["id"] and state["selected_version"] is not None
                    and record["version"] > (state["newer_version"] or state["selected_version"])):
                state["newer_version"] = record["version"]
                if state["update_button"] is not None:
                    state["update_button"]()
                mutation.note(L("申請已更新。請重新核對，已填寫的資料會保留。",
                    "This request has a newer version. Your input is retained. Review the current record again."))

        def focus_review():
            ui.context.client.run_javascript("""requestAnimationFrame(() => {
                const title = document.querySelector('[data-testid="head-availability-person"]');
                if (!title) return;
                title.focus({preventScroll: true});
                if (matchMedia("(max-width: 900px)").matches) title.scrollIntoView({block:"start"});
            })""")

        async def open_review(record):
            if state["saving"] or mutation.blocked():
                return
            observe_new_version(record)
            same_request = state["selected"] == record["id"]
            same_version = same_request and state["selected_version"] == record["version"]
            if same_request and record["version"] < (state["newer_version"] or state["selected_version"]):
                mutation.note(L("請更新申請列表，或按「重新核對影響」查看最新資料。",
                    "Refresh the list or review impacts again to read the current request version."))
                return
            if not same_version and ((state["reason"] is not None and state["reason"].value)
                    or (state["coordination"] and state["coordination"].dirty())):
                mutation.note(L("已保留你填寫的原因及所選安排。請先核對或清除這些資料，再開啟另一份申請。",
                    "The previous reason and coordination choices are retained. Review or clear that input before opening another request or version."))
                return
            state["opening"] += 1
            opening = state["opening"]
            try:
                preview = await run.io_bound(lambda: portal.preview_availability_decision(record["id"], expected_version=record["version"])) if record["status"] == "pending" else None
            except PermissionError:
                mutation.deny()
                return
            except Exception:
                if mutation.alive() and opening == state["opening"]:
                    mutation.note(L("申請或權限可能已有更改，請更新申請列表後再試。", "Review unavailable: the request or authorization may have changed. Refresh the list."))
                return
            if state["saving"] or mutation.blocked() or opening != state["opening"]:
                return
            if same_version and state["reason"] is not None:
                focus_review()
                return
            if state["coordination"] is not None:
                state["coordination"].dispose()
            panel.clear()
            state.update(selected=record["id"], selected_version=record["version"], newer_version=None,
                         reason=None, coordination=None, update_button=None)
            with panel:
                ui.label(record["name"]).classes("text-lg font-semibold").props(
                    "role=heading aria-level=2 tabindex=-1 data-testid=head-availability-person")
                _record_details(record)
                focus_review()
                if preview is None:
                    return
                review_heading(L('影響核對', 'Review impact'))
                evidence = ui.column().classes("w-full gap-2")
                def draw_evidence():
                    evidence.clear()
                    with evidence:
                        if preview.get("scope"):
                            render_dated_impact(preview)
                        else:
                            effective_comparison(preview["current"], preview["after"], days_label)
                            render_affected(preview["affected"], passive=False)
                draw_evidence()
                review_heading(L('審批決定', 'Decision'))
                def choices():
                    options = {"approve": L("批准，保留已發布的當值", "Approve and keep published duties")
                                if preview["affected"] else L("批准", "Approve")}
                    if preview["affected"]:
                        options["coordinate"] = L("逐項協調安排後批准", "Resolve affected duties and approve")
                    options["reject"] = L("不批准", "Decline")
                    return options
                choice = ui.radio(choices(), value=None).classes("w-full sy-member-review-choice").props("data-testid=head-availability-decision")
                coordination_panel = ui.column().classes("w-full gap-3")
                coordinated = None
                reason = ui.textarea(L("決定原因（選填）", "Decision reason (optional)")).classes("w-full").props("autogrow maxlength=1000 data-testid=head-availability-reason")
                state["reason"] = reason
                command = {"intent": None, "id": None}
                def update_button():
                    if not mutation.alive() or button.is_deleted or state["selected"] != record["id"]:
                        return
                    complete = choice.value in {"approve", "coordinate", "reject"}
                    if choice.value == "coordinate":
                        try:
                            complete = complete and coordinated is not None and coordinated.intent() is not None and not any(row["loading"] for row in coordinated.rows)
                        except ValueError:
                            complete = False
                        if coordinated and coordinated.reviewed:
                            button.set_text(L("確認批准並更新更表", "Approve and update roster") if coordinated.reviewed["changedPublications"]
                                            else L("確認批准並保留原安排", "Approve and keep existing duties"))
                        else:
                            button.set_text(L("核對整組協調", "Review all coordinated changes"))
                    else:
                        button.set_text(L("確認此決定", "Confirm this decision"))
                    button.set_enabled(complete and state["newer_version"] is None
                                       and not state["saving"] and not mutation.blocked())
                def mode_changed():
                    nonlocal coordinated
                    if not mutation.alive() or choice.is_deleted or mutation.blocked():
                        return
                    if choice.value == "coordinate" and coordinated is None:
                        with coordination_panel:
                            coordinated = CoordinationEditor(portal, record, preview, changed=update_button, owner=mutation)
                        state["coordination"] = coordinated
                    coordination_panel.set_visibility(choice.value == "coordinate")
                    update_button()
                def reason_changed():
                    if not mutation.alive() or mutation.blocked():
                        return
                    if coordinated:
                        coordinated.invalidate()
                    update_button()
                async def refresh_preview():
                    nonlocal preview
                    if state["saving"] or mutation.blocked() or state["selected"] != record["id"]:
                        return
                    state["saving"] = True
                    try:
                        current = await run.io_bound(portal.head_availability_request, record["id"])
                        if not mutation.alive() or state["selected"] != record["id"]:
                            return
                        if current["version"] != record["version"]:
                            state["saving"] = False
                            await open_review(current)
                            return
                        latest = await run.io_bound(lambda: portal.preview_availability_decision(record["id"], expected_version=record["version"]))
                        if (not mutation.alive() or state["selected"] != record["id"]
                                or state["newer_version"] is not None):
                            return
                        preview = latest
                        command.update(intent=None, id=None)
                        draw_evidence()
                        options = choices()
                        choice.set_options(options, value=choice.value if choice.value in options else None)
                        if coordinated:
                            coordinated.refresh(preview)
                        mutation.note(L("已更新核對資料；原因保留，尚未儲存決定。", "Review refreshed; reason retained and no decision saved."))
                    except PermissionError:
                        mutation.deny()
                    except Exception:
                        mutation.note(L("未能重新核對，已保留你填寫的原因。請更新列表，查看申請是否已處理。", "Refresh unavailable; reason retained. Refresh the list to check for a prior decision."))
                    finally:
                        state["saving"] = False
                        update_button()
                async def decide():
                    if (state["saving"] or mutation.blocked() or button.is_deleted
                            or state["selected"] != record["id"] or state["newer_version"] is not None):
                        return
                    decision, why = choice.value, (reason.value or "").strip()
                    if decision not in {"approve", "coordinate", "reject"} or len(why) > 1000:
                        mutation.note(L("請明確選擇決定。原因可選填，上限 1,000 字。", "Choose a decision. Any reason must be at most 1000 characters."))
                        return
                    state["saving"] = True
                    for control in (button, choice, reason):
                        control.disable()
                    if coordinated:
                        coordinated.set_busy(True)
                    try:
                        if decision == "coordinate" and not coordinated.reviewed:
                            await coordinated.review()
                            if mutation.alive():
                                mutation.note(L("整組核對完成；尚未儲存，請確認下方前後安排。", "Full review ready; not saved. Check the before/after assignments before confirming."))
                            return
                        reviewed = coordinated.reviewed if decision == "coordinate" else preview
                        fingerprint = reviewed["fingerprint"]
                        resolutions = coordinated.intent() if decision == "coordinate" else None
                        intent = (decision, why, fingerprint)
                        if command["intent"] != intent:
                            command.update(intent=intent, id=f"availability-decision:{uuid4().hex}")

                        async def presented(result):
                            if result["backupStatus"] == "pending":
                                for control in (button, choice, reason):
                                    control.disable()
                                if coordinated:
                                    coordinated.set_busy(True)
                                receipt.run_method("focus")
                                return
                            if coordinated:
                                coordinated.dispose()
                            state.update(selected=None, selected_version=None, newer_version=None,
                                         reason=None, coordination=None, update_button=None)
                            panel.clear()
                            receipt_return.clear()
                            with receipt_return:
                                render_inbox_receipt_return(inbox, result)
                            await show_queue(1)
                            if mutation.alive():
                                (receipt if inbox else filters).run_method("focus")

                        await mutation.submit(portal.decide_availability, (record["id"],), dict(
                            expected_version=record["version"], approve=decision != "reject", reason=why,
                            published_action="COORDINATE" if decision == "coordinate" else "KEEP_EXISTING" if decision == "approve" else None,
                            preview_fingerprint=fingerprint, command_id=command["id"], resolutions=resolutions),
                            expected={"kind": "decision", "review": reviewed}, after=presented, result_path=None)
                    except PermissionError:
                        mutation.deny()
                    except Exception:
                        mutation.note(L("整組核對未能完成；選擇與原因保留，請重新核對。", "Full review unavailable; choices and reason retained. Review again."))
                    finally:
                        state["saving"] = False
                        if not mutation.pending_backup():
                            mutation.controls((button, choice, reason), submit=(button,))
                        if coordinated:
                            coordinated.set_busy(mutation.blocked())
                        update_button()
                button = ui.button(L("確認此決定", "Confirm this decision"), on_click=decide).props("data-testid=head-availability-save")
                state["update_button"] = update_button
                choice.on_value_change(lambda _: mode_changed())
                reason.on_value_change(lambda _: reason_changed())
                update_button()
                ui.button(L("重新核對影響", "Refresh impact, retain reason"), on_click=refresh_preview).props("flat data-testid=head-availability-refresh-preview")

        async def show_queue(page=1, snapshot=None):
            if not mutation.alive() or mutation.unresolved():
                return
            state["sequence"] += 1
            sequence = state["sequence"]
            status = filters.value
            try:
                result = snapshot if snapshot is not None else await run.io_bound(portal.head_availability_request_page, page=page, status=status)
            except PermissionError:
                mutation.deny()
                return
            except Exception:
                if mutation.alive() and sequence == state["sequence"]:
                    mutation.note(L("未能更新列表，已保留你填寫的資料。", "List refresh failed; current input retained."))
                return
            if not mutation.alive() or sequence != state["sequence"]:
                return
            if state["selected"] is None:
                mutation.projection_loaded()
            queue.clear()
            with queue:
                for row in result["items"]:
                    observe_new_version(row)
                    with ui.column().classes('head-review-record').props('data-testid=head-availability-record'):
                        request_context(row, days_label)
                        if (row.get("scope") or {}).get("restriction"):
                            ui.label(restriction_label(row)).classes("font-medium whitespace-pre-line")
                        ui.label(_request_status(row)).classes('font-medium')
                        ui.button(L('核對申請', 'Review request'), on_click=lambda row=row: open_review(row)).props(
                            "outline data-testid=head-availability-open").classes("min-h-11")
                if not result["items"]:
                    ui.label(L('目前沒有待審核申請。可切換「全部紀錄」查看已處理的申請。', 'No pending requests. Select All records to view handled requests.') if status == 'pending' else
                        L('目前沒有可查看的紀錄。', 'No records are available to view.') if status == 'all' else
                        L('沒有符合此狀態的紀錄；可切換其他狀態。', 'No records match this status. Select another status.')).props(
                            "role=status tabindex=-1 data-testid=head-availability-history-empty")
                _pager(result, show_queue, prefix="head-availability-history", alive=mutation.alive)
        filters.on_value_change(lambda _: show_queue(1))
        await show_queue(snapshot=initial)
        if request_id is not None and mutation.alive():
            view = state["sequence"], state["opening"]
            try:
                record = await run.io_bound(portal.head_availability_request, request_id)
            except PermissionError:
                mutation.deny()
            except ValueError:
                if mutation.alive() and view == (state["sequence"], state["opening"]):
                    mutation.note(L("未能開啟這份申請，請從列表選擇。",
                        "The request ID is invalid. Choose an application from the list."))
            except Exception:
                if mutation.alive() and view == (state["sequence"], state["opening"]):
                    mutation.note(L("未能讀取指定申請。請重新載入，或從原列表核對。",
                        "Could not load the selected request. Reload or use the request list."))
            else:
                if mutation.alive() and view == (state["sequence"], state["opening"]):
                    await open_review(record)


def _scheduling_receipt(result, attempt):
    from roster_core.command_backup_policy import receipt_backup_valid
    values = attempt['kwargs']
    return (receipt_backup_valid(result) and result.get('operation') == 'head_scheduling_changed'
            and result.get('commandId') == values['command_id'] and result.get('personId') == attempt['args'][0]
            and type(result.get('replayed')) is bool
            and result.get('scheduling') == dict(membershipId=values['membership_id'],
                revision=values['expected_revision'] + 1, paused=values['paused']))


def _scheduling_owner(main):
    message = ui.label(L("暫停編更後，帳戶及已發布的當值不變。",
                         "Pausing affects new duties only. Accounts and published duties stay unchanged.")).props(
        "role=status aria-live=polite tabindex=-1 data-testid=head-scheduling-result")
    return MemberMutation(main, message, describe=lambda result: "", concise=True, validator=_scheduling_receipt,
                          retry_backup=True, test_id="head-availability-directory")


def _scheduling_action(portal, owner, person, name, refresh):
    state = person['scheduling']
    paused = state['paused']
    title = L("恢復編更", "Resume") if paused else L("暫停編更", "Pause")

    def describe(result):
        if result['scheduling']['paused']:
            return L(f"{name} 已暫停編更。", f"{name} · Scheduling paused.")
        return L(f"{name} 已恢復編更。", f"{name} · Scheduling resumed.")

    async def change():
        if owner.blocked() or button.is_deleted:
            return

        async def updated(_receipt):
            buttons = await refresh()
            if owner.alive() and buttons is not None:
                # A resumed member may disappear from the paused-only list.
                target = buttons.get(person["id"], owner.receipt)
                owner.client.run_javascript(f"""requestAnimationFrame(() => {{
                    if (document.activeElement === document.body)
                        document.getElementById({target.html_id!r})?.focus();
                }})""")

        button.disable()
        owner.describe = describe
        try:
            await owner.submit(portal.set_head_scheduling_paused, (person['id'],), dict(
                membership_id=state['membershipId'], expected_revision=state['revision'],
                paused=not paused, command_id=str(uuid4())), expected=None, result_path=None, after=updated)
            if owner.did_not_commit():
                await refresh()
        finally:
            if owner.alive() and not button.is_deleted:
                button.set_enabled(not owner.blocked())

    if paused:
        ui.label(L("已暫停", "Paused")).classes("head-scheduling-status").props("data-testid=head-scheduling-paused")
    button = ui.button(title, on_click=change).props(
        "no-caps data-testid=head-scheduling-toggle " + ("outline" if paused else "flat"))
    button.props["aria-label"] = L(f"{title} · {name}", f"{title} scheduling · {name}")
    return button


@ui.page("/members/head/availability/manage")
async def head_availability_directory():
    with surface(L("可當值日管理", "Availability management")) as main:
        review_chrome(main, None, ())
        try:
            portal = get_member_portal()
            initial = await run.io_bound(portal.head_availability_people)
        except PermissionError:
            ui.label(L("此操作需要有效的 Head 授權。", "Active Head authorization is required.")).props("role=alert")
            return
        if main.is_deleted:
            return
        render_head_availability_tasks(main, 'people', blocked=lambda:
            not lifetime.alive() or lifetime.navigation_locked())

        async def batch_dates():
            from nicegui_app.ui.head_dated_batch import open_head_dated_batch
            await open_head_dated_batch(portal, lifetime)

        with ui.row().classes("head-review-search w-full items-center gap-2"):
            search = ui.input(L("搜尋姓名或班別", "Search name or class")).props(
                "clearable maxlength=100 enterkeyhint=search data-sy-browse-only data-testid=head-availability-search")
            ui.button(L("搜尋", "Search"), on_click=lambda: refresh()).props("outline no-caps")
            paused_filter = ui.checkbox(L("只看已暫停", "Paused only"), on_change=lambda: refresh()).props(
                "data-sy-browse-only data-testid=head-paused-only")
        with ui.row().classes("head-scheduling-tools w-full items-center gap-2"):
            ui.button(L('為多位成員設定日期', 'Set dates for several members'), icon='date_range', on_click=batch_dates).props(
                'flat no-caps data-testid=head-date-batch-open')
            ui.link(L("可當值日說明", "Availability help"), "/members/help#availability")
        lifetime = _scheduling_owner(main)
        displayed = None
        results = ui.element('div').classes('head-review-people')

        async def refresh(page=1):
            return await load(page, paused_only=paused_filter.value)

        attach_suggestions(search, lambda term: [row["name"] for row in portal.head_availability_people(
            query=term, paused_only=paused_filter.value)["items"]], submit=lambda: refresh(), active=lambda: lifetime.alive() and not lifetime.navigation_locked())
        sequence = 0

        async def load(page=1, snapshot=None, *, paused_only=False):
            nonlocal sequence
            if not lifetime.alive():
                return
            sequence += 1
            current = sequence
            query = search.value or ""
            try:
                data = snapshot if snapshot is not None else await run.io_bound(
                    portal.head_availability_people, query=query, page=page, paused_only=paused_only)
            except PermissionError:
                lifetime.deny()
                return
            except Exception:
                if lifetime.alive() and current == sequence:
                    lifetime.note(L("未能更新名單，請再按「搜尋」。", "Could not refresh the list. Select Search again."))
                return
            if not lifetime.alive() or current != sequence:
                return
            buttons = render(data, paused_only)
            lifetime.projection_loaded()
            return buttons

        def render(data, paused_only):
            nonlocal displayed
            # A filter can return the very same people. Keep their focused controls intact.
            if displayed == data and data["items"]:
                return
            displayed = data
            buttons = {}
            results.clear()
            with results:
                for person in data["items"]:
                    label = person_label(person["name"], person["className"], match_code=person.get("matchCode"))
                    with ui.element("div").classes("head-scheduling-row").props("data-testid=head-scheduling-row"):
                        ui.link(label, f"/members/head/availability/manage/{person['id']}").classes(
                            "min-h-11 flex items-center head-review-person-link")
                        buttons[person["id"]] = _scheduling_action(
                            portal, lifetime, person, label, lambda: refresh(data["page"]))
                _pager(data, refresh, prefix="head-availability-people", alive=lifetime.alive,
                       empty=L("沒有符合條件的已暫停成員。", "No paused members match.") if paused_only else
                             L("找不到符合的人員，請試用其他姓名。", "No one matches. Try another name."))
            return buttons

        search.on("clear", lambda: refresh())
        await load(snapshot=initial)


@ui.page("/members/head/availability/manage/{person_id}")
async def head_availability_person(person_id: str):
    with surface(L("Head 更改可當值日", "Change a member’s availability")) as main:
        review_chrome(main, None, ())
        try:
            portal = get_member_portal()
            person = await run.io_bound(lambda: portal.head_person_availability(person_id))
        except (PermissionError, WorkflowConflictError):
            ui.label(L("未能開啟這位成員的可當值日。請核對 Head 權限及成員名單。", "Could not open this member’s availability. Check Head access and the team list.")).props("role=alert")
            return
        if main.is_deleted:
            return
        name = person_label(person["name"], person.get("className", ""), match_code=person.get("matchCode"))
        ui.label(name + L(" · 更改可當值日", " · change availability")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        render_page_shortcuts((
            (L("返回人員可當值日", "Back to people's availability"), "/members/head/availability/manage"),
            (L("審核與紀錄", "Reviews and history"), "/members/head/availability"),
        ), label=L("可當值日相關入口", "Availability shortcuts"))
        owner = _scheduling_owner(main)
        scheduling = ui.element("div").classes("head-scheduling-row")

        async def refresh_scheduling(snapshot=None):
            current = snapshot or await run.io_bound(portal.head_person_availability, person_id)
            if not owner.alive():
                return
            scheduling.clear()
            with scheduling:
                ui.label(L("新當值安排", "New duties")).classes("head-scheduling-title")
                button = _scheduling_action(portal, owner, current, name, refresh_scheduling)
            owner.projection_loaded()
            return {current["id"]: button}

        await refresh_scheduling(person)
        questionnaire = person.get('questionnaire', {})
        if questionnaire.get('managed'):
            confirmed = _confirmed_weekdays(person)
            weekly = days_label(confirmed) if confirmed is not None else L('尚未確認', 'Not yet confirmed')
            ui.label(L('每週可當值日：', 'Weekly availability: ') + weekly).props(
                'data-testid=head-managed-effective')
            review_heading(L('透過問卷更改可當值日', 'Update availability by questionnaire'))
            if questionnaire.get('state') == 'application_pending':
                ui.label(L('已收到更改，請到「問卷進度」核對。', 'Review the requested changes in Questionnaire progress.'))
            else:
                ui.label(L('請成員在問卷更改每週可當值日。收到回覆後，請到「問卷進度」核對及套用。',
                    'Ask the member to update their weekly availability in the questionnaire. Review and apply their reply in Questionnaire progress.'))
            ui.link(L('查看問卷進度', 'Open collection progress'),
                '/members/head/availability-collections/' + questionnaire['collectionId'])
            return
        with ui.column().classes("w-full gap-2 member-availability-editor"):
            AvailabilityEditor(portal, person, protected=main, person_id=person_id)
        ui.label(L("如需互調，請另行取得雙方同意。", "Ask both Study Prefects before arranging a swap.")).classes("text-sm")
