"""Daily planning UI over existing draft generation, receipts and authority."""
from dataclasses import dataclass
from uuid import uuid4

from nicegui import run, ui
from roster_core.assist_seats import AssistOwnershipError
from roster_core.dated_draft import DraftError
from roster_core.policy_settings import PolicyVersionConflict
from roster_policy.configurable import row_for_seat
from nicegui_app.services.daily_assist import DailySelectionError
from nicegui_app.services.head_roster_workspace import HeadRosterWorkspace
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowMaintenanceError
from nicegui_app.ui.components import bind_dialog_keyboard, dialog
from nicegui_app.ui.daily_assist_controls import DailyAssistControls
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.page_shared import _OPERATION_FAILED, supervisor_choice_message
from nicegui_app.ui.roster_ui_common import L, read_original_roster_result, run_roster_action, show_command_reference, show_receipt


@dataclass(frozen=True)
class SelectionRejected:
    reason: str | tuple[str, str]
    denied: bool = False
    ownership: AssistOwnershipError | None = None

    def guidance(self):
        if self.ownership is not None:
            return supervisor_choice_message(self.ownership)
        return self.reason if isinstance(self.reason, str) else L(*self.reason)


@dataclass(frozen=True)
class PendingDailyChoice:
    choices: tuple
    source: object
    prompt: object


def guarded_selection(call):
    # These errors arise at existing pre-commit validation/admission boundaries.
    # Unclassified errors remain with the existing unknown/recovery path.
    try:
        return call()
    except PermissionError:
        return SelectionRejected("", denied=True)
    except WorkflowMaintenanceError:
        return SelectionRejected(("暫時未能儲存，請待系統恢復後再試。", "Saving is temporarily unavailable. Try again later."))
    except (PolicyVersionConflict, WorkflowConflictError):
        return SelectionRejected(("請重新載入最新安排，再核對人選。", "Reload the latest arrangements and review your choices."))
    except (DailySelectionError, DraftError) as error:
        if isinstance(error.__cause__, AssistOwnershipError):
            return SelectionRejected("", ownership=error.__cause__)
        return SelectionRejected(("請核對日期及人選，尤其是請假、重複當值或已鎖定的安排。",
                                  "Check the dates and your choices for leave, overlapping duties or locked assignments."))


def selection_description():
    return L("可按日指定人選，其他席位沿用當日規則。",
             "Choose a prefect for any seat or follow the rules for that day.")


def dispose_sheet(owner, *, kept=False):
    owner.delete()
    # Explicit logical-trigger focus is needed on touch browsers, where clicking
    # the trigger does not necessarily make it the active element for Quasar.
    ui.run_javascript("""
        const generate = %s && document.querySelector('[data-testid=dated-generate]:enabled');
        if (generate && generate.getClientRects().length) {
            generate.focus({preventScroll: true});
            generate.scrollIntoView({block: 'center'});
        } else {
            document.querySelector('[data-testid=dated-daily-assist]')?.focus({preventScroll: true});
        }
    """ % ("true" if kept else "false"))


def assignment_diff(before, after):
    from nicegui_app.services.roster_presentation import draft_post_title
    from roster_core.schedule_draft import draft_kind
    old = {cell.key: cell for cell in before.cells}
    changed = []
    for cell in after.cells:
        previous = old.get(cell.key)
        if previous is None or (previous.prefect_id, previous.state) != (cell.prefect_id, cell.state):
            row = row_for_seat(after.schedule, cell.key)
            title = draft_post_title(row, weekly=draft_kind(after) == "weekly")
            changed.append(f"{date_range_text(cell.key.duty_date, cell.key.duty_date)} · {title} · {L(f'第 {cell.key.seat_index} 席', f'Seat {cell.key.seat_index}')}: "
                           f"{previous.prefect_name or '—' if previous else '—'} → {cell.prefect_name or '—'}")
    return "\n".join(changed) or L("安排沒有改變。", "No assignment changes.")


async def read_save_result(workflow, command, reviewed=None):
    def matches(result):
        return (result is not None and result.command_id == command and
                (reviewed is None or (result.snapshot.schedule_id == reviewed.schedule_id
                                       and result.snapshot.version == reviewed.version + 1)))
    def lookup(**kwargs):
        result = workflow.dated_draft_command_result(**kwargs)
        if result is not None and isinstance(workflow, HeadRosterWorkspace):
            workflow.require_current_dates(result.snapshot.draft.schedule.dates)
        return result
    return await read_original_roster_result(lookup, command, matches)


def offer_receipt_recovery(workflow, command, parent_slot, *, on_denied, on_resolved, reviewed=None):
    """Keep each unresolved identity outside the disposable selection sheet."""
    with parent_slot:
        pending = ui.label().classes("sy-dated-receipt w-full").props("role=status")
        pending.set_visibility(reviewed is not None)
        if reviewed is not None:
            pending.set_text(L("尚未確認是否已儲存。", "Save not yet confirmed."))
            show_command_reference(pending, command)
        reading = [False]
        async def recover():
            if reading[0] or button.is_deleted:
                return
            reading[0] = True
            button.disable()
            try:
                result = await read_save_result(workflow, command, reviewed)
            except PermissionError:
                on_denied()
                return
            finally:
                reading[0] = False
                if not button.is_deleted:
                    button.enable()
            if pending.is_deleted:
                return
            if result is None:
                pending.set_visibility(True)
                pending.set_text(L("暫時查不到儲存結果，請稍後再查。",
                                   "No save result yet. Check again later."))
                return
            if reviewed is not None:
                button.delete()
                show_receipt(pending, result)
            if not on_resolved(result) and not pending.is_deleted:
                pending.set_visibility(True)
                pending.set_text(pending.text + "\n" + L("請核對草稿版本，目前輸入未被取代。",
                    "Check the draft version. Your current entries have been kept."))
        button = ui.button(L("查閱儲存結果", "Check save result"), on_click=recover).props("outline no-caps data-testid=daily-assist-recover")


async def _people(workflow, dates):
    people = await run.io_bound(lambda: workflow.cp_people_choices(only_assist=True, dates=dates))
    # The response can arrive after a change of Head or school year.
    if isinstance(workflow, HeadRosterWorkspace):
        await run.io_bound(workflow.require_current_dates, dates)
    return people


async def open_generation_choices(workflow, schedule, choices, on_apply, *, policies):
    people = await _people(workflow, schedule.dates)
    with ui.element("div").classes("hidden") as lifetime_owner, dialog(title=L("每日主管人選", "Daily supervisors"), description=selection_description(), presentation="sheet", test_id="daily-assist-dialog") as modal:
        controls = DailyAssistControls(schedule, choices, people, policies=policies)
        status = ui.label().props("role=status aria-live=polite data-testid=daily-assist-status")
        capturing = [False]
        kept = False
        async def apply():
            nonlocal kept
            if capturing[0]:
                return
            capturing[0] = True
            try:
                proposed = await controls.capture()
                from nicegui_app.services.daily_assist import validate_selection_update
                validate_selection_update(proposed, schedule)
            except (ValueError, TypeError, TimeoutError, RuntimeError):
                if not status.is_deleted:
                    status.set_text(L("選擇未完成或日期已不適用；請保留內容並核對。尚未儲存。", "Choices are incomplete or dates no longer apply. Review the retained inputs; nothing saved."))
                return
            finally:
                capturing[0] = False
            if modal.is_deleted:
                return
            on_apply(proposed)
            kept = True
            modal.close()
        with ui.row().classes("sy-daily-actions w-full items-center gap-2"):
            ui.button(L("保留選擇", "Keep choices"), on_click=apply).props("no-caps data-testid=daily-assist-keep")
            ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat no-caps")
    bind_dialog_keyboard(modal)
    modal.on("hide", lambda: dispose_sheet(lifetime_owner, kept=kept))
    modal.open()


async def open_daily_editor(workflow, editor, receipt, refresh, *, unresolved, on_denied):
    if editor.dirty or editor.saving or editor.recovery_pending:
        receipt.set_text(L("請先儲存本頁修改，並處理待修復備份。", "Save page edits and resolve pending backup repair first."))
        return
    reviewed, generation = editor.snapshot, editor.generation
    people = await _people(workflow, reviewed.draft.schedule.dates)
    if receipt.is_deleted or editor.snapshot != reviewed or editor.generation != generation or editor.saving or editor.dirty:
        return
    previous = next(((item.choices, command) for command, item in unresolved.items()
                     if item.source == reviewed), None)
    with ui.element("div").classes("hidden") as lifetime_owner, dialog(
                title=L("每日主管人選", "Daily supervisors"),
                description=selection_description() if not previous else L("重試會沿用上次提交的人選。", "Retrying uses the same choices."),
                consequence=L("儲存時會重排未鎖定的當值，其他日子的人選也可能改變。", "Saving will reassign unlocked duties, including those on other days."),
                presentation="sheet", test_id="daily-assist-dialog") as modal:
        from roster_core.assist_seats import plan_policy
        policies = ({day: plan_policy(reviewed.draft, day) for day in reviewed.draft.schedule.dates}
                    if reviewed.draft.custom is None else {})
        controls = DailyAssistControls(reviewed.draft.schedule,
            previous[0] if previous else reviewed.draft.assist_choices, people, cells=reviewed.draft.cells, policies=policies,
            saved=True, pending=previous is not None)
        status = ui.label().classes("sy-dated-receipt").props("role=status aria-live=polite data-testid=daily-assist-status")
        intent = [previous]
        capturing, dispatched = [False], [False]

        def deny():
            editor.finish(None)
            if not lifetime_owner.is_deleted:
                lifetime_owner.delete()
            on_denied()

        def check_or_retry():
            controls.show_submitted()
            status.set_text(L("尚未確認是否已儲存，請先查閱結果。",
                              "Check whether your choices were saved."))
            lookup.set_visibility(True)
            confirm.set_text(L("按原有選擇重試", "Retry with the same choices"))
            confirm.props("outline")
            close.set_text(L("關閉", "Close"))

        def settle(result):
            if isinstance(result, SelectionRejected) and result.denied:
                deny()
                return
            if result is _OPERATION_FAILED and not dispatched[0]:
                result = SelectionRejected(L("操作未送出；請等候進行中的操作。", "Not submitted; wait for the operation already in progress."))
            committed = result is not _OPERATION_FAILED and not isinstance(result, SelectionRejected) and result is not None
            editor.finish(result if committed else None)
            if receipt.is_deleted:
                return
            if committed:
                previous_save = unresolved.pop(result.command_id, None)
                if previous_save is not None and not previous_save.prompt.is_deleted:
                    previous_save.prompt.delete()
                show_receipt(receipt, result)
                receipt.set_text(receipt.text + "\n" + assignment_diff(reviewed.draft, result.snapshot.draft))
                if not modal.is_deleted:
                    modal.close()
            elif not modal.is_deleted:
                command = intent[0][1]
                if isinstance(result, SelectionRejected) and command not in unresolved:
                    status.set_text(L("原草稿未有更改。", "The saved draft is unchanged.") + "\n" + result.guidance())
                else:
                    if command not in unresolved:
                        with receipt.parent_slot:
                            prompt = ui.column().classes("w-full gap-1")
                        unresolved[command] = PendingDailyChoice(intent[0][0], reviewed, prompt)
                        def reconcile(value):
                            unresolved.pop(command, None)
                            # Undo can restore the same draft while advancing the UI generation.
                            apply = not (editor.saving or editor.dirty or editor.recovery_pending) and editor.snapshot == reviewed
                            if apply:
                                editor.finish(value)
                            refresh()
                            return apply
                        offer_receipt_recovery(workflow, command, prompt.default_slot, reviewed=reviewed,
                                               on_resolved=reconcile, on_denied=on_denied)
                if command in unresolved:
                    check_or_retry()
                else:
                    controls.set_busy(False)
                lookup.enable()
                confirm.enable()
                close.enable()
                modal.props(remove="persistent")
                ui.run_javascript(f"document.getElementById('{actions.html_id}')?.scrollIntoView({{block:'nearest'}})")
            refresh()

        async def submit(*, check_only=False):
            if capturing[0]:
                return
            if editor.dirty or editor.saving or editor.snapshot != reviewed or editor.generation != generation:
                status.set_text(L("草稿已改變；請關閉並重新核對。", "The draft changed; close and review again."))
                return
            capturing[0] = True
            try:
                if intent[0] and intent[0][1] in unresolved:
                    proposed = intent[0][0]
                else:
                    proposed = await controls.capture()
            except (ValueError, TypeError, TimeoutError, RuntimeError):
                if not status.is_deleted:
                    status.set_text(L("未能讀取完整選擇；請核對固定人員，尚未提交。", "Could not read complete choices; review Fixed people. Nothing submitted."))
                return
            finally:
                capturing[0] = False
            if modal.is_deleted or editor.dirty or editor.saving or editor.snapshot != reviewed or editor.generation != generation:
                return
            if check_only and (intent[0] is None or intent[0][0] != proposed):
                status.set_text(L("選擇已改動。請在關閉後查閱上次的儲存結果。", "Your choices have changed. Close to check the previous save."))
                return
            if intent[0] is None or intent[0][0] != proposed:
                intent[0] = (proposed, f"daily-assist:{uuid4().hex}")
            editor.saving = True
            controls.set_busy(True)
            confirm.disable()
            lookup.disable()
            close.disable()
            modal.props("persistent")
            refresh()
            submitted_choices, command = intent[0]
            if check_only:
                status.set_text(L("正在查閱儲存結果…", "Checking the save result…"))
                try:
                    result = await read_save_result(workflow, command, reviewed)
                except PermissionError:
                    deny()
                    return
                settle(result)
                if result is None and not status.is_deleted:
                    status.set_text(L("暫時查不到結果。可稍後再查，或按原有選擇重試。",
                                      "No result yet. Check again later or retry with the same choices."))
                return
            dispatched[0] = False
            def work():
                dispatched[0] = True
                result = guarded_selection(lambda: workflow.regenerate_dated_draft(reviewed.schedule_id,
                    expected_version=reviewed.version, command_id=command, assist_choices=submitted_choices))
                if isinstance(workflow, HeadRosterWorkspace) and not isinstance(result, SelectionRejected):
                    try:
                        workflow.require_current_dates(reviewed.draft.schedule.dates)
                    except PermissionError:
                        return SelectionRejected("", denied=True)
                return result
            await run_roster_action(work, on_settled=settle, progress="generate", conflict_receipt=status)

        with ui.row().classes("w-full items-center gap-2 mt-3") as actions:
            lookup = ui.button(L("查閱儲存結果", "Check save result"), on_click=lambda: submit(check_only=True)).props(
                "no-caps data-testid=daily-assist-check")
            lookup.set_visibility(False)
            confirm = ui.button(L("儲存選擇並重新生成", "Save choices and regenerate"), on_click=submit).props("no-caps data-testid=daily-assist-save")
            close = ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat no-caps")
        if previous:
            check_or_retry()
    bind_dialog_keyboard(modal, lambda: not editor.saving)
    modal.on("hide", lambda: dispose_sheet(lifetime_owner))
    modal.open()
