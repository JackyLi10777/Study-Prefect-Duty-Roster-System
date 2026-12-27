"""Head review of a single closed seat or the vacancy opened by that review."""
from functools import partial
from uuid import uuid4
from roster_core.schedule_draft import draft_kind
from roster_policy.configurable import row_for_seat

from nicegui_app.ui.date_display import date_range_text, weekday_text
from nicegui import run, ui

from nicegui_app.services.head_roster_workspace import HeadRosterWorkspace
from nicegui_app.services.publication_transfer import RegistrationClosed
from nicegui_app.services.roster_presentation import roster_location_label
from nicegui_app.ui.candidate_labels import candidate_reason_labels, duty_limit_note, render_excluded_people
from nicegui_app.ui.components import action, bind_dialog_keyboard, dialog
from nicegui_app.ui.person_labels import person_label
from nicegui_app.ui.publication_dialog_attempt import PublicationDialogAttempt
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui_app.ui.roster_rule_details import candidate_metric_text, render_duty_rule_details
from nicegui_app.ui.roster_ui_common import L, run_roster_action, show_receipt
from nicegui_app.ui.roster_workspace import candidate_details, published_open_seat_actions, published_started_seats


def started_notice():
    return L("當值已開始，這次修改未有發布。", "This duty has started. Your change was not published.")


def report_unavailable(receipt, *, started):
    receipt.set_text(started_notice() if started else L(
        "這個崗位現時不能修改，請核對最新更表。",
        "This duty is no longer available to change. Check the latest roster."))
    receipt.props("tabindex=-1")
    ui.run_javascript(f"document.getElementById('{receipt.html_id}')?.focus()")


def opening_unsettled(receipt):
    attempt = getattr(receipt, "_sy_publication_dialog_attempt", None)
    return attempt is not None and attempt.state in {"in_flight", "unknown", "awaiting_receipt"}


async def open_published_seat_dialog(workflow, publication, seat, *, reopen, receipt, on_commit, can_submit,
                                     reload_publication, on_close=None, on_denied=None, on_return=None, backup_pending=None):
    current = getattr(receipt, "_sy_open_seat_dialog", None)
    if current is not None and not current.is_deleted:
        return
    if PublicationDialogAttempt.blocked(receipt, publication):
        return
    review = None
    checking = False
    metric = None
    day = seat.duty_date
    with dialog(title=L("核對當值安排", "Review duty assignment"),
                description=f"{date_range_text(day, day)} · {weekday_text(day)}",
                presentation="sheet", persistent=True, test_id="head-open-seat-dialog") as modal:
        # Centre on a wide screen. The shared sheet layout handles narrow screens.
        modal.props(remove="position").classes("sy-open-seat")
        with ui.column().classes("w-full gap-0"):
            place = ui.label().classes("sy-opening-post font-semibold")
            with ui.row().classes("items-baseline gap-x-2 gap-y-0"):
                hours = ui.label().classes("tabular-nums")
                action_label = ui.label()
        update = ui.label().classes("sy-opening-change").props(
            "role=status aria-live=polite tabindex=-1 data-testid=head-open-seat-update")
        update.set_visibility(False)
        person = ReferenceSearchSelect({}, label=L("安排人選", "Choose a prefect")).classes("w-full").props("data-testid=head-open-seat-person")
        rule_box = ui.column().classes("w-full gap-0")
        excluded_box = ui.column().classes("w-full gap-0")
        reason = ui.input(L("原因（選填）", "Reason (optional)")).classes("w-full").props("maxlength=350")
        notice = ui.label(L("正在核對合資格人選…", "Checking eligible prefects…")).props(
            "role=status aria-live=polite data-testid=head-open-seat-notice")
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

            location = place.text

            def show_change(label, result):
                cell = next(c for c in result.snapshot.plan.cells if c.key == seat)
                outcome = (L("已開放，待安排", "Reopened, still vacant") if cell.state == "vacant"
                           else L(f"由{cell.prefect_name}當值", f"Assigned to {cell.prefect_name}"))
                label.classes("sy-seat-outcome")
                date = date_range_text(day, day).replace(" ", "\u00a0")
                show_receipt(label, result, published_change=f"{date}  {outcome}\n{location}")

            def accepted(result):
                modal.close()
                on_commit(result)

            def declined():
                if modal.is_deleted:
                    receipt.set_text(L("這次修改未發布。請重新載入更表，核對人選。",
                                       "Change not published. Reload the roster and check the assignment."))
                    if on_close is not None:
                        on_close()
                    return
                request_review()

            attempt = PublicationDialogAttempt(receipt, publication, command=command, operation="corrected",
                writer=workflow.change_published_open_seat, args=(publication.identity, seat, chosen),
                kwargs=dict(expected_version=publication.version, command_id=command, confirmed=True, reopen=reopen,
                            reason=note, expected_team_notice=review.notify_team_if_vacant),
                changes={seat: chosen}, runner=partial(run_roster_action, conflict_receipt=receipt, progress="publish"),
                show_receipt=show_change, after=accepted,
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
            excluded_box.clear()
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

        with ui.row().classes("sy-opening-actions"):
            confirm = action(L("確認並發布新版", "Publish new version"), on_click=submit,
                             variant="primary", test_id="head-open-seat-confirm")
            retry = action(L("重新核對", "Check again"), on_click=lambda: check_choices(refresh=True),
                           variant="secondary", test_id="head-open-seat-refresh")
            retry.set_visibility(False)
            cancel = action(L("取消", "Cancel"), on_click=dismiss, variant="secondary")
        confirm.disable()
        person.disable()
        bind_dialog_keyboard(modal, lambda: cancel.enabled and modal.value)
    def closed():
        if receipt._sy_open_seat_dialog is modal:
            receipt._sy_open_seat_dialog = None
        if modal.is_deleted:
            return
        modal.delete()
        if on_close is not None:
            on_close()
    # Claim the review before loading candidates yields to another activation.
    receipt._sy_open_seat_dialog = modal
    modal.on("hide", closed)
    modal.open()
    def operation_name():
        return L("重新開放崗位", "Reopen duty post") if reopen else L("安排當值人選", "Assign a prefect")

    def show_location():
        row = row_for_seat(publication.plan.schedule, seat)
        name = roster_location_label(row.business, row.business_name, row.room,
                                     custom_display=row.custom_display, weekly=draft_kind(publication.plan) == "weekly")
        if sum(item.business == row.business for item in publication.plan.schedule.rows) > 1:
            name += L(f" · 第 {seat.seat_index} 席", f" · Seat {seat.seat_index}")
        place.set_text(name)
        hours.set_text(row.service.start + "–" + row.service.end)

    def show_unavailable(latest, *, started):
        confirm.set_visibility(False)
        cancel.enable()
        reason.enable()
        update.set_visibility(True)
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
        elif started:
            update.set_text(started_notice())
        else:
            update.set_text(L("這次修改未發布。請查看最新更表，另選當值。",
                              "Change not published. Check the latest roster and choose another duty."))
        ui.run_javascript(f"document.getElementById('{update.html_id}')?.focus()")

    def deny_access():
        if not modal.is_deleted:
            modal.close()
        if on_denied is not None:
            on_denied()

    async def check_choices(*, refresh=False):
        nonlocal publication, reopen, review, checking, metric
        if checking or modal.is_deleted:
            return
        checking = True
        review = None
        excluded_box.clear()
        retry.disable()
        previous = person.value
        try:
            if refresh:
                update.set_visibility(True)
                update.set_text(L("正在核對最新更表…", "Checking the latest roster…"))
                latest = await reload_publication()
                if modal.is_deleted:
                    return
                if latest is None:
                    update.set_text(L("未能載入最新更表。已保留原因，請重新核對。",
                                      "Could not reload the roster. Your reason is still here. Check again."))
                    return
                publication = latest
                started = published_started_seats(latest.plan)
                opening = (published_open_seat_actions(latest.plan, started=started).get(seat.value)
                           if latest.status == "published" else None)
                if not opening or not can_submit():
                    show_unavailable(latest, started=seat.value in started)
                    return
                reopen = opening == "reopen"
            show_location()
            action_label.set_text(f"{operation_name()} · v{publication.version} → v{publication.version + 1}")
            rule_box.clear()
            with rule_box:
                panel = render_duty_rule_details(publication.plan, seat, test_id="head-open-seat-rules",
                                                 title=L("編更準則", "Assignment rules"))
                with panel:
                    metric = ui.label().classes("text-sm").props("data-testid=head-open-seat-ranking")
                    metric.set_visibility(False)
            try:
                value = await run.io_bound(lambda: workflow.published_open_seat_review(
                    publication.identity, seat, expected_version=publication.version, reopen=reopen))
            except RegistrationClosed:
                # The clock can cross the start between the two server reads.
                latest = await reload_publication()
                if modal.is_deleted:
                    return
                if refresh or (reason.value or "").strip():
                    if latest is not None:
                        publication = latest
                    show_unavailable(publication, started=True)
                else:
                    modal.close()
                    report_unavailable(receipt, started=True)
                return
            if not modal.is_deleted and isinstance(workflow, HeadRosterWorkspace):
                await run.io_bound(workflow.require_current_dates, publication.plan.schedule.dates)
        except PermissionError:
            deny_access()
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
        details = candidate_details((*value.eligible, *(item.person for item in value.excluded)))
        with excluded_box:
            if not value.eligible and (note := duty_limit_note(value.excluded)):
                ui.label(note)
            render_excluded_people(value.excluded, details, test_id="head-open-seat-excluded",
                require_access=lambda: workflow.require_current_dates(publication.plan.schedule.dates),
                on_denied=deny_access)
        options.clear()
        if reopen:
            options[empty] = L("先保留空缺", "Leave open for later")
        options.update({candidate.id: person_label(candidate.name, details[candidate.id]) for candidate in value.eligible})
        # set_options can clear a rejected choice and emit a value change.
        # Only a subsequent choice by the Head should dismiss the explanation.
        person.set_options(dict(options), value=previous if previous in options else None)
        review = value
        person.set_visibility(bool(options))
        person.set_enabled(bool(options))
        retry.set_visibility(not options)
        confirm.set_visibility(bool(options))
        if not options:
            action_label.set_text(f"v{publication.version}")
            update.set_visibility(True)
            if previous:
                message = L("這次修改未發布，目前沒有合資格人選。", "Not published. No eligible prefects at present.")
            elif refresh:
                message = L("已重新核對，仍未有合資格人選。", "Checked again. No eligible prefects yet.")
            else:
                message = L("目前沒有合資格人選。", "No eligible prefects at present.")
            update.set_text(message)
        elif refresh:
            update.set_visibility(True)
            if previous == empty and reopen:
                update.set_text(L("這次修改未發布。已保留「先保留空缺」的選擇，請核對通知對象。",
                                  "Not published. You chose to leave this duty open. Check who will be notified."))
            elif previous in options:
                update.set_text(L("這次修改未發布。人選已保留，請核對最新安排及通知對象。",
                                  "Not published. Your choice is still selected. Check who will be notified."))
            elif previous and previous != empty:
                exclusion = next((item for item in review.excluded if item.person.id == previous), None)
                labels = candidate_reason_labels()
                detail = next((labels[r] for r in exclusion.reasons if r in labels), "") if exclusion else ""
                if exclusion and "scheduling_paused" in exclusion.reasons:
                    update.set_text(L("這次修改未發布。原定人選已暫停編更，請重新選擇。",
                                      "Not published. Scheduling is paused for this prefect. Choose again."))
                elif detail:
                    update.set_text(L(f"這次修改未發布。原定人選不符合要求（{detail}），請重新選擇。",
                                      f"Not published. This prefect is no longer eligible ({detail}). Choose again."))
                else:
                    update.set_text(L("這次修改未發布。原定人選已不適用，請重新選擇。",
                                      "Not published. This prefect is no longer available. Choose again."))
            else:
                update.set_text(L("已重新核對，請選擇安排。", "Checked again. Choose an option."))
        if refresh:
            ui.run_javascript(f"document.getElementById('{update.html_id}')?.focus()")
        show_outcome()

    def show_outcome():
        if review is None or checking:
            return
        selected = person.value in options
        confirm.set_enabled(selected)
        evidence = candidate_metric_text(dict(review.ranking_evidence).get(person.value, ()))
        metric.set_text(f"{options[person.value]} · {evidence}" if selected and evidence else "")
        metric.set_visibility(bool(evidence))
        if not selected:
            message = L("目前沒有合資格人選，可先保留空缺。",
                        "No eligible prefects. You can leave the duty open.") if reopen and not review.eligible else ""
        elif person.value == empty:
            if review.notify_team_if_vacant:
                message = L("保留空缺後，會在站內通知全隊。", "The whole team will receive an inbox notice.")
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
        notice.set_visibility(bool(message))

    def choice_changed():
        if review is None or checking:
            return
        if person.value in options:
            update.set_visibility(False)
        show_outcome()

    person.on_value_change(choice_changed)
    await check_choices()
