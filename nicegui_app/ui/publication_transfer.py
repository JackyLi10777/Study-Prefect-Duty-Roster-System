"""Contextual move/swap review; publication writes remain one service command."""
from functools import partial
from uuid import uuid4

from nicegui_app.ui.date_display import date_range_text
from nicegui import run, ui
from roster_policy.configurable import row_for_seat
from nicegui_app.services.roster_presentation import roster_location_label
from nicegui_app.ui.components import dialog
from nicegui_app.ui.publication_dialog_attempt import PublicationDialogAttempt
from nicegui_app.ui.roster_ui_common import L, run_roster_action, show_receipt


def adjustment_label(schedule, key, *, include_date=True):
    row = row_for_seat(schedule, key)
    post = roster_location_label(row.business, row.business_name, row.room,
                                 custom_display=row.custom_display, weekly=schedule.mode.value == 'weekly')
    if any(other.business == key.business and other.seat_index != key.seat_index for other in schedule.rows):
        post += " · " + L(f"第 {key.seat_index} 席", f"Seat {key.seat_index}")
    if not include_date:
        return post
    return f"{date_range_text(key.duty_date, key.duty_date)} {row.service.start}–{row.service.end} · {post}"


def adjustment_request(workflow, publication, changes, *, command, reason, restore_from=None):
    options = dict(expected_version=publication.version, command_id=command, reason=reason)
    if restore_from is not None:
        seat, = changes
        return dict(operation="restored", writer=workflow.restore_published_slot,
                    args=(publication.identity, seat), kwargs=dict(options, from_version=restore_from), changes=changes)
    return dict(operation="corrected", writer=workflow.correct_publication,
                args=(publication.identity, changes), kwargs=options, changes=changes)


async def submit_adjustment(workflow, publication, receipt, modal, request, *, after, declined=None):
    def close():
        if not modal.is_deleted:
            modal.close()

    def finish(result):
        close()
        # An old receipt proves the write, but a later revision may already exist.
        if result.replayed:
            with receipt.parent_slot:
                ui.button(L("重新載入最新更表", "Reload latest roster"), on_click=ui.navigate.reload)
        else:
            after(result)

    attempt = PublicationDialogAttempt(receipt, publication, command=request["kwargs"]["command_id"],
        runner=partial(run_roster_action, conflict_receipt=receipt, progress="publish"),
        show_receipt=show_receipt, after=finish, close=close, on_not_committed=declined,
        reader=getattr(workflow, "publication_command_result", None), **request)
    await attempt.dispatch()
    if attempt.state in {"unknown", "awaiting_receipt"}:
        close()  # The original receipt and its recovery actions belong to the page.


def confirm_restore(workflow, current, receipt, request, labels, *, on_commit, receipt_actions, return_focus):
    paired = len(labels) == 2
    title = L("撤銷這組變更？", "Undo both changes?") if paired else L("確認恢復原安排", "Confirm previous assignment")
    saved = False
    with dialog(title=title,
            description=L("恢復會建立新版本，原版本仍可查閱。", "Restoring creates a new version and keeps the previous one."),
            presentation="alert", test_id="transfer-undo-confirm" if paired else "dated-restore-confirm") as modal:
        for text in labels:
            ui.label(text)

        def clean_up():
            if receipt_actions is not None and not receipt_actions.is_deleted:
                receipt_actions.clear()
            if return_focus is not None:
                return_focus()

        def accepted(result):
            nonlocal saved
            saved = True
            if modal.is_deleted:
                clean_up()
            if on_commit is not None:
                on_commit(result)

        async def restore():
            if PublicationDialogAttempt.blocked(receipt, current):
                return
            confirm.disable()
            await submit_adjustment(workflow, current, receipt, modal, request, after=accepted)

        confirm = ui.button(L("確認整組撤銷", "Undo both changes") if paired else L("確認恢復", "Restore"),
                            on_click=restore).props("data-testid=transfer-confirm-undo" if paired else "data-testid=dated-confirm-restore")
        ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")

    def closed():
        if not modal.is_deleted:
            modal.delete()
        if saved:
            clean_up()

    modal.on("hide", closed)
    modal.open()


def open_publication_transfer(workflow, publication, source, receipt, *, on_commit, receipt_actions, return_focus):
    cells = {cell.key: cell for cell in publication.plan.cells}
    def label(key):
        return adjustment_label(publication.plan.schedule, key)
    targets = {key.value: key for key, cell in cells.items()
               if key != source and cell.state in {"assigned", "vacant"}}
    state = {"review": None, "sequence": 0, "busy": False, "intent": None}
    with dialog(title=L("移動／互調安排", "Move / swap assignments"),
                description=L("選擇另一項當值互調，或移至空缺。", "Swap two duties or move to a vacancy."),
                presentation="sheet", test_id="publication-transfer") as modal:
        ui.label(cells[source].prefect_name).classes("font-medium")
        ui.label(label(source)).classes("text-sm")
        with ui.column().classes("w-full") as controls:
            days = {day.isoformat(): date_range_text(day, day) for day in publication.plan.schedule.dates}
            day = ui.select(days, value=source.duty_date.isoformat(), with_input=len(days) > 15,
                            label=L("目標日期", "Target date")).classes("w-full").props("data-testid=transfer-day")
            target = ui.select({}, with_input=len(publication.plan.schedule.rows) > 12, label=L("另一項當值", "Other duty")).classes("sy-choice-wrap w-full").props("data-testid=transfer-target", remove="hide-selected fill-input")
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
                options = {value: f"{cells[key].prefect_name or L('空缺', 'Vacant')} · {adjustment_label(publication.plan.schedule, key, include_date=False)}"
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
                if review is None or state["busy"] or PublicationDialogAttempt.blocked(receipt, publication):
                    return
                payload = (review.changes, note)
                if state["intent"] is None or state["intent"][:2] != payload:
                    state["intent"] = (*payload, f"publication-transfer:{uuid4().hex}")
                command = state["intent"][2]
                state["busy"] = True
                controls.props("inert")
                ready()
                def declined():
                    state["busy"] = False
                    if not modal.is_deleted:
                        controls.props(remove="inert")
                        status.set_text(L("未能更改安排。請核對所選的兩項當值。", "Nothing changed. Review both duties."))
                        ready()
                    else:
                        receipt.set_text(L("未能更改安排，請重新核對更表。", "Nothing changed. Review the roster again."))

                def accepted(result):
                    receipt_actions.clear()
                    on_commit(result)

                    def undo():
                        request = adjustment_request(workflow, result.snapshot,
                            {cell.key: cell.prefect_id for cell in review.before}, command=command + ":undo",
                            reason="Operator confirmed undo of the reviewed two-seat change")
                        labels = [f"{label(cell.key)} → {cell.prefect_name or L('空缺', 'Vacant')}" for cell in review.before]
                        confirm_restore(workflow, result.snapshot, receipt, request, labels, on_commit=on_commit,
                                        receipt_actions=receipt_actions, return_focus=return_focus)

                    with receipt_actions:
                        undo_action = ui.button(L("撤銷整組變更", "Undo both changes"), on_click=undo).props("outline data-testid=transfer-undo")
                        undo_action.set_enabled(result.backup_status != "pending")

                request = adjustment_request(workflow, publication, dict(review.changes), command=command, reason=note)
                await submit_adjustment(workflow, publication, receipt, modal, request, after=accepted, declined=declined)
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
