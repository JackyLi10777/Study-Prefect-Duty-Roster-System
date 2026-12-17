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
from nicegui_app.ui.roster_workspace import candidate_details, published_open_seat_actions


def opening_unsettled(receipt):
    attempt = getattr(receipt, "_sy_publication_dialog_attempt", None)
    return attempt is not None and attempt.state in {"in_flight", "unknown"}


async def open_published_seat_dialog(workflow, publication, seat, *, reopen, receipt, on_commit, can_submit,
                                     reload_publication, on_close=None, on_denied=None, on_return=None, backup_pending=None):
    if PublicationDialogAttempt.blocked(receipt, publication):
        return
    review = None
    checking = False
    with dialog(title=L("核對當值安排", "Review duty assignment"),
                description=date_range_text(seat.duty_date, seat.duty_date),
                presentation="sheet", persistent=True, test_id="head-open-seat-dialog") as modal:
        action_label = ui.label().classes("font-semibold")
        with ui.row().classes("items-baseline gap-x-2 gap-y-0"):
            place = ui.label()
            hours = ui.label().classes("whitespace-nowrap tabular-nums")
        rule_box = ui.column().classes("w-full gap-0")
        update = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=head-open-seat-update")
        update.set_visibility(False)
        person = ReferenceSearchSelect({}, label=L("安排人選", "Choose a prefect")).classes("w-full").props("data-testid=head-open-seat-person")
        reason = ui.input(L("原因（選填）", "Reason (optional)")).classes("w-full").props("maxlength=350")
        notice = ui.label(L("正在核對合資格人選…", "Checking eligible prefects…")).props("role=status aria-live=polite")
        options = {}
        empty = "__vacant__"

        async def submit():
            if checking or review is None or person.value not in options or not can_submit() or PublicationDialogAttempt.blocked(receipt, publication):
                return
            chosen = None if person.value == empty else person.value
            note = (reason.value or "").strip() or operation_name()
            command = "head-open-seat:" + uuid4().hex
            confirm.disable()
            person.disable()
            reason.disable()
            cancel.disable()

            def accepted(result):
                modal.close()
                on_commit(result)

            def declined():
                if modal.is_deleted:
                    receipt.set_text(L("這次修改未發布。請重新載入更表，核對人選。",
                                       "Change not published. Reload the roster and check the assignment."))
                    return
                request_review()

            attempt = PublicationDialogAttempt(receipt, publication, command=command, operation="corrected",
                writer=workflow.change_published_open_seat, args=(publication.identity, seat, chosen),
                kwargs=dict(expected_version=publication.version, command_id=command, confirmed=True, reopen=reopen,
                            reason=note, expected_team_notice=review.notify_team_if_vacant),
                changes={seat: chosen}, runner=partial(run_roster_action, conflict_receipt=receipt, progress="publish"),
                show_receipt=show_receipt, after=accepted,
                close=modal.close, on_not_committed=declined, reader=workflow.publication_command_result,
                on_denied=on_denied)
            await attempt.dispatch()
            if modal.is_deleted:
                return
            if attempt.state == "not_committed" and not attempt.denied:
                await check_choices(refresh=True)
            else:
                modal.close()

        def request_review():
            nonlocal review
            review = None
            person.disable()
            confirm.set_visibility(False)
            reason.enable()
            cancel.enable()
            notice.set_text("")
            retry.set_visibility(True)
            update.set_visibility(True)
            update.set_text(L("這次修改未發布，正在核對最新安排…", "Change not published. Checking the latest roster…"))

        async def dismiss():
            modal.close()
            if on_return is not None and publication.status == "withdrawn" and can_submit():
                await on_return()

        with ui.row().classes("flex-wrap mt-2"):
            confirm = action(L("確認並發布新版", "Confirm and publish new version"), on_click=submit,
                             variant="primary", test_id="head-open-seat-confirm")
            retry = action(L("重新核對", "Check again"), on_click=lambda: check_choices(refresh=True),
                           variant="secondary", test_id="head-open-seat-refresh")
            retry.set_visibility(False)
            cancel = action(L("取消", "Cancel"), on_click=dismiss, variant="secondary")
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
    def operation_name():
        return L("重新開放崗位", "Reopen duty post") if reopen else L("安排當值人選", "Assign a prefect")

    def show_location():
        row = row_for_seat(publication.plan.schedule, seat)
        name = row.business_name if row.custom_display else display_business_name(row.business, row.business_name)
        duty = L(f"第 {seat.seat_index} 項", f"Duty {seat.seat_index}")
        place.set_text(" · ".join(v for v in (name, row.room, duty) if v))
        hours.set_text(row.service.start + "–" + row.service.end)

    async def check_choices(*, refresh=False):
        nonlocal publication, reopen, review, checking
        if checking or modal.is_deleted:
            return
        checking = True
        retry.disable()
        previous = person.value
        try:
            if refresh:
                latest = await reload_publication()
                if modal.is_deleted:
                    return
                if latest is None:
                    update.set_text(L("未能載入最新更表。已保留原因，請重新核對。",
                                      "Could not reload the roster. Your reason is still here. Check again."))
                    return
                publication = latest
                opening = published_open_seat_actions(latest.plan).get(seat.value) if latest.status == "published" else None
                if not opening or not can_submit():
                    action_label.set_text(L(f"最新更表 v{latest.version}", f"Latest roster v{latest.version}"))
                    person.set_visibility(False)
                    rule_box.clear()
                    retry.set_visibility(False)
                    cancel.set_text(L("查看更表", "View roster"))
                    reason.props("readonly")
                    reason.set_visibility(bool((reason.value or "").strip()))
                    current = next((c for c in latest.plan.cells if c.key == seat), None)
                    if latest.status == "published" and current:
                        show_location()
                    else:
                        place.set_visibility(False)
                        hours.set_visibility(False)
                    if backup_pending and backup_pending():
                        action_label.set_text(L("備份待修復", "Backup needs repair"))
                        update.set_text(L("這次修改未發布。請先處理備份，修復後再開啟更表。",
                                          "Your change was not published. Reopen the roster after the backup is repaired."))
                        cancel.set_text(L("關閉", "Close"))
                    elif latest.status == "withdrawn":
                        action_label.set_text(L("更表已撤回", "Roster withdrawn"))
                        update.set_text(L("這次修改未發布。請另選一份更表。",
                                          "Your change was not published. Choose another roster."))
                        cancel.set_text(L("返回清單", "Back to list") if on_return else L("關閉", "Close"))
                    elif current and current.state == "assigned" and latest.status == "published":
                        who = person_label(current.prefect_name, candidate_details(latest.plan.people).get(current.prefect_id, ""))
                        update.set_text(L(f"這一更已安排由{who}當值，這次修改未發布。",
                                          f"{who} is already assigned to this duty. Your change was not published."))
                    else:
                        update.set_text(L("這次修改未發布。請查看最新更表，另選當值。",
                                          "Change not published. Check the latest roster and choose another duty."))
                    ui.run_javascript(f"document.getElementById('{update.html_id}')?.focus()")
                    return
                reopen = opening == "reopen"
            show_location()
            action_label.set_text(f"{operation_name()} · v{publication.version} → v{publication.version + 1}")
            rule_box.clear()
            with rule_box:
                render_duty_rule_details(publication.plan, seat, test_id="head-open-seat-rules")
            value = await run.io_bound(lambda: workflow.published_open_seat_review(
                publication.identity, seat, expected_version=publication.version, reopen=reopen))
        except PermissionError:
            if not modal.is_deleted:
                modal.close()
            if on_denied is not None:
                on_denied()
            return
        except Exception:
            if not modal.is_deleted:
                request_review()
                update.set_text(L("未能核對這項當值。請重新核對，並確認當值尚未開始。",
                                  "Could not check this duty. Check again and make sure it has not started."))
            return
        finally:
            checking = False
            if not modal.is_deleted:
                retry.enable()
        if modal.is_deleted:
            return
        review = value
        details = candidate_details(review.eligible)
        options.clear()
        if reopen:
            options[empty] = L("先保留空缺", "Leave open for later")
        options.update({candidate.id: person_label(candidate.name, details[candidate.id]) for candidate in review.eligible})
        person.set_options(dict(options), value=previous if previous in options else None)
        person.set_enabled(bool(options))
        retry.set_visibility(False)
        confirm.set_visibility(True)
        if refresh:
            if previous in options:
                update.set_text(L("這次修改未發布。人選已保留，請核對最新安排及通知對象。",
                                  "Change not published. Your choice is kept. Check the new details and who will be notified."))
            else:
                update.set_text(L("請按最新安排重新選擇。已填寫的原因會保留。",
                                  "Choose again from the latest roster. Your reason is still here."))
            ui.run_javascript(f"document.getElementById('{update.html_id}')?.focus()")
        show_outcome()

    def show_outcome():
        if review is None or checking:
            return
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
    await check_choices()
