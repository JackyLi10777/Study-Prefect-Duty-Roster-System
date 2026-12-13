"""Head review of a single closed seat or the vacancy opened by that review."""
from functools import partial
from uuid import uuid4
from roster_policy.configurable import row_for_seat

from nicegui_app.ui.date_display import date_range_text
from nicegui import run, ui

from nicegui_app.ui.business_labels import display_business_name
from nicegui_app.ui.components import action, dialog
from nicegui_app.ui.person_labels import person_label
from nicegui_app.ui.publication_dialog_attempt import PublicationDialogAttempt
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui_app.ui.roster_rule_details import render_duty_rule_details
from nicegui_app.ui.roster_ui_common import L, run_roster_action, show_receipt
from nicegui_app.ui.roster_workspace import candidate_details


def opening_unsettled(receipt):
    attempt = getattr(receipt, "_sy_publication_dialog_attempt", None)
    return attempt is not None and attempt.state in {"in_flight", "unknown"}


async def open_published_seat_dialog(workflow, publication, seat, *, reopen, receipt, on_commit, can_submit, on_close=None, on_denied=None):
    if PublicationDialogAttempt.blocked(receipt, publication):
        return
    row = row_for_seat(publication.plan.schedule, seat)
    heading = L("重新開放崗位", "Reopen duty post") if reopen else L("安排當值人選", "Assign a prefect")
    with dialog(title=heading, description=L(
            "可直接安排人選，也可先保留空缺。" if reopen else "選擇一位合資格的風紀。",
            "Choose a prefect now or leave the duty open for later." if reopen else "Choose an eligible prefect."),
            presentation="sheet", persistent=True, test_id="head-open-seat-dialog") as modal:
        name = row.business_name if row.custom_display else display_business_name(row.business, row.business_name)
        ui.label(" · ".join(part for part in (date_range_text(seat.duty_date, seat.duty_date), name, row.room,
            L(f"第 {seat.seat_index} 項", f"Duty {seat.seat_index}"), row.service.start + "–" + row.service.end) if part))
        ui.label(L(f"目前 v{publication.version} → 新版 v{publication.version + 1}",
                   f"Current v{publication.version} → new v{publication.version + 1}"))
        render_duty_rule_details(publication.plan, seat, test_id='head-open-seat-rules')
        person = ReferenceSearchSelect({}, label=L("安排人選", "Choose a prefect")).classes("w-full").props("data-testid=head-open-seat-person")
        reason = ui.input(L("原因（選填）", "Reason (optional)")).classes("w-full").props("maxlength=350")
        notice = ui.label(L("正在核對合資格人選…", "Checking eligible prefects…")).props("role=status aria-live=polite")
        options = {}
        empty = "__vacant__"

        async def submit():
            if person.value not in options or not can_submit() or PublicationDialogAttempt.blocked(receipt, publication):
                return
            chosen = None if person.value == empty else person.value
            note = (reason.value or "").strip() or heading
            command = "head-open-seat:" + uuid4().hex
            confirm.disable()
            cancel.disable()

            def accepted(result):
                modal.close()
                on_commit(result)

            def declined():
                modal.close()
                receipt.set_text(L("尚未發布。請重新載入更表，核對人選及通知對象。",
                                   "No version was published. Reload the roster and check the assignment and recipients."))

            attempt = PublicationDialogAttempt(receipt, publication, command=command, operation="corrected",
                writer=workflow.change_published_open_seat, args=(publication.identity, seat, chosen),
                kwargs=dict(expected_version=publication.version, command_id=command, confirmed=True, reopen=reopen,
                            reason=note, expected_team_notice=review.notify_team_if_vacant),
                changes={seat: chosen}, runner=partial(run_roster_action, conflict_receipt=receipt, progress="publish"),
                show_receipt=show_receipt, after=accepted,
                close=modal.close, on_not_committed=declined, reader=workflow.publication_command_result,
                on_denied=on_denied)
            await attempt.dispatch()
            if not modal.is_deleted:
                modal.close()

        with ui.row().classes("flex-wrap"):
            confirm = action(L("確認並發布新版", "Confirm and publish new version"), on_click=submit,
                             variant="primary", test_id="head-open-seat-confirm")
            cancel = action(L("取消", "Cancel"), on_click=modal.close, variant="secondary")
        confirm.disable()
        person.disable()
    def closed():
        if modal.is_deleted:
            return
        modal.delete()
        if on_close is not None:
            on_close()
    modal.on("hide", closed)
    modal.open()
    try:
        review = await run.io_bound(lambda: workflow.published_open_seat_review(
            publication.identity, seat, expected_version=publication.version, reopen=reopen))
    except (PermissionError, ValueError) as error:
        if isinstance(error, PermissionError) and on_denied is not None:
            if not modal.is_deleted:
                modal.close()
            on_denied()
            return
        if not modal.is_deleted:
            notice.set_text(L("未能核對這項當值。請重新載入更表，並確認當值尚未開始。",
                               "Could not review this duty. Reload the roster and confirm that the duty has yet to start."))
        return
    if modal.is_deleted:
        return
    details = candidate_details(review.eligible)
    if reopen:
        options[empty] = L("先保留空缺", "Leave open for later")
    options.update({candidate.id: person_label(candidate.name, details[candidate.id]) for candidate in review.eligible})

    def show_outcome():
        selected = person.value in options
        confirm.set_enabled(selected)
        if not selected:
            message = "" if review.eligible else L("目前沒有合資格人選。", "There are currently no eligible prefects.")
        elif person.value == empty:
            if review.notify_team_if_vacant:
                message = L("保留空缺也會在站內通知全隊。",
                            "The whole team gets an inbox notice even if this duty stays open.")
            elif review.notify_head:
                message = L("保留空缺會在站內通知 Head。", "Leaving this duty open sends Head an inbox notice.")
            else:
                message = L("保留空缺不會發出站內通知。",
                            "No inbox notice will be sent for this vacancy.")
        elif review.notify_head:
            message = L("站內通知會發給這位風紀和 Head。", "The assigned prefect and Head will get an inbox notice.")
        else:
            message = L("站內通知只發給這位風紀。", "Only the assigned prefect gets an inbox notice.")
        notice.set_text(message)

    person.on_value_change(show_outcome)
    person.set_options(options)
    person.set_enabled(bool(options))
    show_outcome()
