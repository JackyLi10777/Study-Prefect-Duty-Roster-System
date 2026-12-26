"""Concrete return proposal from an actual entitled member duty."""
from uuid import uuid4
from nicegui_app.ui.collaboration_policy_labels import missing_policy_settings
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.inbox_navigation import InboxOrigin, inbox_task_link, inbox_submission_options, render_empty_return_inbox
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.member_exchange_workbench import timed_proposal, recheck_request, review_problem, review_failure, duty_change, duty_context, proposal_people
from nicegui_app.ui.member_workload import render_workload, render_workload_summary
from nicegui_app.ui.components import dialog
from .member_exchanges import duty_label, proposal_view, status_label
from .member_availability import _pager


@ui.page("/members/reciprocal/{identity}/return")
async def propose_return(identity: str):
    title = L("提出補當值安排", "Propose a return duty")
    with surface(title) as protected:
        inbox = InboxOrigin.from_task()
        receipt = ui.label().props("role=status aria-live=polite data-testid=return-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value.get("proposal", {}).get("kind")), test_id="return", concise=True, retry_backup=True, receipt_feedback=True)
        inbox_task_link(inbox, L("返回補當值詳情", "Back to return duty details"), "/members/reciprocal/"+identity)
        result_options = inbox_submission_options(inbox, mutation)
        ui.label(title).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        try:
            portal = get_member_portal()
            initial = await run.io_bound(lambda: portal.return_candidates(identity))
            if not mutation.alive():
                return
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            if not mutation.alive():
                return
            ui.label(L("未能載入可供選擇的當值。請返回補當值詳情查看最新狀態，或聯絡 Head。", "Could not load duties for this return. Go back to check the latest details or contact the Head.")).props("role=alert")
            return
        if not initial["canPropose"]:
            ui.label(L("由曾代崗的成員選一更讓對方接替。收到補當值申請後，可在申請內回覆。", "The prefect who is owed the return proposes one of their duties. You can reply in the request once it arrives.")).props("role=status")
            return
        if initial.get("supersedesReturn"):
            ui.label(L("新安排會取代先前已失效的補當值安排，毋須多補一更。舊紀錄會保留，雙方須再次確認。",
                "This replaces a no-longer-effective return within the same obligation. History remains; both parties must freshly consent to the exact arrangement.")).props("data-testid=return-reproposal-context")
        if not initial["items"] and initial["pages"] == 1:
            ui.label(L("目前沒有可選的常規當值。這次補當值仍待安排，可聯絡 Head 協調。",
                       "No weekly duties are available. The return duty is still owed. Contact the Head to arrange it.")).props("role=status")
            render_empty_return_inbox(inbox, initial, available=lambda: not mutation.blocked())
            return
        ui.label(L("選一更已發布的當值讓對方接替。未發布的當值請到「在草稿安排補當值」選擇。",
                   "Choose one of your published duties for the other prefect to take. For unpublished duties, use Draft return planning."))
        pending, busy, selected = None, False, None
        loading = False
        candidates = ui.column().classes("w-full gap-2").props("data-testid=return-candidates")
        inbox_actions = ui.row().classes("w-full")
        selection_label = ui.label().props("data-testid=return-selected")
        note = ui.textarea(L("補當值原因（雙方及 Head 可見，必填）", "Return reason (both parties and Head can see; required)")).classes("w-full").props("autogrow maxlength=1000 data-testid=return-reason")
        preview = ui.column().classes("w-full gap-2").props("data-testid=return-preview")
        confirm = ui.checkbox(L("我同意以上補當值安排", "I agree to the proposed return duty"), value=False).classes("min-h-11").props("data-testid=return-consent")
        confirm.set_visibility(False)
        def invalidate(*, rejected=False):
            nonlocal pending
            if (not busy or rejected) and mutation.alive():
                pending = None
                confirm.set_value(False)
                confirm.set_visibility(False)
                preview.clear()
                button.set_visibility(True)
                button.set_text(L("預覽補當值安排", "Preview the return duty"))
        def choose(item, version):
            nonlocal selected
            if not busy and not loading and not mutation.blocked():
                selected = (item, version)
                selection_label.set_text(duty_label(item))
                invalidate()
        async def load(page=1):
            nonlocal loading
            if busy or loading or mutation.blocked():
                return
            loading = True
            inbox_actions.clear()
            try:
                data = await run.io_bound(lambda: portal.return_candidates(identity, page=page))
                if mutation.alive() and not mutation.blocked():
                    render(data)
            except PermissionError:
                mutation.deny()
            except Exception:
                inbox_actions.clear()
                mutation.note(L("無法更新候選，已填內容保留。", "Unable to refresh duties; input is retained."))
            finally:
                loading = False
        def render(data):
            candidates.clear()
            with candidates:
                for item in data["items"]:
                    with ui.column().classes("w-full border-b py-2 gap-1").props(f'data-testid=return-candidate data-date={item["date"]} data-post={item["post"]}'):
                        ui.label(duty_label(item)).style("overflow-wrap:anywhere")
                        ui.label(L("符合原先約定的補當值條件", "Matches the agreed return terms") if item["withinBounds"] else L("超出原先約定的條件，須重新取得同意", "Outside the agreed return terms. Fresh consent is required"))
                        ui.button(L("選擇這一更", "Choose this duty"), on_click=lambda _, item=item, version=data["obligationVersion"]: choose(item, version)).props("flat data-testid=return-select").classes("min-h-11")
                if not data["items"]:
                    ui.label(L("這一頁暫時沒有可選的當值。", "No duties are available on this page.")).props("role=status")
                _pager(data, load, prefix="return-duty-list")
            with inbox_actions:
                render_empty_return_inbox(inbox, data, available=lambda: not (busy or loading or mutation.blocked()))
        async def save():
            nonlocal pending, busy
            if busy or loading or not button.visible or mutation.blocked():
                return
            busy = True
            for control in (button, note, confirm):
                control.disable()
            try:
                if not selected:
                    review_problem(mutation, L("請選擇用來補當值的一更。", "Choose a duty for the other prefect to take.") if (note.value or "").strip() else
                        L("請選擇當值並填寫原因。", "Choose a duty and provide a reason."))
                    return
                if not (note.value or "").strip():
                    review_problem(mutation, L("請填寫原因。", "Enter a reason."))
                    return
                item, version = selected
                source = {name: item[name] for name in ("date", "post", "seatIndex")}
                if pending is None:
                    try:
                        result, zone = await timed_proposal(portal, lambda: portal.preview_return(identity, item["scheduleId"], source,
                            expected_obligation_version=version, expected_publication_version=item["version"]))
                    except WorkflowConflictError:
                        if await recheck_request(portal, mutation, item["scheduleId"], source, item["version"],
                                                 button, preview, rejected=False):
                            return
                        raise
                    if not mutation.alive():
                        return
                    mutation.note('')
                    pending = (result, "return-submit:"+uuid4().hex)
                    confirm.set_value(False)
                    with preview:
                        proposal_view(result, timezone=zone)
                    confirm.set_visibility(True)
                    button.set_text(L("確認並提交補當值提案", "Confirm and submit return proposal"))
                    return
                if not confirm.value:
                    review_problem(mutation, L("請先明確同意。", "Explicit consent is required."))
                    return
                await mutation.submit(portal.submit_return, (identity, item["scheduleId"], source), dict(
                    expected_obligation_version=version, expected_publication_version=item["version"],
                    preview_fingerprint=pending[0]["fingerprint"], request_reason=note.value,
                    confirmed=True, command_id=pending[1]), expected={"kind": "submission", "proposal": pending[0]},
                    **result_options)
                if mutation.did_not_commit():
                    invalidate(rejected=True)
                    await recheck_request(portal, mutation, item["scheduleId"], source, item["version"], button, preview)
            except PermissionError:
                mutation.deny()
            except Exception as error:
                review_problem(mutation, review_failure(error))
            finally:
                busy = False
                mutation.controls((button, note, confirm), submit=(button, confirm))
        button = ui.button(L("預覽補當值安排", "Preview the return duty"), on_click=save).classes("min-h-11").props("data-testid=return-submit")
        note.on_value_change(lambda _: invalidate() if button.visible else None)
        render(initial)


@ui.page("/members/reciprocal/{identity}/confirm-return")
async def confirm_existing_return(identity: str):
    with surface(L("重新核對補當值安排", "Review the existing return")) as protected:
        inbox = InboxOrigin.from_task()
        receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=return-confirm-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value.get("proposal", {}).get("kind")), test_id="return-confirm", concise=True, retry_backup=True, receipt_feedback=True)
        client = ui.context.client
        inbox_task_link(inbox, L("返回補當值詳情", "Back to return duty details"), "/members/reciprocal/"+identity)
        result_options = inbox_submission_options(inbox, mutation)
        ui.label(L("重新核對補當值安排", "Review the existing return")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        try:
            portal = get_member_portal()
            current = await run.io_bound(lambda: portal.reciprocal_obligation(identity))
            if not mutation.alive():
                return
            if current.get("returnConfirmationClosed"):
                ui.label(L("已過重新確認期限。請返回補當值詳情核對現有安排。",
                           "The confirmation deadline has passed. Return to the duty details to check the current arrangement.")).props(
                    "role=status data-testid=return-confirm-closed")
                return
            preview, zone = await timed_proposal(portal, lambda: portal.preview_return_confirmation(identity, expected_version=current["version"]))
            if not mutation.alive():
                return
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            if not mutation.alive():
                return
            ui.label(L("目前無法重新確認：請核對補當值進度、現有當值、截止時間及 Head 的設定。沒有更改任何安排。",
                "Confirmation unavailable: review the obligation, existing duty, cutoff and Head setup. No arrangements changed.")).props("role=alert")
            return
        body = ui.column().classes("w-full gap-2")
        with body:
            proposal_view(preview, timezone=zone)
        note = ui.textarea(L("重新確認原因（雙方及 Head 可見，必填）", "Reconfirmation reason (both parties and Head; required)")).props("rows=4 maxlength=1000 data-testid=return-confirm-reason").classes("w-full")
        consent = ui.checkbox(L("我同意以這一更補當值，並邀請對方確認", "I consent to this existing duty as the original obligation's return and invite the counterpart"), value=False).classes("min-h-11").props("data-testid=return-confirm-consent")
        busy, pending = False, None
        async def refresh():
            nonlocal busy, pending, current, preview
            if busy or mutation.blocked():
                return
            busy = True
            for element in (note, consent, button, refresh_button):
                element.disable()
            preview = pending = None
            consent.set_value(False)
            body.clear()
            try:
                latest = await run.io_bound(lambda: portal.reciprocal_obligation(identity))
                reviewed, zone = await timed_proposal(portal, lambda: portal.preview_return_confirmation(identity, expected_version=latest["version"]))
                if not mutation.alive():
                    return
                with body:
                    proposal_view(reviewed, timezone=zone)
                current, preview = latest, reviewed
                mutation.note(L("核對內容已更新；原因保留，請重新確認。", "Review updated; reason retained. Confirm again."))
                await client.run_javascript("document.querySelector('[data-testid=return-confirm-receipt]')?.focus({preventScroll:true})")
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("暫時無法確認安排。已保留輸入，請返回查看補當值進度。", "No current arrangement available for confirmation; input retained. Review the obligation."))
            finally:
                busy = False
                if preview is None:
                    mutation.controls((note, refresh_button), submit=(refresh_button,))
                else:
                    mutation.controls((note, consent, button, refresh_button), submit=(button, refresh_button, consent))
        async def submit():
            nonlocal busy, pending
            if busy or preview is None or mutation.blocked():
                return
            if not (note.value or "").strip() or consent.value is not True:
                receipt.set_text(L("請填寫原因並明確確認。", "Provide a reason and explicitly confirm."))
                return
            busy = True
            intent = (preview["fingerprint"], note.value)
            if pending is None or pending[0] != intent:
                pending = (intent, "return-confirmation:"+uuid4().hex)
            for element in (note, consent, button, refresh_button):
                element.disable()
            try:
                await mutation.submit(portal.submit_return_confirmation, (identity,), dict(
                    expected_version=current["version"], preview_fingerprint=preview["fingerprint"],
                    request_reason=intent[1], confirmed=True, command_id=pending[1]),
                    expected={"kind": "submission", "proposal": preview},
                    **result_options)
            finally:
                busy = False
                mutation.controls((note, consent, button, refresh_button), submit=(button, refresh_button, consent))
            if mutation.did_not_commit():
                pending = None
                consent.set_value(False)
                await refresh()

        def changed():
            if not busy and mutation.alive():
                consent.set_value(False)
        note.on_value_change(changed)
        button = ui.button(L("確認並邀請對方核對", "Confirm and invite counterpart review"), on_click=submit).classes("min-h-11").props("data-testid=return-confirm-submit")
        refresh_button = ui.button(L("重新核對目前安排", "Refresh current arrangements"), on_click=refresh).classes("min-h-11").props("flat data-testid=return-confirm-refresh")


async def draft_return_dialog(portal, identity, item, obligation_version, owner, *, inbox, reason, on_back):
    if not owner.alive():
        return
    client = ui.context.client
    from nicegui_app.services.member_exchange_validation import seat_value
    source = seat_value(item["before"])
    try:
        preview, zone = await timed_proposal(portal, lambda: portal.preview_planned_return(identity, item["draftId"], source,
            expected_obligation_version=obligation_version, expected_draft_version=item["draftVersion"]))
    except PermissionError:
        owner.deny()
        return
    except Exception:
        if not owner.alive():
            return
        with client:
            ui.notify(L("安排已變或不可提出申請，請重新整理規劃。", "The arrangement changed or cannot be proposed. Refresh planning."), type="warning")
        return
    if not owner.alive():
        return
    with client:
        _draft_return_dialog_body(portal, identity, item, obligation_version, source, preview, owner, zone,
                                  inbox=inbox, reason=reason, on_back=on_back)


def _draft_return_dialog_body(portal, identity, item, obligation_version, source, preview, owner, zone, *,
                              inbox, reason, on_back):
    with dialog(title=L("提出草稿中的補當值安排", "Propose draft return cover"),
            description=L("雙方同意並由 Head 發布更表後，安排才會生效。", "The change takes effect once both agree and the Head publishes the roster."),
            test_id="draft-return-submit-dialog") as modal:
        proposal_view(preview, timezone=zone)
        note = ui.textarea(L("原因（雙方及 Head 可見，必填）", "Reason (both parties and Head; required)")).classes("w-full").props("rows=3 maxlength=1000 data-testid=draft-return-reason")
        note.set_value(reason)
        consent = ui.checkbox(L("我同意以上安排，並按原有條件邀請補當值的成員確認", "I consent to this exact proposal under the original return terms"), value=False).classes("min-h-11").props("data-testid=draft-return-consent")
        receipt = ui.label().props("role=status aria-live=polite data-testid=draft-return-submit-status")
        mutation = MemberMutation(modal, receipt, describe=lambda value: status_label(value["status"], value["proposal"].get("kind")), test_id="draft-return", parent=owner, concise=True, retry_backup=True, receipt_feedback=True)
        result_options = inbox_submission_options(inbox, mutation)
        present_result = result_options["after"]

        def settled(result):
            if result["backupStatus"] != "pending":
                modal.props(remove="persistent")
                cancel.enable()
            present_result(result)

        result_options["after"] = settled
        busy, pending = False, None
        def ready():
            if not mutation.alive():
                return
            button.set_enabled(not busy and not mutation.blocked() and consent.enabled and bool(str(note.value or "").strip()) and consent.value is True)
        async def submit_proposal():
            nonlocal busy, pending
            if busy or mutation.blocked() or not consent.enabled or not str(note.value or "").strip() or consent.value is not True:
                return
            intent = (preview["fingerprint"], str(note.value).strip())
            if pending is None or pending[0] != intent:
                pending = (intent, "draft-return:"+uuid4().hex)
            busy = True
            modal.props("persistent")
            for control in (button, note, consent, cancel):
                control.disable()
            try:
                await mutation.submit(portal.submit_planned_return, (identity, item["draftId"], source), dict(
                    expected_obligation_version=obligation_version, expected_draft_version=item["draftVersion"],
                    preview_fingerprint=intent[0], request_reason=intent[1], confirmed=True, command_id=pending[1]),
                    expected={"kind": "submission", "proposal": preview},
                    **result_options)
            finally:
                busy = False
                mutation.controls((note, consent, cancel, button), submit=(consent, button))
                if mutation.navigation_locked():
                    cancel.disable()
                else:
                    modal.props(remove="persistent")
                if mutation.did_not_commit():
                    pending = None
                    consent.set_value(False)
                    button.disable()
                    consent.disable()
                    cancel.set_text(L("返回核對", "Back to review"))
                    review_problem(mutation, L("未能送出。返回後會更新草稿，再選同一更可沿用已填的原因。",
                                               "Not sent. Go back to refresh the drafts. Choose the same duty to keep your reason."))
                elif mutation.alive() and mutation.attempt is not None:
                    cancel.set_text(L("關閉（不會撤回已送出的操作）", "Close (does not withdraw a sent request)"))
                ready()
        button = ui.button(L("確認提出補當值安排", "Submit return proposal"), on_click=submit_proposal).classes("min-h-11").props("data-testid=draft-return-submit")
        cancel = ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
        note.on_value_change(lambda _: ready())
        consent.on_value_change(lambda _: ready())
        ready()
    async def closed():
        if mutation.navigation_locked():
            modal.open()
            return
        rejected = mutation.did_not_commit()
        cancelled = mutation.attempt is None
        original_reason = note.value
        mutation.dispose()
        modal.delete()
        if owner.alive() and (cancelled or rejected):
            await on_back(original_reason if rejected else None)
    modal.on("hide", closed)
    modal.open()


async def return_planning(identity: str, *, head=False):
    with surface(L("在草稿安排補當值", "Draft return planning")) as protected:
        inbox = InboxOrigin.from_task()
        back = ("/members/head/reciprocal/" if head else "/members/reciprocal/")+identity
        inbox_task_link(inbox, L("返回補當值紀錄", "Back to the obligation"), back)
        ui.label(L("在草稿安排補當值", "Draft return planning")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        ui.label(L("代崗的風紀從草稿選出自己的一更，讓對方補當值。雙方同意並發布更表後才生效。",
            "The covering prefect offers one of their draft duties. The change takes effect once both agree and the roster is published."))
        receipt = ui.label().props("role=status aria-live=polite data-testid=return-planning-status")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value.get("proposal", {}).get("kind")), test_id="return-planning", concise=True)
        current_page, generation = 1, 0
        opening_proposal, loading = False, False
        proposal_buttons = []

        def has_unsettled_proposal():
            return mutation.blocked() or any(child.navigation_locked() for child in mutation.children)

        retained = {}
        async def open_proposal(portal, item, version, trigger):
            nonlocal opening_proposal
            if opening_proposal or loading or not mutation.alive():
                return
            opening_proposal = True
            before = item["before"]
            key = (item["draftId"], before["date"], before["post"], before["seatIndex"])
            async def on_back(reason):
                if reason is None:
                    mutation.client.run_javascript(f"document.getElementById('{trigger.html_id}')?.focus({{preventScroll:true}})")
                else:
                    retained[key] = reason
                    await load(current_page)
            try:
                await draft_return_dialog(portal, identity, item, version, mutation, inbox=inbox,
                                          reason=retained.get(key, ""), on_back=on_back)
            finally:
                opening_proposal = False
        body = ui.column().classes("return-planning-list w-full gap-4").props("data-testid=return-planning-results data-generation=0 aria-busy=false")
        inbox_actions = ui.row().classes("w-full")
        async def load(page=1):
            nonlocal current_page, generation, loading
            if opening_proposal or not mutation.alive():
                return
            generation += 1
            turn = generation
            loading = True
            inbox_actions.clear()
            refresh_button.disable()
            for control in proposal_buttons:
                if not control.is_deleted:
                    control.disable()
            body.props("aria-busy=true")
            receipt.set_text(L("正在核對最新草稿…", "Reviewing current drafts…"))
            try:
                portal = get_member_portal()
                data = await run.io_bound(lambda: portal.return_planning(identity, page=page, head=head))
                if turn != generation or body.is_deleted or not mutation.alive():
                    return
                current_page = data["page"]
                body.clear()
                proposal_buttons.clear()
                with body:
                    if data["blockedReason"]:
                        ui.label({"existing_or_closed_return": L("已有補當值提案或已生效的安排，或這次補當值已結束。請返回詳情核對。", "A return is already proposed/effective, or the obligation is closed. Review its current state."),
                            "pending_return": L("已有待處理的補當值提案，請先回覆或結束該提案。", "A return proposal is already pending. Handle that proposal first."),
                            "existing_return_responsibility": L("原先負責補當值的成員當日仍有當值，請先核對該更。", "The return provider still has a duty on the original return date. Review that arrangement first."),
                            "first_cover_changed": L("第一段代崗來源已變，需先協調其有效安排。", "The first-cover source changed and needs coordination first."),
                            "account_unavailable": L("參與帳戶或名冊資格有變，請由 Head 核對。", "A participating account or directory binding changed. Head review is needed.")}[data["blockedReason"]]).props("role=status")
                    else:
                        if data["missingConfiguration"]:
                            ui.label(L("Head 尚需完成設定：", "Head setup required: ")+missing_policy_settings(data["missingConfiguration"])).props("role=status")
                        if data["headException"]:
                            ui.label(L("Head 不履行例外仍保留；規劃不會清除例外。", "The Head exception remains; planning does not clear it."))
                        if not data["items"]:
                            ui.label(L("代崗成員在草稿中暫時沒有可讓對方接替的當值。可等候新更表，或查看已發布的當值。補當值仍待安排。",
                                "The covering prefect has no draft duty available for a return. Wait for a new roster or review published duties. The return duty is still owed."))
                        for item in data["items"]:
                            with ui.column().classes("return-planning-item w-full gap-2 py-3").props(
                                f'data-testid=return-planning-item data-date={item["before"]["date"]} data-post={item["before"]["post"]}'):
                                with ui.column().classes("return-planning-duty gap-2"):
                                    before, after = item["before"], item["after"]
                                    ui.label(f"{L('草稿', 'Draft')} v{item['draftVersion']}").classes("text-sm")
                                    if after:
                                        names = proposal_people({"before": [before], "after": [after]})
                                        duty_change(before, after, names=names, original=L("原定當值", "In the draft"),
                                            proposed=L("建議補當值", "Proposed cover"), test_id="return-planning-change")
                                    else:
                                        day, hours, post, room = duty_context(before)
                                        ui.label(f"{day} · {hours}").classes("duty-change-context font-semibold")
                                        ui.label(" · ".join(filter(None, (post, room)))).classes("duty-change-context")
                                        ui.label(before["name"]).classes("duty-change-person")
                                    ui.label({"FEASIBLE": L("符合排更規則", "Meets the scheduling rules"),
                                        "ONE_OFF_REQUIRED": L("這一更超出可當值範圍，須由補當值的風紀另行同意。", "This duty falls outside the return provider’s availability and needs their separate consent."),
                                        "INFEASIBLE": L("暫不可接替", "Cannot take over this duty"),
                                        "NOT_CONFIGURED": L("已核對資格，待 Head 完成補當值設定。", "Eligibility checked; the Head must complete the return-duty settings.")}[item["assessment"]]).props("data-testid=return-planning-assessment")
                                    labels = {"role": L("崗位資格不符", "Post qualification"), "leave": L("該日不可當值", "Unavailable on that date"),
                                        "training": L("當值日未有有效培訓紀錄", "No valid training record on this duty date"),
                                        "occupied": L("已有其他當值", "Another duty is already assigned"), "adjacent_occupied": L("前後一天已有當值", "A duty is already assigned on the preceding or following day"),
                                        "same_day": L("草稿同日已有當值", "Already assigned that draft date"), "adjacent_day": L("草稿前後一天已有當值", "A draft duty is on the preceding or following day"),
                                        "inactive": L("名冊資格已失效", "Inactive directory eligibility"), "final_state": L("整份最終安排仍有規則衝突", "Whole-plan validation conflict"),
                                        "weekly_limit": L("已達每週當值次數上限", "Weekly duty limit reached"),
                                        "period_limit": L("已達統計期間的當值次數上限", "Duty limit for the selected period reached"),
                                        "cutoff": L("已過補當值安排的生效期限", "Return application cutoff passed")}
                                    for code in item["reasons"]:
                                        ui.label(labels[code])
                                    if not item["withinBounds"]:
                                        ui.label(L("超出原約定範圍，不能沿用舊範圍同意。", "Outside the original bounds; previous bounded consent cannot apply."))
                                    if item["draftLocked"]:
                                        ui.label(L("這項草稿安排已鎖定，須先由 Head 解鎖才能更改。", "This draft duty is locked. The Head must unlock it before it can be changed."))
                                if item.get("workload"):
                                    with ui.column().classes("return-planning-effect gap-2"):
                                        render_workload_summary(item["workload"])
                                        with ui.element("details").classes("duty-change-details"):
                                            with ui.element("summary"):
                                                    ui.label(L("查看試算詳情", "View estimate details"))
                                            render_workload(item["workload"])
                                if not head and data["role"] == "entitled" and not item["draftLocked"] and item["assessment"] in {"FEASIBLE", "ONE_OFF_REQUIRED"}:
                                    proposal_buttons.append(ui.button(L("核對並提出補當值安排", "Review and propose return cover"),
                                        on_click=lambda event, item=item, version=data["obligationVersion"]: open_proposal(portal, item, version, event.sender)).classes("min-h-11").props("data-testid=return-planning-propose"))
                        if data["role"] == "entitled":
                            inbox_task_link(inbox, L("核對已發布的當值，再提出補當值安排", "Review published duties and propose formal return cover"),
                                "/members/reciprocal/"+identity+"/return").classes("min-h-11").props("data-testid=return-planning-published")
                        _pager(data, load, prefix="return-planning")
                if not head and data['role'] == 'entitled' and not has_unsettled_proposal():
                    with inbox_actions:
                        render_empty_return_inbox(inbox, data,
                            available=lambda: not (loading or opening_proposal or has_unsettled_proposal()))
                receipt.set_text(L("已重新核對，當值安排維持不變。", "Refreshed. Duty arrangements are unchanged.") if turn > 1 else "")
                body.props(f"data-generation={turn}")
            except PermissionError:
                mutation.deny()
            except Exception:
                if turn == generation and mutation.alive():
                    inbox_actions.clear()
                    receipt.set_text(L("未能核對最新來源；先前結果可能已過時，沒有改動任何安排。可重新整理。",
                        "Current sources could not be reviewed; previous results may be stale. No arrangements changed. Refresh to retry."))
            finally:
                if turn == generation and mutation.alive() and not body.is_deleted:
                    loading = False
                    body.props("aria-busy=false")
                    refresh_button.enable()
        refresh_button = ui.button(L("重新整理規劃", "Refresh planning"), on_click=lambda: load(current_page)).classes("min-h-11").props("flat data-testid=return-planning-refresh")
        await load()


@ui.page("/members/reciprocal/{identity}/planning")
async def own_return_planning(identity: str):
    await return_planning(identity)


@ui.page("/members/head/reciprocal/{identity}/planning")
async def head_return_planning(identity: str):
    await return_planning(identity, head=True)
