"""Contextual move/swap review; publication writes remain one service command."""
from uuid import uuid4

from nicegui_app.ui.date_display import date_range_text
from nicegui import run, ui
from roster_policy.configurable import row_for_seat
from nicegui_app.ui.business_labels import display_business_name
from nicegui_app.ui.components import dialog
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from nicegui_app.ui.roster_ui_common import L, run_roster_action, show_receipt


def open_publication_transfer(workflow, publication, source, receipt, *, on_commit, receipt_actions, return_focus):
    cells = {cell.key: cell for cell in publication.plan.cells}
    def label(key):
        row = row_for_seat(publication.plan.schedule, key)
        title = display_business_name(key.business, row.business_name, custom_display=row.custom_display)
        return f"{date_range_text(key.duty_date, key.duty_date)} · {title} · {row.room} · {key.seat_index}"
    targets = {key.value: key for key, cell in cells.items()
               if key != source and cell.state in {"assigned", "vacant"}}
    state = {"review": None, "sequence": 0, "busy": False, "intent": None}
    with dialog(title=L("移動／互調安排", "Move / swap assignments"),
                description=L("對方已有當值時互調，空缺時移動。核對兩項安排後提交。", "Swap two assignments or move one to a vacancy. Review both duties and submit together."),
                presentation="sheet", test_id="publication-transfer") as modal:
        ui.label(label(source))
        ui.label(cells[source].prefect_name).classes("font-medium")
        with ui.column().classes("w-full") as controls:
            days = {day.isoformat(): date_range_text(day, day) for day in publication.plan.schedule.dates}
            day = ui.select(days, value=source.duty_date.isoformat(), with_input=len(days) > 15,
                            label=L("目標日期", "Target date")).classes("w-full").props("data-testid=transfer-day")
            target = ui.select({}, with_input=True, label=L("另一項當值", "Other duty")).classes("sy-choice-wrap w-full").props("data-testid=transfer-target", remove="hide-selected fill-input")
            status = ui.label().classes("sy-dated-receipt").props("role=status aria-live=polite data-testid=transfer-status")
            summary = ui.column().classes("w-full gap-2").props("data-testid=transfer-summary")
            reason = ui.input(L("調整原因（選填）", "Reason for change (optional)")).classes("w-full").props("data-testid=transfer-reason")
            def ready():
                confirm.set_enabled(state["review"] is not None and not state["busy"])
            async def preview():
                state["sequence"] += 1
                sequence = state["sequence"]
                state["review"] = None
                summary.clear()
                ready()
                key = targets.get(target.value)
                if key is None:
                    status.set_text(L("請選擇另一項當值。", "Choose another duty."))
                    return
                status.set_text(L("正在核對兩項安排…", "Checking both duties…"))
                try:
                    review = await run.io_bound(workflow.publication_transfer_review, publication.identity,
                        source, key, expected_version=publication.version)
                except Exception:
                    if not modal.is_deleted and state["sequence"] == sequence:
                        status.set_text(L("未能通過核對；請檢查資格、請假、同日／連日限制、跨模式安排或目前版本。兩邊均未改動。", "Review failed. Check eligibility, leave, duplicate/consecutive duty, other modes or the current version. Neither duty changed."))
                    return
                if modal.is_deleted or state["sequence"] != sequence:
                    return
                state["review"] = review
                with summary:
                    for before, after in zip(review.before, review.after, strict=True):
                        ui.label(label(before.key)).classes("text-sm")
                        ui.label(f"{before.prefect_name or L('空缺', 'Vacant')} → {after.prefect_name or L('空缺', 'Vacant')}").classes("font-medium")
                    if review.unlocked:
                        ui.label(L("更正後，這兩項安排的草稿鎖定將解除。", "Correcting both assignments will unlock them in the draft."))
                status.set_text(L("兩項安排已通過核對，尚未發布。", "Both duties passed review. Nothing has been published yet."))
                ready()
            def populate():
                options = {value: f"{label(key)} · {cells[key].prefect_name or L('空缺', 'Vacant')}"
                           for value, key in targets.items() if key.duty_date.isoformat() == day.value}
                state["sequence"] += 1
                state["review"] = None
                summary.clear()
                target.set_options(options, value=None)
                status.set_text(L("請選擇另一項當值。", "Choose another duty."))
                ready()
            async def submit():
                review = state["review"]
                note = str(reason.value or "").strip() or "Operator confirmed the reviewed two-duty change"
                if review is None or state["busy"]:
                    return
                payload = (review.changes, note)
                if state["intent"] is None or state["intent"][:2] != payload:
                    state["intent"] = (*payload, f"publication-transfer:{uuid4().hex}")
                command = state["intent"][2]
                state["busy"] = True
                controls.props("inert")
                ready()
                result = await run_roster_action(lambda: workflow.correct_publication(publication.identity,
                    dict(review.changes), expected_version=review.version, command_id=command, reason=note), progress="publish")
                if result is _OPERATION_FAILED:
                    state["busy"] = False
                    if not modal.is_deleted:
                        controls.props(remove="inert")
                        status.set_text(L("未能提交，整組選擇保留。請核對連線或重新載入目前版本。", "Submission failed; both choices remain. Check the connection or reload the current version."))
                        ready()
                    return
                show_receipt(receipt, result)
                on_commit(result)
                receipt_actions.clear()
                modal.close()
                def undo():
                    with dialog(title=L("撤銷這組變更？", "Undo both changes?"),
                                description=L("重新核對當值資格後，將兩項當值一併還原並發布新版。", "Restore both prior assignments together, rechecking current eligibility and creating a new revision."),
                                presentation="alert", test_id="transfer-undo-confirm") as undo_modal:
                        for before in review.before:
                            ui.label(f"{label(before.key)} → {before.prefect_name or L('空缺', 'Vacant')}")
                        undo_state = {"busy": False, "done": False}
                        async def restore():
                            if undo_state["busy"]:
                                return
                            undo_state["busy"] = True
                            undo_button.disable()
                            restored = await run_roster_action(lambda: workflow.correct_publication(publication.identity,
                                {cell.key: cell.prefect_id for cell in review.before}, expected_version=result.snapshot.version,
                                command_id=command + ":undo", reason="Operator confirmed undo of the reviewed two-seat change"),
                                progress="publish")
                            if restored is _OPERATION_FAILED:
                                undo_state["busy"] = False
                                undo_button.enable()
                                return
                            show_receipt(receipt, restored)
                            on_commit(restored)
                            undo_state["done"] = True
                            undo_modal.close()
                        undo_button = ui.button(L("確認整組撤銷", "Undo both changes"), on_click=restore).props("data-testid=transfer-confirm-undo")
                        ui.button(L("取消", "Cancel"), on_click=undo_modal.close).props("flat")
                    def undo_closed():
                        if not undo_modal.is_deleted:
                            undo_modal.delete()
                        if undo_state["done"]:
                            receipt_actions.clear()
                            if return_focus:
                                return_focus()
                    undo_modal.on("hide", undo_closed)
                    undo_modal.open()
                with receipt_actions:
                    undo_action = ui.button(L("撤銷整組變更", "Undo both changes"), on_click=undo).props("outline data-testid=transfer-undo")
                    undo_action.set_enabled(result.backup_status != "pending")
            confirm = ui.button(L("確認整組調整", "Confirm both changes"), on_click=submit).props("data-testid=transfer-confirm")
            target.on_value_change(preview)
            day.on_value_change(populate)
            reason.on_value_change(ready)
            populate()
        ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
    def closed():
        if return_focus:
            return_focus()
        modal.delete()
    modal.on("hide", closed)
    modal.open()
