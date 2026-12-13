"""Daily planning UI over existing draft generation, receipts and authority."""
from dataclasses import dataclass
from uuid import uuid4

from nicegui import run, ui
from roster_core.dated_draft import DraftError
from roster_core.policy_settings import PolicyVersionConflict
from roster_policy.configurable import row_for_seat
from nicegui_app.services.daily_assist import DailySelectionError
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowMaintenanceError
from nicegui_app.ui.components import dialog
from nicegui_app.ui.daily_assist_controls import DailyAssistControls
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from nicegui_app.ui.roster_ui_common import L, run_roster_action, show_receipt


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


def bind_sheet_keyboard(modal, can_close=lambda: True):
    # Quasar 2.18.5's shared Escape/focus guards only register on desktop.
    # A component-owned DOM event also serves hardware keyboards on touch UAs.
    def escape():
        if not modal.is_deleted and can_close():
            modal.close()
    modal.on("keydown", escape, js_handler=f"""event => {{
        if (event.isComposing || event.defaultPrevented) return;
        if (event.key === 'Escape') {{ event.preventDefault(); event.stopPropagation(); emit(); return; }}
        if (event.key !== 'Tab') return;
        const node = document.getElementById('c{modal.id}');
        if (!node) return;
        const items = Array.from(node.querySelectorAll('button,input,select,textarea,a[href],[tabindex]'))
          .filter(e => !e.matches(':disabled') && e.getAttribute('aria-disabled') !== 'true'
            && e.tabIndex >= 0 && e.getClientRects().length);
        const first = items[0], last = items.at(-1);
        if (!first) {{event.preventDefault(); return;}}
        if (event.shiftKey && (document.activeElement === first || !items.includes(document.activeElement))) {{event.preventDefault(); last.focus();}}
        else if (!event.shiftKey && (document.activeElement === last || !items.includes(document.activeElement))) {{event.preventDefault(); first.focus();}}
    }}""")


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


def offer_receipt_recovery(workflow, command, receipt, *, editor=None, reviewed=None, generation=None, refresh=None, on_resolved=None):
    """Keep each unresolved identity outside the disposable selection sheet."""
    with receipt.parent_slot:
        pending = ui.label(L("待核對指令：", "Unresolved command: ") + command).classes("sy-dated-receipt")
        reading = [False]
        async def recover():
            if reading[0]:
                return
            reading[0] = True
            button.disable()
            try:
                result = await run.io_bound(lambda: workflow.dated_draft_command_result(command_id=command))
            except Exception:
                result = None
            finally:
                reading[0] = False
                if not button.is_deleted:
                    button.enable()
            if pending.is_deleted:
                return
            if result is None:
                pending.set_text(command + "\n" + L("未能確認是否已儲存。請先查閱結果，或重試同一組選擇。", "The save outcome is still unknown. Check again or retry the same choices."))
                return
            show_receipt(pending, result)
            if on_resolved is not None:
                on_resolved(result)
            if (editor is not None and not editor.saving and not editor.dirty
                    and editor.snapshot == reviewed and editor.generation == generation
                    and result.snapshot.schedule_id == reviewed.schedule_id and result.snapshot.version == reviewed.version + 1):
                editor.finish(result)
                refresh()
            else:
                pending.set_text(pending.text + "\n" + L("請核對草稿版本；目前輸入未被取代。", "Review the draft version; current inputs were not replaced."))
        button = ui.button(L("查閱此指令收據", "Check this command receipt"), on_click=recover).props("outline data-testid=daily-assist-recover")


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
        ui.button(L("保留選擇，返回生成", "Keep choices for generation"), on_click=apply).props("data-testid=daily-assist-keep")
        ui.button(L("取消本次修改", "Cancel these changes"), on_click=modal.close).props("flat")
    bind_sheet_keyboard(modal)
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
        unresolved = set()

        def settle(result):
            if result is _OPERATION_FAILED and not dispatched[0]:
                result = SelectionRejected(L("操作未送出；請等候進行中的操作。", "Not submitted; wait for the operation already in progress."))
            committed = result is not _OPERATION_FAILED and not isinstance(result, SelectionRejected) and result is not None
            editor.finish(result if committed else None)
            if receipt.is_deleted:
                return
            if committed:
                show_receipt(receipt, result)
                receipt.set_text(receipt.text + "\n" + assignment_diff(reviewed.draft, result.snapshot.draft))
                if not modal.is_deleted:
                    modal.close()
            elif not modal.is_deleted:
                if isinstance(result, SelectionRejected):
                    status.set_text(L("已拒絕，未儲存。固定選擇及原草稿保留；請核對當值資格、請假、其他當值、鎖定及草稿版本。", "Rejected; not saved. Fixed choices and the original draft remain. Review eligibility, leave, occupancy, locks and version.") + "\n" + result.reason)
                else:
                    status.set_text(L("結果未確定；選擇已保留。先查閱原指令收據；不會自動重送。", "Outcome unknown; choices retained. Check the original command receipt; no automatic resubmission."))
                    command = intent[0][1]
                    if command not in unresolved:
                        unresolved.add(command)
                        offer_receipt_recovery(workflow, command, receipt, editor=editor, reviewed=reviewed, generation=generation, refresh=refresh)
                controls.set_busy(False)
                confirm.enable()
                close.enable()
                modal.props(remove="persistent")
            refresh()

        async def submit():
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
            if intent[0] is None or intent[0][0] != proposed:
                intent[0] = (proposed, f"daily-assist:{uuid4().hex}")
            editor.saving = True
            controls.set_busy(True)
            confirm.disable()
            close.disable()
            modal.props("persistent")
            refresh()
            submitted_choices, command = intent[0]
            dispatched[0] = False
            def work():
                dispatched[0] = True
                return guarded_selection(lambda: workflow.regenerate_dated_draft(reviewed.schedule_id,
                    expected_version=reviewed.version, command_id=command, assist_choices=submitted_choices))
            await run_roster_action(work, on_settled=settle, progress="generate")

        confirm = ui.button(L("儲存選擇並重新生成", "Save choices and regenerate"), on_click=submit).props("data-testid=daily-assist-save")
        close = ui.button(L("取消本次修改", "Cancel these changes"), on_click=modal.close).props("flat")
    bind_sheet_keyboard(modal, lambda: not editor.saving)
    modal.on("hide", lambda: dispose_sheet(lifetime_owner))
    modal.open()
