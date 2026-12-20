"""Daily planning UI over existing draft generation, receipts and authority."""
from dataclasses import dataclass
from uuid import uuid4

from nicegui import run, ui
from roster_core.dated_draft import DraftError
from roster_core.policy_settings import PolicyVersionConflict
from roster_policy.configurable import row_for_seat
from nicegui_app.services.daily_assist import DailySelectionError
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowMaintenanceError
from nicegui_app.ui.components import bind_dialog_keyboard, dialog
from nicegui_app.ui.daily_assist_controls import DailyAssistControls
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from nicegui_app.ui.roster_ui_common import L, run_roster_action, show_command_reference, show_receipt


@dataclass(frozen=True)
class SelectionRejected:
    reason: str


def guarded_selection(call):
    # These errors arise at existing pre-commit validation/admission boundaries.
    # Unclassified errors remain with the existing unknown/recovery path.
    try:
        return call()
    except (DailySelectionError, DraftError, PolicyVersionConflict, WorkflowConflictError, WorkflowMaintenanceError, PermissionError) as error:
        return SelectionRejected(str(error))


def selection_description():
    return L("固定人選仍須符合當日當值要求。隨機選人會考慮過往當值，重新開頁不會重選。",
             "Fixed choices must meet the requirements for that date. Random selection takes earlier duties into account. Reopening the page keeps the existing choices.")


def dispose_sheet(owner):
    owner.delete()
    # Explicit logical-trigger focus is needed on touch browsers, where clicking
    # the trigger does not necessarily make it the active element for Quasar.
    ui.run_javascript("document.querySelector('[data-testid=dated-daily-assist]')?.focus({preventScroll:true})")


def assignment_diff(before, after):
    from nicegui_app.ui.business_labels import display_business_name
    old = {cell.key: cell for cell in before.cells}
    changed = []
    for cell in after.cells:
        previous = old.get(cell.key)
        if previous is None or (previous.prefect_id, previous.state) != (cell.prefect_id, cell.state):
            row = row_for_seat(after.schedule, cell.key)
            title = display_business_name(row.business, row.business_name, custom_display=row.custom_display)
            changed.append(f"{date_range_text(cell.key.duty_date, cell.key.duty_date)} · {title} · {L(f'第 {cell.key.seat_index} 項', f'Duty {cell.key.seat_index}')}: "
                           f"{previous.prefect_name or '—' if previous else '—'} → {cell.prefect_name or '—'}")
    return "\n".join(changed) or L("安排沒有改變。", "No assignment changes.")


async def read_save_result(workflow, command):
    try:
        result = await run.io_bound(lambda: workflow.dated_draft_command_result(command_id=command))
    except Exception:
        return None
    return result if result is not None and result.command_id == command else None


def offer_receipt_recovery(workflow, command, parent_slot, *, editor=None, reviewed=None, generation=None, refresh=None, on_resolved=None):
    """Keep each unresolved identity outside the disposable selection sheet."""
    with parent_slot:
        pending = ui.label().classes("sy-dated-receipt w-full").props("role=status")
        pending.set_visibility(on_resolved is None)
        if on_resolved is None:
            pending.set_text(L("尚未確認是否已儲存。", "Save not yet confirmed."))
            show_command_reference(pending, command)
        reading = [False]
        async def recover():
            if reading[0] or button.is_deleted:
                return
            reading[0] = True
            button.disable()
            try:
                result = await read_save_result(workflow, command)
            finally:
                reading[0] = False
                if not button.is_deleted:
                    button.enable()
            if pending.is_deleted:
                return
            if result is None:
                pending.set_visibility(True)
                pending.set_text(L("暫時查不到儲存結果。請稍後再查，或按原有選擇重試。",
                                   "Save result unavailable. Check again later or retry with the same choices."))
                return
            if on_resolved is not None:
                on_resolved(result)
                return
            button.delete()
            show_receipt(pending, result)
            if (editor is not None and not editor.saving and not editor.dirty
                    and editor.snapshot == reviewed and editor.generation == generation
                    and result.snapshot.schedule_id == reviewed.schedule_id and result.snapshot.version == reviewed.version + 1):
                editor.finish(result)
                refresh()
            else:
                pending.set_text(pending.text + "\n" + L("請核對草稿版本；目前輸入未被取代。", "Review the draft version; current inputs were not replaced."))
        button = ui.button(L("查閱儲存結果", "Check save result"), on_click=recover).props("outline no-caps data-testid=daily-assist-recover")


async def open_generation_choices(workflow, schedule, choices, on_apply):
    people = await run.io_bound(lambda: workflow.cp_people_choices(only_assist=True, dates=schedule.dates))
    with ui.element("div").classes("hidden") as lifetime_owner, dialog(title=L("選擇每日 Duty Supervisor 人選", "Choose daily Duty Supervisor assignees"), description=selection_description(), presentation="sheet", test_id="daily-assist-dialog") as modal:
        controls = DailyAssistControls(schedule, choices, people)
        status = ui.label().props("role=status aria-live=polite data-testid=daily-assist-status")
        capturing = [False]
        async def apply():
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
            modal.close()
        with ui.row().classes("w-full items-center gap-2 mt-3"):
            ui.button(L("保留選擇，返回生成", "Keep choices for generation"), on_click=apply).props("data-testid=daily-assist-keep")
            ui.button(L("取消本次修改", "Cancel these changes"), on_click=modal.close).props("flat")
    bind_dialog_keyboard(modal)
    modal.on("hide", lambda: dispose_sheet(lifetime_owner))
    modal.open()


async def open_daily_editor(workflow, editor, receipt, refresh):
    if editor.dirty or editor.saving or editor.recovery_pending:
        receipt.set_text(L("請先儲存本頁修改，並處理待修復備份。", "Save page edits and resolve pending backup repair first."))
        return
    reviewed, generation = editor.snapshot, editor.generation
    people = await run.io_bound(lambda: workflow.cp_people_choices(only_assist=True, dates=reviewed.draft.schedule.dates))
    if editor.snapshot != reviewed or editor.generation != generation or editor.saving:
        return
    with ui.element("div").classes("hidden") as lifetime_owner, dialog(title=L("每日選擇與重新生成", "Daily choices and regeneration"), description=selection_description(),
                consequence=L("確認會儲存選擇並重排未鎖定安排；其他日期的人選亦可能改變。完成後會列出實際差異。", "Confirming saves choices and regenerates unlocked assignments. People on other dates may change; the actual diff is shown afterwards."),
                presentation="sheet", test_id="daily-assist-dialog") as modal:
        controls = DailyAssistControls(reviewed.draft.schedule, reviewed.draft.assist_choices, people, cells=reviewed.draft.cells, saved=True)
        status = ui.label().classes("sy-dated-receipt").props("role=status aria-live=polite data-testid=daily-assist-status")
        intent = [None]
        capturing, dispatched = [False], [False]
        unresolved = {}

        def settle(result):
            if result is _OPERATION_FAILED and not dispatched[0]:
                result = SelectionRejected(L("操作未送出；請等候進行中的操作。", "Not submitted; wait for the operation already in progress."))
            committed = result is not _OPERATION_FAILED and not isinstance(result, SelectionRejected) and result is not None
            editor.finish(result if committed else None)
            if receipt.is_deleted:
                return
            if committed:
                prompt = unresolved.pop(result.command_id, None)
                if prompt is not None and not prompt.is_deleted:
                    prompt.delete()
                show_receipt(receipt, result)
                receipt.set_text(receipt.text + "\n" + assignment_diff(reviewed.draft, result.snapshot.draft))
                if not modal.is_deleted:
                    modal.close()
            elif not modal.is_deleted:
                command = intent[0][1]
                if isinstance(result, SelectionRejected) and command not in unresolved:
                    status.set_text(L("已拒絕，未儲存。固定選擇及原草稿保留；請核對當值資格、請假、其他當值、鎖定及草稿版本。", "Rejected; not saved. Fixed choices and the original draft remain. Review eligibility, leave, occupancy, locks and version.") + "\n" + result.reason)
                else:
                    status.set_text(L("尚未確認是否已儲存。已保留你的選擇。", "Save not yet confirmed. Your choices are kept."))
                    close.set_text(L("關閉", "Close"))
                    if command not in unresolved:
                        with receipt.parent_slot:
                            prompt = unresolved[command] = ui.column().classes("w-full gap-1")
                        offer_receipt_recovery(workflow, command, prompt.default_slot, editor=editor,
                                               reviewed=reviewed, generation=generation, refresh=refresh)
                checking = command in unresolved
                lookup.set_visibility(checking)
                if checking:
                    confirm.props("outline")
                else:
                    confirm.props(remove="outline")
                lookup.enable()
                controls.set_busy(False)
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
                result = await read_save_result(workflow, command)
                settle(result)
                if result is None and not status.is_deleted:
                    status.set_text(L("暫時查不到結果。可稍後再查，或按原有選擇重試。",
                                      "No result yet. Check again later or retry with the same choices."))
                return
            dispatched[0] = False
            def work():
                dispatched[0] = True
                return guarded_selection(lambda: workflow.regenerate_dated_draft(reviewed.schedule_id,
                    expected_version=reviewed.version, command_id=command, assist_choices=submitted_choices))
            await run_roster_action(work, on_settled=settle, progress="generate", conflict_receipt=status)

        with ui.row().classes("w-full items-center gap-2 mt-3") as actions:
            lookup = ui.button(L("查閱儲存結果", "Check save result"), on_click=lambda: submit(check_only=True)).props(
                "no-caps data-testid=daily-assist-check")
            lookup.set_visibility(False)
            confirm = ui.button(L("儲存選擇並重新生成", "Save choices and regenerate"), on_click=submit).props("data-testid=daily-assist-save")
            close = ui.button(L("取消本次修改", "Cancel these changes"), on_click=modal.close).props("flat")
    bind_dialog_keyboard(modal, lambda: not editor.saving)
    modal.on("hide", lambda: dispose_sheet(lifetime_owner))
    modal.open()
