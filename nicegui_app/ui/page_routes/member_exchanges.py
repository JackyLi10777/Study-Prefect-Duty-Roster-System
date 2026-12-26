"""Member exchange proposals and truthful consent/review/application stages."""
from urllib.parse import urlencode
from uuid import uuid4
from nicegui_app.ui.collaboration_policy_labels import missing_policy_settings
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_deadline import readable_deadline
from nicegui_app.ui.inbox_navigation import InboxOrigin, inbox_task_link, render_inbox_receipt_return
from nicegui_app.ui.trial_navigation import guarded_navigation_link
from nicegui_app.ui.member_workflow_tour import unavailable_duty
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.i18n import t
from nicegui_app.ui.head_review_workbench import head_exchange_chrome, head_exchange_destination, review_groups, review_heading
from nicegui_app.ui.business_labels import display_business_name
from nicegui_app.services.roster_presentation import service_search_terms
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.member_workload import render_workload, render_workload_summary
from nicegui_app.ui.member_exchange_workbench import recheck_request, review_problem, review_failure, exchange_chrome, request_chrome, source_view, arrangement_view, duty_context, duty_change, request_method_switch, no_request_candidates, proposal_people
from nicegui_app.ui.workflow_navigation import render_back_action, render_task_navigation


def effect_text(proposal, status=None):
    """Describe when this proposal takes effect, using its recorded terms and current stage."""
    kind = proposal.get("kind")
    draft_return = kind == "DRAFT_RECIPROCAL_RETURN"
    if status == "APPLIED":
        if kind == "RECIPROCAL_WAIVER":
            return L("已豁免這次補當值。更表維持不變。", "The obligation was waived. The roster stayed the same.")
        if kind == "RECIPROCAL_RECONFIRM":
            return L("已確認以原有一更補當值。更表維持不變。", "The existing duty was confirmed as the return. The roster stayed the same.")
        if draft_return or kind == "RECIPROCAL_RETURN":
            return L("已排定補當值，待當值時段結束後核對。", "The return duty was scheduled. Fulfilment is settled separately.")
        if kind == "RECIPROCAL_COVER":
            return L("代崗已生效。申請人須補當值。", "The cover took effect and created a return obligation.")
        return L("這次更改已生效。最新當值見現行更表。", "This change took effect. See the current roster for the latest duties.")
    if status in {"DECLINED", "CANCELLED", "EXPIRED", "INVALIDATED", "NEEDS_RECONFIRMATION"}:
        return L("這宗申請沒有改動更表或補當值安排。", "This request made no change to the roster or return obligation.")
    if status == "DEADLINE_EXTENDED":
        return L("只延長了處理期限，當值維持原安排。", "Only the deadline changed. Duties stayed the same.")
    if status not in {None, "WAITING_RECIPIENT", "WAITING_HEAD", "AWAITING_PUBLICATION"}:
        return L("請按這宗申請的處理紀錄核對生效情況。", "Check the request history to see whether it took effect.")

    steps = []
    if status is None:
        if (draft_return or kind == "RECIPROCAL_RETURN") and proposal.get("usesBoundConsent") is True:
            steps.append(L("你確認送出，沿用雙方已同意的範圍", "You submit under the terms both parties already agreed"))
        elif (draft_return or kind == "RECIPROCAL_RETURN") and "usesBoundConsent" not in proposal:
            steps.append(L("核對雙方的補當值同意紀錄", "Check the recorded consent for this return"))
        else:
            steps.append(L("你確認送出，對方同意", "You submit and the other member agrees"))
    elif status == "WAITING_RECIPIENT":
        steps.append(L("受邀人同意", "The invited member agrees"))
    if status == "WAITING_HEAD" or (status != "AWAITING_PUBLICATION" and proposal.get("review") == "HEAD_REQUIRED"):
        steps.append(L("Head 批准", "Head approves"))
    elif status != "AWAITING_PUBLICATION" and proposal.get("review") != "NO_MANUAL_REVIEW":
        steps.append(L("完成適用的審核", "Any required review is completed"))

    if draft_return:
        steps.append(L("發布這份草稿時，補當值安排會一併生效", "The return takes effect when this draft is published"))
    elif kind == "RECIPROCAL_WAIVER":
        steps.append(L("豁免這次補當值，保留原更表", "The obligation is waived and the roster stays the same"))
    elif kind == "RECIPROCAL_RECONFIRM":
        if status == "AWAITING_PUBLICATION" or proposal.get("applicationMode") == "AWAITING_PUBLICATION":
            steps.append(L("由其中一方按「確認以這一更補當值」", "Either party selects “Confirm this duty as the return”"))
        steps.append(L("以這一更補當值，更表維持不變", "The existing duty counts as the return and the roster stays the same"))
    elif status == "AWAITING_PUBLICATION" or proposal.get("applicationMode") == "AWAITING_PUBLICATION":
        steps.append(L("由申請人或對方套用後，更表才更新", "Either party applies the change to update the roster"))
    elif proposal.get("applicationMode") == "IMMEDIATE":
        steps.append(L("更表隨即更新", "The roster updates immediately"))
    else:
        steps.append(L("實際套用後更表才更新", "The roster changes only when the request is applied"))
    return " → ".join(steps)


def status_label(status, kind=None, *, awaiting_your_reply=False):
    if status == "WAITING_RECIPIENT" and awaiting_your_reply:
        return L("待你回覆；當值未改變", "Your reply is needed; duties unchanged")
    if status == "DEADLINE_EXTENDED":
        return L("期限例外已記錄；不代表同意、批准或發布", "Deadline exception recorded; not consent, approval or publication")
    if kind == "DRAFT_RECIPROCAL_RETURN" and status == "AWAITING_PUBLICATION":
        return L("已同意補當值，待更表發布後生效", "Return agreed; awaiting roster publication, not yet effective")
    if kind == "RECIPROCAL_RECONFIRM":
        label = {"WAITING_RECIPIENT": L("等待對方重新確認補當值安排", "Awaiting renewed consent to the existing return"),
            "WAITING_HEAD": L("雙方已重新同意，等待 Head 審核", "Both reconfirmed; awaiting Head review"),
            "AWAITING_PUBLICATION": L("已同意，待確認這次補當值", "Agreed; awaiting confirmation of this return duty"),
            "APPLIED": L("已重新確認補當值，更表維持不變", "Return reconfirmed; roster unchanged")}.get(status)
        if label:
            return label
    if kind == "REVERSAL":
        label = {"WAITING_RECIPIENT": L("等待對方同意恢復；現行當值不變", "Awaiting restoration consent; current duties unchanged"),
            "WAITING_HEAD": L("雙方同意恢復，等待 Head 審核", "Both consented to restoration; awaiting Head review"),
            "AWAITING_PUBLICATION": L("雙方已同意恢復，等待套用；現行當值不變", "Restoration agreed; awaiting application, current duties unchanged"),
            "APPLIED": L("已恢復雙方原有安排", "Both parties’ original duties restored")}.get(status)
        if label:
            return label
    if kind == "RECIPROCAL_WAIVER":
        return {"WAITING_RECIPIENT": L("等候對方回覆，暫未豁免補當值", "Waiting for waiver consent; obligation remains open"),
            "WAITING_HEAD": L("雙方同意，等待 Head 豁免審核", "Both consented; awaiting Head waiver review"),
            "APPLIED": L("已豁免；發布當值不變", "Waived; published duties unchanged"),
            "DECLINED": L("豁免申請未獲接納。", "Waiver request declined."), "CANCELLED": L("豁免邀請已撤回", "Waiver invitation withdrawn"),
            "EXPIRED": L("豁免回覆期限已過；未獲豁免", "Waiver reply expired; not waived"),
            "INVALIDATED": L("補當值安排已更改，豁免申請已失效", "Obligation changed; waiver proposal invalidated")}[status]
    return {
        "WAITING_RECIPIENT": L("等待對方回覆；當值未改變", "Waiting for counterpart; duties unchanged"),
        "WAITING_HEAD": L("雙方已同意，等待 Head 審核", "Both consented; awaiting Head review"),
        "AWAITING_PUBLICATION": L("已同意，等待套用；當值未改變", "Agreed; awaiting application, duties unchanged"),
        "APPLIED": L("調更已生效", "Duty change effective"),
        "DECLINED": L("申請未獲接納，當值不變。", "Request declined. Duties are unchanged."),
        "CANCELLED": L("申請人已撤回邀請", "Applicant withdrew the invitation"),
        "EXPIRED": L("回覆期限已過，當值不變。", "The reply deadline has passed. Duties are unchanged."),
        "INVALIDATED": L("條件已改變，提案失效；請重新核對當值", "Conditions changed; proposal invalidated. Review current duties"),
        "NEEDS_RECONFIRMATION": L("進入緊急時段，需重新提案及同意", "Emergency boundary crossed; a new proposal and consent are required"),
    }[status]


def request_actions(request, *, head=False):
    from nicegui_app.services.member_request_actions import request_actions as current_request_actions
    return current_request_actions(request, head=head)


def request_state_label(request, actions):
    if request.get("recheck") == "pending":
        return L("請核對最新安排", "Review the latest arrangements")
    if request.get("recheck") == "changed":
        return L("安排有變，這項申請未能生效", "Arrangements have changed. This request cannot take effect.")
    if request.get("displayTime", {}).get("replyClosed"):
        return L("回覆期限已過，當值維持原安排", "Reply deadline passed. Duties are unchanged.")
    return status_label(request["status"], request["proposal"].get("kind"), awaiting_your_reply="accept" in actions)


def next_actor_text(request, actions):
    if request.get("recheck") or request.get("displayTime", {}).get("replyClosed"):
        return ""
    kind = request["proposal"].get("kind")
    if request["status"] == "AWAITING_PUBLICATION":
        if kind == "DRAFT_RECIPROCAL_RETURN":
            return L("下一步：由 Head 核對並發布這份更表；目前當值尚未改變。",
                "Next: the Head reviews and publishes this roster; current duties are unchanged.")
        if kind == "RECIPROCAL_RECONFIRM":
            return L("核對後按「確認以這一更補當值」。已發布的當值維持不變。",
                "Next: review and select Confirm this duty as the return; published duties stay unchanged.") if "apply" in actions else L(
                "等候其中一方確認以這一更補當值。已發布的當值維持不變。",
                "Next: either party confirms this duty as the return; published duties stay unchanged.")
        return L("下一步：核對後使用下方套用操作；套用前目前當值不變。",
            "Next: review and use Apply below; current duties remain unchanged until application.") if "apply" in actions else L(
            "下一步：由申請人或對方核對並套用；目前當值尚未改變。",
            "Next: the applicant or counterpart must review and apply; current duties are unchanged.")
    if request["status"] == "INVALIDATED":
        return L("申請已失效；請核對目前安排，再提出新申請。",
            "This request is no longer valid. Review current duties and submit a new request.")
    if request["status"] == "APPLIED" and kind == "RECIPROCAL_RECONFIRM":
        return L("已確認以這一更補當值。更表維持不變，可查看最新補當值安排。",
            "This duty is confirmed as the return; the roster is unchanged. View the current return arrangement.")
    if request["status"] == "WAITING_RECIPIENT":
        return L("請先查看申請內容，再選擇同意或不同意。", "Read the request, then choose whether to agree.") if "accept" in actions else L(
            "等候受邀人核對及回覆。", "The invited member reviews and replies next.")
    if request["status"] == "WAITING_HEAD" and "approve" in actions:
        return L("請核對申請，再決定是否批准。", "Review the request, then decide whether to approve.")


def current_duty_link(proposal, *, head):
    # A restoration can span more than one roster. Show all duties in that case.
    query = {"task": "published"} if head else {}
    if proposal.get("scheduleId") and len(proposal.get("reviewedPublications", ())) <= 1:
        query["publication"] = proposal["scheduleId"]
    path = "/members/head" if head else "/members"
    label = L("核對已發布更表", "Review published rosters") if head else L("核對我的最新當值", "Check my current duties")
    return label, path + ("?" + urlencode(query) if query else "")


def duty_label(item, name=None):
    person = name if name is not None else item['name']
    return " · ".join(filter(None, (*duty_context(item), person)))


def _deadline_line(label, value):
    with ui.element("div").classes("exchange-deadline") as line:
        ui.label(label).classes("font-semibold")
        ui.label(value)
    return line


def proposal_view(proposal, *, consented_scopes=(), status=None, effective_at=None, compact=False, timezone=None,
                  reply_closed=False):
    applied = status == "APPLIED"
    waiting_for_consent = not reply_closed and status in {None, "WAITING_RECIPIENT"}
    ended = reply_closed or status in {"DECLINED", "CANCELLED", "EXPIRED", "INVALIDATED", "NEEDS_RECONFIRMATION"}

    def effect():
        if reply_closed:
            return
        with ui.element("section").classes("duty-change-effect").props("data-testid=request-effect"):
            if applied and effective_at and proposal.get("kind") in {None, "DIRECT", "ONE_WAY_COVER"}:
                ui.label(L("生效時間", "Effective time")).classes("font-semibold")
                ui.label(effective_at)
                return
            ui.label(L("處理結果", "Outcome") if ended else L("生效安排", "When it takes effect")).classes("font-semibold")
            line = ui.label(effect_text(proposal, status))
            if proposal.get("kind") == "DRAFT_RECIPROCAL_RETURN":
                line.props("data-testid=draft-return-publication-pending")
            if applied and effective_at:
                ui.label(L("記錄的生效時間", "Recorded effective time") + " · " + effective_at)

    def workload(source=None):
        value = proposal.get("workload")
        if not compact and value:
            render_workload_summary(value, history=applied)
            with ui.element("details").classes("duty-change-details"):
                with ui.element("summary"):
                    ui.label(L("查看編排及公平權重詳情", "View scheduling and fairness details"))
                if source:
                    ui.label(source).classes("text-sm")
                render_workload(value, history=applied)
        elif source and not compact:
            ui.label(source).classes("text-sm")

    def technical(text):
        if not compact:
            ui.label(text)
    def cutoff(label):
        if not compact:
            from nicegui_app.services.member_display_time import school_deadlines
            instant = proposal["finalCutoff"]
            local = school_deadlines(timezone, reply=None, final=instant)["final"]
            _deadline_line(label, readable_deadline(local or instant, english=L(False, True), zone=timezone or "UTC"))
    def return_terms():
        from .member_reciprocal import terms_view
        if applied or ended or proposal.get("kind") in {"DRAFT_RECIPROCAL_RETURN", "RECIPROCAL_RETURN", "RECIPROCAL_RECONFIRM"}:
            with ui.element("details").classes("duty-change-details"):
                with ui.element("summary"):
                    ui.label(L("查看提案所列的補當值條件", "View the return terms in this proposal"))
                terms_view(proposal["returnTerms"], historical=True, heading=False, post_labels=proposal.get("postLabels"), post_labels_zh=proposal.get("postLabelsZh"))
        else:
            terms_view(proposal["returnTerms"], post_labels=proposal.get("postLabels"), post_labels_zh=proposal.get("postLabelsZh"))
    if proposal.get("kind") == "DRAFT_RECIPROCAL_RETURN":
        ui.label(L("本次補當值安排", "Return duty in this request")).classes("font-semibold")
        arrangement_view(proposal, applied=applied)
        effect()
        return_terms()
        if proposal.get("oneOffRequired"):
            ui.label(L("這一更涉及單次例外。", "This return included a one-off exception.") if not waiting_for_consent else
                L("這一更超出可當值範圍，須由補當值的風紀另行同意。", "The return provider must consent to the one-off exception for this duty."))
        if not proposal["withinBounds"]:
            ui.label(L("本次補當值超出原約定範圍。", "This return was outside the original bounds.") if not waiting_for_consent else
                L("超出原約定範圍，須雙方另行同意。", "Both parties must consent separately to this out-of-bounds return."))
        cutoff(L("最後套用期限", "Final application cutoff"))
        workload()
        technical(L("核對草稿版本", "Reviewed draft version")+f" v{proposal['draftVersion']} · "+L("政策", "Policy")+f" v{proposal['policyRevision']}")
        return
    if proposal.get("kind") == "RECIPROCAL_RECONFIRM":
        ui.label(L("重新確認補當值安排", "Reconfirm the existing return duty")).classes("font-semibold").props("data-testid=return-confirmation-preview")
        previous, current = proposal["supersedesReturn"]["assignment"], proposal["before"][0]
        people = proposal_people({"before": [previous], "after": [current]})
        duty_change(previous, current, names=people,
                    original=L("先前同意（歷史）", "Previous consent"), proposed=L("本次核對", "Reviewed here"))
        effect()
        workload()
        ui.label(L("只更新這次補當值的依據。更表、服務分鐘及出席紀錄維持不變。",
            "Only the return duty linked to this obligation changes. Assignments, minutes and attendance records stay the same."))
        technical(f"v{proposal['publicationVersion']} · "+L("政策", "policy")+f" v{proposal['policyRevision']}")
        cutoff(L("最後確認期限", "Final confirmation cutoff"))
        return_terms()
        if not proposal["withinBounds"]:
            ui.label(L("這項安排超出原先同意的範圍。", "This arrangement falls outside the original terms.") if not waiting_for_consent else
                L("安排超出原範圍；本次必須重新取得雙方精確同意。", "Outside the original bounds; fresh exact consent from both parties is required."))
        if proposal.get("obligationException"):
            ui.label(L("Head 例外保留：", "Head exception remains: ")+(proposal["obligationException"]["evidence"]["reason"] or L("未填寫原因", "No reason provided")))
        return
    if proposal.get("kind") == "RECIPROCAL_WAIVER":
        from .member_reciprocal import obligation_status
        ui.label(L("豁免這次補當值", "Waive this return-cover obligation")).classes("font-semibold")
        ui.label(L("核對提案時的補當值進度：", "Obligation status reviewed by this proposal: ")+
            obligation_status(proposal["obligationStatus"])).props("data-testid=waiver-reviewed-state")
        if proposal.get("obligationException"):
            ui.label(L("本提案綁定的 Head 例外：", "Head exception bound to this proposal: ")+
                (proposal["obligationException"]["reason"] or L("未填寫原因", "No reason provided"))).style("overflow-wrap:anywhere").props("data-testid=waiver-reviewed-exception")
        ui.label(L("原代崗紀錄：", "Original cover: ")+duty_label(proposal["firstCover"]["assignment"])).style("overflow-wrap:anywhere")
        if proposal["returnArrangement"]:
            ui.label(L("已發布的補當值安排會保留：", "Published return duty will NOT be cancelled: ")+duty_label(proposal["returnArrangement"]["assignment"])).style("overflow-wrap:anywhere")
        ui.label(L("只豁免這次補當值，未生效的提案會失效。已發布的當值、服務分鐘及日後資格維持不變，亦不會記為已完成。",
            "Waiver closes only this obligation. It is not fulfilment, duty cancellation, a minutes adjustment or a future exemption. Unapplied return proposals become invalid."))
        workload()
        effect()
        technical(f"v{proposal['obligationVersion']} · "+L("政策", "policy")+f" v{proposal['policyRevision']}")
        return
    if proposal.get("kind") in (None, "DIRECT"):
        ui.label(L("此申請的安排紀錄", "Arrangements recorded by this request") if applied else
            L("核對雙方安排", "Review both duties")).classes("font-semibold").props("role=heading aria-level=2")
    else:
        ui.label(L("這次已套用的安排", "Assignments applied by this request") if applied else
            L("提議更改的當值", "Proposed duty changes")).classes("font-semibold")
    if proposal.get("kind") == "REVERSAL":
        if proposal.get("currentReturnRestoration"):
            ui.label(L("雙方須重新同意由誰負責目前崗位。下列日期、崗位及時段維持不變，舊有補當值崗位不會恢復。",
                "This newly agreed restoration uses the current return post, not the superseded post. The current dates, posts and times below stay unchanged; fresh consent from both parties is required.")).props("data-testid=reversal-current-return")
        ui.label(L("這是新的雙方恢復申請，不是撤回邀請或單方面取消當值。只恢復下列當值，其他安排不變。",
            "This is a new bilateral restoration, not an invitation withdrawal or unilateral duty cancellation. Only the following assignments change."))
        ui.label(L("下列當值已一併恢復。補當值仍未記為完成或豁免。",
            "The assignments below were restored together, not fulfilled or waived.") if applied else
            L("安排生效前，仍按原更表當值。代崗及補當值會一併恢復，不會記為已完成或豁免。",
            "Current duties remain effective until application. Cover and effective return legs are restored together, not marked fulfilled or waived."))
        if proposal.get("obligationException"):
            ui.label(L("已記錄的 Head 例外將保留於歷史：", "Recorded Head exception remains in history: ")+
                (proposal["obligationException"]["evidence"]["reason"] or L("未填寫原因", "No reason provided"))).style("overflow-wrap:anywhere")
    arrangement_view(proposal, applied=applied)
    effect()
    if proposal.get("kind") == "ONE_WAY_COVER":
        ui.label(L("這次只需代崗，毋須補當值。",
            "One-way cover for this duty. No return duty is owed.")).props("data-testid=request-mode-terms")
    if proposal.get("kind") == "RECIPROCAL_COVER":
        if not ended:
            ui.label(L("可到「補當值安排與進度」核對詳情。", "See Return duty arrangements and progress for this return duty.") if applied else
                L("代崗生效後，申請人須按以下條件補當值。", "Once cover takes effect, the applicant owes a return duty on these terms.")).props("data-testid=request-mode-terms")
        return_terms()
    if proposal.get("kind") == "RECIPROCAL_RETURN":
        return_terms()
        if not ended and not applied:
            ui.label(L("這次只更改原有的補當值安排，毋須多補一更。",
                       "This changes the existing return duty. No extra duty is due."))
        if proposal.get("supersedesReturn"):
            if waiting_for_consent:
                ui.label(L("雙方須重新確認，才可取代上次的補當值安排。原有紀錄會保留。",
                           "Both parties must agree to replace the previous return duty. Its record will be kept.")).props("data-testid=return-supersedes")
            ui.label(L("上次補當值安排：", "Previous return (history): ")+duty_label(proposal["supersedesReturn"]["assignment"])).style("overflow-wrap:anywhere")
        if not proposal["withinBounds"]:
            ui.label(L("這一更超出原先同意的可補當值的範圍。", "This duty falls outside the original return terms."))
    for scope in proposal.get("oneOffRequested", ()):
        role = L("申請人", "Applicant") if scope["party"] == "applicant" else L("對方", "Counterpart")
        if scope in consented_scopes:
            state = L("已另行同意的單次例外", " agreed to this exception")
        elif waiting_for_consent:
            state = L("需親自同意的單次例外", " must agree to this exception")
        else:
            if scope["party"] != "applicant":
                role = L("獲邀風紀", "Invited prefect")
            state = L("的單次例外（未確認）", "'s exception (unconfirmed)")
        day, hours, post, room = duty_context(scope)
        with ui.element("div").classes("exchange-exception"):
            ui.label(role + state).classes("font-semibold")
            ui.label(day)
            ui.label(hours)
            ui.label(" · ".join(filter(None, (post, room))))
    cutoff(L("最後套用期限", "Final application cutoff"))
    workload(L(f"提案來源 v{proposal['publicationVersion']} · 調更規則 v{proposal['policyRevision']}",
               f"Reviewed publication v{proposal['publicationVersion']} · policy v{proposal['policyRevision']}"))


def weekday_checkbox(proposal, party):
    if not any(item["party"] == party for item in proposal.get("oneOffRequested", ())):
        return None
    ui.label(L("這一更超出你的可當值範圍。原有日期、時段及崗位限制會保留，請假、資格及撞更規則仍然適用。",
        "This duty falls outside your availability. Your usual days, times and post limits stay in place. Leave, eligibility and clash rules still apply."))
    return ui.checkbox(L("我同意例外，只限這一更", "I agree to an exception for this duty only"),
        value=False).classes("min-h-11").props("data-testid=exchange-weekday-consent")


# Give a phone switching networks time to reclaim this form in memory.
# MemberLive rechecks the source and clears any earlier consent on reconnect.
@ui.page("/members/exchanges/new", reconnect_timeout=20)
async def new_exchange(publication: str = "", date: str = "", post: str = "", index: int = 0, version: int = 0):
    title = t("member_request_swap")
    with surface(title) as protected:
        request_chrome(protected, title)
        receipt = ui.label().props("role=status aria-live=polite data-testid=exchange-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value.get("proposal", {}).get("kind")), test_id="exchange", concise=True, retry_backup=True, receipt_feedback=True)
        mutation.result_link.props("data-testid=exchange-open-result")
        reminder = ui.column().classes("w-full gap-0 empty:hidden")

        def submitted(value):
            editor.set_visibility(False)
            reminder.clear()
            if value["backupStatus"] != "pending":
                from nicegui_app.services.member_display_time import exchange_deadlines
                from nicegui_app.ui.member_message import show_request_reminder
                with reminder:
                    show_request_reminder(portal, value, mutation)
                    proposal = value["proposal"]
                    if value["status"] == "WAITING_RECIPIENT" and proposal["policyRevision"] == readiness["revision"]:
                        stop = proposal.get("ordinaryCutoff") if (
                            readiness["stopAtOrdinaryCutoff"] and not proposal.get("initialEmergency", True)) else None
                        clock = exchange_deadlines(readiness.get("timezone"), value, stop)
                        render_request_deadline({**value, "displayTime": clock}, "reply", test_id="exchange-reply-deadline")

        try:
            portal = get_member_portal()
            source = {"date": date, "post": post, "seatIndex": index}
            choices = await run.io_bound(lambda: portal.exchange_choices(publication, source, expected_version=version or None))
            readiness = await run.io_bound(portal.readiness)
            revision = await run.io_bound(portal.home_revision)
            if not mutation.alive():
                return
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            if not mutation.alive():
                return
            unavailable_duty(L("此當值暫時不能互調。請返回「我的當值」重新選擇。", "This duty is unavailable for a swap. Go back to My duties and choose again."))
            return
        with ui.column().classes("w-full") as editor:
            source_view(choices["source"])
            method_fields = []
            busy = stale = False
            request_method_switch(portal, mutation, 'exchange', publication, source, lambda: choices['version'],
                                  method_fields, lambda: busy or stale)
            if readiness["exchange"]:
                unavailable_duty(L("Head 尚需設定：", "Head setup required: ") + missing_policy_settings(readiness["exchange"]))
                return
            def available_targets():
                return {str(i): item for i, item in enumerate(choices["targets"]) if not item["reserved"]}

            no_swap = L("目前沒有可互調的當值。可改選申請方式，或稍後再試。",
                        "No duty is available to swap. Try another request method or check again later.")
            targets = available_targets()
            if not targets:
                no_request_candidates(no_swap, test_id="exchange-recheck")
                return
            stage = ui.label(L("1 填寫調更安排", "1 Enter the exchange details")).classes('sy-flow-stage').props('role=status aria-live=polite data-testid=exchange-stage')
            selection = ReferenceSearchSelect({i: duty_label(item)
                for i, item in targets.items()}, reference=lambda i: service_search_terms(targets[i]["post"], targets[i].get("postLabel")),
                label=L("對方當值（必選）", "Counterpart duty (required)")).classes("w-full").props("data-testid=exchange-target")
            empty = ui.label(no_swap).props("role=status data-testid=duty-request-unavailable")
            empty.set_visibility(False)
            reason = ui.textarea(L("調更原因（雙方及 Head 可見，必填）", "Reason (both parties and Head can see it; required)")).props("autogrow maxlength=1000 data-testid=exchange-reason").classes("w-full")
            feedback = ui.column().classes("w-full gap-2 empty:hidden")
            preview_body = ui.column().classes("w-full gap-2").props("data-testid=exchange-preview")
            consent = ui.checkbox(L("我同意以上安排，邀請對方確認", "I agree and invite the other prefect to confirm"), value=False).classes("min-h-11").props("data-testid=exchange-consent")
            consent.set_visibility(False)
        pending = None
        one_off = None
        method_fields.extend((selection, reason, consent))
        def invalidated(*, rejected=False):
            nonlocal pending, one_off
            if (not busy or rejected) and mutation.alive():
                pending = None
                one_off = None
                consent.set_value(False)
                consent.set_visibility(False)
                preview_body.clear()
                button.set_text(L("核對調更提案", "Review exchange proposal"))
                stage.set_text(L("1 填寫調更安排", "1 Enter the exchange details"))
        async def save():
            nonlocal pending, busy, one_off
            if busy or stale or not button.visible or mutation.blocked():
                return
            busy = True
            for control in (button, selection, reason, consent):
                control.disable()
            if one_off:
                one_off.disable()
            try:
                if selection.value not in targets:
                    review_problem(mutation, L("請選擇對方當值。", "Choose the duty to swap with.") if (reason.value or "").strip() else
                        L("請選擇對方當值並填寫原因。", "Select the counterpart duty and provide a reason."))
                    return
                if not (reason.value or "").strip():
                    review_problem(mutation, L("請填寫原因。", "Enter a reason."))
                    return
                item = targets[selection.value]
                target = {key: item[key] for key in ("date", "post", "seatIndex")}
                if pending is None:
                    value = await run.io_bound(lambda: portal.preview_exchange(publication, source, target, expected_version=choices["version"]))
                    if stale or not mutation.alive():
                        return
                    mutation.note('')
                    pending = (value, "exchange-submit:" + uuid4().hex)
                    consent.set_value(False)
                    with preview_body:
                        proposal_view(value, timezone=readiness.get("timezone"))
                        one_off = weekday_checkbox(value, "applicant")
                        ui.label(L("邀請尚未送出。", "The invitation has not been sent."))
                    button.set_text(L("確認並提出邀請", "Confirm and submit invitation"))
                    consent.set_visibility(True)
                    stage.set_text(L("2 核對安排並送出邀請", "2 Check the swap and send the invitation"))
                    return
                if consent.value is not True:
                    review_problem(mutation, L("請核對雙方安排，勾選同意後再發出邀請。", "Review both duties and tick the box before sending the invitation."))
                    return
                if one_off is not None and not one_off.value:
                    review_problem(mutation, L("請先勾選同意這項單次例外。", "Confirm the one-off exception before sending."))
                    return
                await mutation.submit(portal.submit_exchange, (publication, source, target), dict(
                    expected_version=choices["version"], preview_fingerprint=pending[0]["fingerprint"],
                    request_reason=reason.value, confirmed=True, command_id=pending[1],
                    one_off_confirmed=one_off.value if one_off is not None else False),
                    expected={"kind": "submission", "proposal": pending[0]}, after=submitted)
                if mutation.did_not_commit():
                    invalidated(rejected=True)
                    await recheck_request(portal, mutation, publication, source, choices["version"], button, feedback)
            except PermissionError:
                lost_access()
            except Exception as error:
                if isinstance(error, WorkflowConflictError) and await recheck_request(
                        portal, mutation, publication, source, choices["version"], button, feedback, rejected=False):
                    return
                review_problem(mutation, review_failure(error))
            finally:
                busy = False
                mutation.controls((selection, reason, button, consent, one_off), submit=(button, consent, one_off))
                if stale and mutation.alive() and not button.is_deleted:
                    button.disable()
        with editor:
            button = ui.button(L("核對調更提案", "Review exchange proposal"), on_click=save).props("data-testid=exchange-submit").classes("min-h-11")
        selection.on_value_change(invalidated)
        reason.on_value_change(invalidated)

        def lost_access():
            mutation.deny()

        def mark_stale():
            nonlocal stale
            if not mutation.alive() or mutation.settled_receipt:
                return
            stale = True
            invalidated()
            button.disable()
            consent.disable()
            mutation.note(L("未能核對最新狀態；輸入保留，請重新核對後再確認。", "Latest state could not be verified. Input retained; refresh before confirming."))

        async def changed(current):
            nonlocal choices, targets, stale
            if mutation.settled_receipt:
                return
            if busy or mutation.unresolved():
                # The in-flight command keeps its identity. Never auto-resubmit.
                mark_stale()
                raise WorkflowConflictError("Wait for the current command receipt before refreshing.")
            if not stale:
                stale = True
                button.disable()
            invalidated()
            try:
                refreshed = await run.io_bound(portal.exchange_choices, publication, source)
            except WorkflowConflictError:
                if await recheck_request(portal, mutation, publication, source, choices["version"],
                                         button, feedback, rejected=False):
                    return
                raise
            if not live.alive() or protected.is_deleted or selection.is_deleted or mutation.settled_receipt:
                return
            feedback.clear()
            prior = targets.get(selection.value)
            choices = refreshed
            targets = available_targets()
            empty.set_visibility(not targets)
            selection.set_visibility(bool(targets))
            button.set_visibility(bool(targets))
            kept = next((i for i, item in targets.items() if prior and all(item[k] == prior[k]
                for k in ("date", "post", "seatIndex", "personId"))), None)
            selection.set_options({i: duty_label(item)
                for i, item in targets.items()}, value=kept)
            stale = False
            mutation.controls((button, consent), submit=(button, consent))
            if not targets:
                button.disable()
                mutation.note(L("已填寫的原因會保留。", "Your reason is kept.") if reason.value else "")
                return
            mutation.note(L("安排已重新核對；原因保留，請重新核對提案並同意。", "Assignments refreshed; reason retained. Review the proposal and consent again."))

        from nicegui_app.ui.member_live import MemberLive
        live = MemberLive(portal, revision, home=False, on_change=changed, on_stale=mark_stale, on_denied=lost_access)


async def request_list(*, head=False, phase="", group=""):
    title = L("Head 調更審核", "Head exchange review") if head else t("member_exchange_requests_and_replies")
    with surface(title) as protected:
        (head_exchange_chrome if head else exchange_chrome)(protected, title,
            [(L("補當值紀錄", "Return-cover obligations"), "/members/head/reciprocal"),
             (L("審核說明", "Review guide"), "/members/help#head")] if head else
            [(L("調更說明", "Exchange guide"), "/members/help#exchange"), (L("我的當值", "My duties"), "/members")])
        if not head:
            render_task_navigation((
                ('requests', title, '/members/exchanges'),
                ('reciprocal', t("member_return_duty_progress"), '/members/reciprocal'),
            ), current='requests', label=L('調更與補當值', 'Duty changes and return duties'),
                test_id='member-collaboration-tasks')
        else:
            render_task_navigation((
                ("pending", L("待審批", "Awaiting review"), head_exchange_destination("review", group)),
                ("apply", L("待發布或套用", "Awaiting publication or application"), head_exchange_destination("apply", group)),
                ("all", L("全部申請", "All requests"), head_exchange_destination("", group)),
            ), current="pending" if phase == "review" else phase or "all", label=L("隊伍調更", "Team exchanges"),
                test_id="head-exchange-views")
            from nicegui_app.ui.trial_navigation import navigate_with_page_guard
            choices = {"": L("所有類型", "All types"), **review_groups()}
            ui.select(choices, value=group, label=L("申請類型", "Request type"), on_change=lambda event:
                navigate_with_page_guard(head_exchange_destination(phase, event.value))).classes("w-56 max-w-full").props(
                "outlined data-testid=head-exchange-group")
        feedback = ui.label().props("role=status aria-live=polite data-testid=exchange-list-status")
        body = ui.column().classes("w-full gap-3")
        disposed, denied, sequence = False, False, 0
        def dispose():
            nonlocal disposed, sequence
            disposed = True
            sequence += 1
        ui.context.client.on_delete(dispose)
        def alive():
            return not disposed and not denied and not protected.is_deleted and not body.is_deleted
        def deny():
            nonlocal denied, sequence
            if not alive():
                return
            denied = True
            sequence += 1
            try:
                ui.run_javascript("window.SingYinInterfaceSound?.accountExit?.()")
            except Exception:
                pass
            protected.clear()
            with protected:
                ui.label(L("登入或權限已失效；受保護內容已移除。", "Access is no longer valid; protected content removed.")).props("role=alert data-testid=member-denied")
                ui.link(L("重新登入", "Sign in again"), "/auth/member")
        async def load(page=1):
            nonlocal sequence
            if not alive():
                return
            sequence += 1
            current = sequence
            try:
                portal = get_member_portal()
                data = await run.io_bound(lambda: portal.exchange_requests(page=page, head=head, phase=phase, group=group))
            except PermissionError:
                deny()
                return
            except Exception:
                if alive() and current == sequence:
                    feedback.set_text(L("申請未能更新；上次列表可能已過時。請重新核對。", "Requests could not refresh; the previous list may be stale. Review again."))
                return
            if not alive() or current != sequence:
                return
            feedback.set_text("")
            body.clear()
            with body:
                for request in data["items"]:
                    with ui.column().classes("w-full gap-1 border-b py-3").props("data-testid=exchange-request"):
                        actions = request_actions(request, head=head)
                        ui.label(request_state_label(request, actions)).classes("font-semibold")
                        if request["proposal"].get("kind") == "RECIPROCAL_WAIVER":
                            ui.label(L("豁免補當值，已發布的當值維持不變。", "Waiver of a return obligation. Published duties stay the same."))
                        elif request["proposal"].get("kind") == "RECIPROCAL_RECONFIRM":
                            ui.label(L("重新確認補當值安排，更表維持不變。", "Reconfirmation of the existing return duty. The roster stays the same."))
                            for item in request["proposal"]["before"]:
                                ui.label(duty_label(item)).style("overflow-wrap:anywhere")
                        else:
                            arrangement_view(request["proposal"], applied=request["status"] == "APPLIED")
                        next_actor = next_actor_text(request, actions)
                        if next_actor:
                            ui.label(next_actor).props("data-testid=exchange-list-next-actor")
                        deadline_key = {"WAITING_RECIPIENT": "reply", "WAITING_HEAD": "final", "AWAITING_PUBLICATION": "final"}.get(request["status"])
                        if deadline_key:
                            render_request_deadline(request, deadline_key, test_id="exchange-list-deadline")
                        link_label = L("查看並回覆", "View and reply") if "accept" in actions else (
                            L("查看並審核", "View and review") if "approve" in actions else L("查看申請", "View request"))
                        destination = head_exchange_destination(phase, group, request_id=request["id"]) if head else (
                            "/members/exchanges/" + request["id"])
                        guarded_navigation_link(ui.link(link_label, destination).classes("min-h-11"))
                if not data["items"]:
                    ui.label((L('目前沒有符合所選條件的調更申請。', 'No duty change requests match these filters.') if head else
                        L("暫時沒有調更申請。如需調更，請到「我的當值」選擇當值。", "No requests yet. To request a change, choose a duty in My duties.")) if data["total"] == 0 else
                        L("此頁沒有申請。請使用分頁或重新核對列表。", "No requests on this page. Use the pager or refresh the list.")).props("role=status tabindex=-1 data-testid=exchange-list-empty")
                from nicegui_app.ui.page_routes.member_availability import _pager
                _pager(data, load, prefix="exchange-list", alive=alive)
        ui.button(L("重新核對申請", "Refresh requests"), on_click=lambda: load()).props("outline data-testid=exchange-list-refresh")
        await load()


@ui.page("/members/exchanges")
async def own_requests():
    from nicegui_app.ui.trial_navigation import register_page_leave_guard
    # List navigation has no business editor; embedded renderers keep their guard.
    register_page_leave_guard(lambda: True)
    await request_list()


@ui.page("/members/head/exchanges")
async def head_requests(view: str = "", filter: str = ""):
    from nicegui_app.ui.trial_navigation import register_page_leave_guard
    register_page_leave_guard(lambda: True)
    await request_list(head=True, phase=view if view in {"review", "apply"} else "",
        group=filter if filter in review_groups() else "")


def render_request_deadline(request, key, *, test_id, historical=False):
    field, zh, en = {
        "reply": ("replyDeadline", "回覆期限", "Reply deadline"),
        "final": ("effectiveFinalDeadline", "最後套用期限", "Final application cutoff"),
    }[key]
    clock = request.get("displayTime", {})
    original = clock.get("replyCutoffUtc", request[field]) if key == "reply" and not historical else request[field]
    if not original:
        return
    local = clock.get(key)
    readable = readable_deadline(local or original, english=L(False, True), zone=clock.get("timezone") if local else "UTC")
    caption = L(zh, en)
    if key == "final" and request["status"] == "WAITING_RECIPIENT" and clock.get("replyCutoffUtc", request["replyDeadline"]) == original:
        caption = L("回覆及套用期限", "Reply and application deadline")
    if historical:
        caption = L("原回覆期限", "Original reply deadline") if key == "reply" else L("原套用期限", "Original application cutoff")
    _deadline_line(caption, readable).props(f"data-testid={test_id}")


def render_request_deadlines(request, *, historical=False):
    reply = request.get("displayTime", {}).get("replyCutoffUtc", request["replyDeadline"])
    shared = not historical and request["status"] == "WAITING_RECIPIENT" and reply == request["effectiveFinalDeadline"]
    if not shared and request["status"] not in {"WAITING_HEAD", "AWAITING_PUBLICATION"}:
        render_request_deadline(request, "reply", test_id="exchange-reply-deadline", historical=historical)
    original = request["proposal"].get("finalCutoff")
    if original and original != request["effectiveFinalDeadline"]:
        from nicegui_app.services.member_display_time import school_deadlines
        zone = request.get("displayTime", {}).get("timezone")
        local = school_deadlines(zone, reply=None, final=original)["final"]
        previous = readable_deadline(local or original, english=L(False, True), zone=zone or "UTC")
        _deadline_line(L("延長前", "Previous cutoff"), previous).props("data-testid=exchange-original-cutoff")
        render_request_deadline(request, "final", test_id="exchange-final-deadline")
        ui.label(L("期限已延長，雙方的同意及審批要求維持不變。",
            "The deadline was extended. Existing consent and review requirements are unchanged.")).props(
            "role=status data-testid=exchange-deadline-exception")
    else:
        render_request_deadline(request, "final", test_id="exchange-final-deadline", historical=historical)
    if not request.get("displayTime", {}).get("timezone"):
        ui.label(L("學校時區未設定；期限以 UTC 顯示，沒有推算本地時間。", "School timezone is unconfigured; deadlines are shown in UTC, not guessed local time.")).classes("text-sm")
    if request["status"] == "WAITING_HEAD" and any(e["action"] == "ROUTED_TO_HEAD" and e["basis"] == "policy_boundary" for e in request["events"]):
        ui.label(L("已跨一般截止時間，等待 Head 緊急處理；原雙方同意保留。", "The ordinary cutoff was crossed. Head emergency action is needed; original bilateral consent remains valid.")).props("role=status data-testid=exchange-emergency-route")


def render_request_history(request, *, active):
    from nicegui_app.ui.exchange_timeline import event_summary
    from nicegui_app.services.member_display_time import school_deadlines

    zone = request.get("displayTime", {}).get("timezone")
    with ui.expansion(L("申請處理記錄", "Request history")).classes("w-full"):
        with ui.element("ol").classes("w-full pl-5").props("data-testid=exchange-timeline"):
            for item in request["events"]:
                row = event_summary(item, kind=request["proposal"].get("kind"))
                local = school_deadlines(zone, reply=None, final=row["time"])["final"]
                with ui.element("li").classes("py-2").props("data-testid=exchange-timeline-event"):
                    ui.label(row["label"]).classes("font-semibold")
                    ui.label(readable_deadline(local or row["time"], english=L(False, True), zone=zone or "UTC")).classes("text-sm")
                    if row["result"]:
                        ui.label(row["result"])
                    if row["reason"]:
                        ui.label(L("已記錄原因：", "Recorded reason: ") + row["reason"]).style("overflow-wrap:anywhere")
        with ui.element("details").classes("duty-change-details").props("data-testid=exchange-references"):
            with ui.element("summary"):
                ui.label(L("追溯資料", "Reference details"))
            ui.label(L("申請參考編號：", "Request reference: ") + request["id"]).style("overflow-wrap:anywhere")
            proposal = request["proposal"]
            if "publicationVersion" in proposal:
                ui.label(L("提出申請時的更表", "Roster at submission") + f" · v{proposal['publicationVersion']}")
            ui.label(L("調更規則", "Duty change rules") + f" · v{proposal['policyRevision']}")
            if not active:
                render_request_deadlines(request, historical=True)
            elif request["status"] in {"WAITING_HEAD", "AWAITING_PUBLICATION"}:
                render_request_deadline(request, "reply", test_id="exchange-original-reply-deadline", historical=True)
            for item in request["events"]:
                with ui.element("div").classes("py-2 text-sm").props("data-testid=exchange-event-source"):
                    ui.label(f"{item['createdAt']} · UTC · v{item['version']}").style("overflow-wrap:anywhere")
                    ui.label(L("處理來源：", "Decision basis: ") + item["basis"]).style("overflow-wrap:anywhere")


def render_request_actions(portal, request, actions, action_slot, mutation, receipt, *, head, after,
                           result_path, draft_review=None, can_submit=lambda: True,
                           activity_changed=lambda _active: None, on_idle=None):
    """Use the same explicit decision controls and captured command in either workspace."""
    identity = request["id"]
    if not actions:
        return
    with action_slot:
        if head:
            action_slot.classes('head-review-actions')
            review_heading(L('Head 決定', 'Head decision'))
        note = ui.textarea(L("決定原因（選填）", "Decision reason (optional)")).props("autogrow maxlength=1000").classes("w-full") if head else None
        confirm = ui.checkbox(L("我已核對這份申請，確認以下決定", "I have checked this request and confirm my choice below"), value=False).classes("min-h-11").props("data-testid=exchange-confirm-action")
        one_off = weekday_checkbox(request["proposal"], "recipient") if "accept" in actions else None
    buttons = []
    busy = False
    async def act(action):
        nonlocal busy
        if busy or mutation.blocked() or action_slot.is_deleted or not can_submit():
            return
        if not confirm.value:
            receipt.set_text(L("請先明確勾選確認。", "Explicit confirmation is required."))
            return
        if action == "accept" and one_off is not None and not one_off.value:
            receipt.set_text(L("接受前請先勾選同意這項單次例外。你亦可拒絕調更。", "Confirm the one-off exception before accepting. You can also decline the request."))
            return
        busy = True
        for button in buttons:
            button.disable()
        confirm.disable()
        if one_off is not None:
            one_off.disable()
        if note:
            note.disable()
        try:
            activity_changed(True)
            await mutation.submit(portal.act_on_exchange, (identity,), dict(
                expected_version=request["version"], action=action, proposal_digest=request["proposalDigest"],
                confirmed=True, decision_reason=(note.value or "").strip() if note is not None else "", command_id="exchange-action:" + uuid4().hex,
                one_off_confirmed=one_off.value if action == "accept" and one_off is not None else False,
                **({"draft_review": draft_review} if draft_review else {})),
                expected={"kind": "action", "proposal": request["proposal"]}, after=after,
                result_path=result_path)
        finally:
            busy = False
            mutation.controls((*buttons, confirm, note, one_off), submit=(*buttons, confirm, one_off))
            activity_changed(False)
        if on_idle is not None:
            await on_idle()
    cover = request["proposal"].get("kind") == "RECIPROCAL_COVER"
    labels = {"accept": L("同意豁免這次補當值", "Consent to waive this obligation") if request["proposal"].get("kind") == "RECIPROCAL_WAIVER" else
        L("同意以這一更補當值", "Confirm this existing duty as return cover") if request["proposal"].get("kind") == "RECIPROCAL_RECONFIRM" else
        L("同意上述恢復原安排", "Consent to restore these assignments") if request["proposal"].get("kind") == "REVERSAL" else
        L("同意這次補當值安排", "Accept this exact return duty") if request["proposal"].get("kind") in {"RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN"} else
        L("同意代崗與補當值條件", "Accept cover and return terms") if cover else
        L("同意代崗（毋須補當值）", "Accept one-way cover (no return duty)") if request["proposal"].get("kind") == "ONE_WAY_COVER" else L("同意互調", "Accept exchange"), "decline": L("不同意", "Decline"),
        "withdraw": L("撤回邀請", "Withdraw invitation"), "approve": L("Head 直接處理", "Apply Head authority") if request["role"] in {"applicant", "recipient"} else L("Head 批准", "Head approve"),
        "reject": L("Head 拒絕", "Head reject"), "apply": L("確認以這一更補當值", "Confirm this duty as the return") if request["proposal"].get("kind") == "RECIPROCAL_RECONFIRM" else L("確認更新更表", "Apply to current roster")}
    for action in actions:
        button = ui.button(labels[action], on_click=lambda _, action=action: act(action)).props(f"data-testid=exchange-action-{action}").classes("min-h-11")
        if action in {"withdraw", "decline", "reject"}:
            button.props("outline")
        button.move(action_slot)
        buttons.append(button)


async def request_detail(identity, *, head=False, phase="", group=""):
    with surface(L("核對調更", "Review exchange")) as protected:
        client = ui.context.client
        inbox = InboxOrigin.from_task()
        result_base = "/members/head/exchanges/" if head else "/members/exchanges/"
        return_to_list = head_exchange_destination(phase, group) if head else result_base.rstrip("/")
        filtered_queue = head and bool(phase or group)
        links = [] if filtered_queue else [(L("返回申請列表", "Back to requests"), return_to_list)]
        links.append((L("調更操作說明", "Exchange help"), "/members/help#respond"))
        (head_exchange_chrome if head else exchange_chrome)(protected, L("核對調更", "Review exchange"), links)
        if filtered_queue:
            render_back_action(L("返回原列表", "Back to the filtered list"), return_to_list, test_id="head-review-return")
        receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=exchange-action-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value["proposal"].get("kind")), test_id="exchange-action", concise=True, retry_backup=True, receipt_feedback=True)
        inbox_receipt = ui.row().classes("exchange-inbox-return")
        result_path = result_base
        if inbox:
            guarded_navigation_link(mutation.result_link)
            result_path = lambda request_id: inbox.task(result_base + request_id)
        elif filtered_queue:
            result_path = lambda request_id: head_exchange_destination(phase, group, request_id=request_id)
        body = ui.column().classes("w-full gap-3")
        async def load():
            if not mutation.alive() or mutation.unresolved():
                return
            try:
                portal = get_member_portal()
                request = await run.io_bound(lambda: portal.exchange_request(identity, head=head))
            except PermissionError:
                mutation.deny()
                return
            except Exception:
                mutation.note(L("未能重新讀取申請；先前畫面可能已過時。", "The request could not refresh; the previous view may be stale."))
                return
            if not mutation.projection_ready(request):
                return
            mutation.projection_loaded()
            body.clear()
            destination = None
            with body:
                unavailable = bool(request.get("recheck") or request["displayTime"].get("replyClosed"))
                with ui.column().classes("exchange-state-block"):
                    actions = request_actions(request, head=head)
                    state = ui.label(request_state_label(request, actions)).classes(
                        "text-xl font-semibold").props("data-testid=exchange-state")
                    # The live receipt already names the state. Bring the heading back
                    # on a new decision, a warning, or a later change by either party.
                    settled = mutation.settled_receipt
                    if settled and (settled["id"], settled["version"], settled["status"]) == (
                            request["id"], request["version"], request["status"]):
                        committed = mutation.committed_text()
                        state.bind_visibility_from(receipt, "text", backward=lambda text: text != committed)
                    next_actor = next_actor_text(request, actions)
                    if next_actor:
                        ui.label(next_actor).props("data-testid=exchange-next-actor")
                    if request["status"] == "APPLIED" or request.get("recheck") == "changed":
                        label, destination = current_duty_link(request["proposal"], head=head)
                        with ui.element("div").classes("sy-page-shortcuts"):
                            guarded_navigation_link(ui.link(label, destination).props("data-testid=exchange-current-duties"))
                    if not head and request["role"] == "applicant" and not unavailable:
                        from nicegui_app.ui.member_message import show_request_reminder
                        show_request_reminder(portal, request, mutation)
                consented_scopes = tuple(scope for item in request["events"] if item["action"] in {"SUBMITTED", "ACCEPTED"}
                    for scope in item["evidence"].get("oneOffConsent", ()))
                effective_at = None
                if request["status"] == "APPLIED":
                    instant = next((item["createdAt"] for item in request["events"]
                                    if item["evidence"].get("application") == "APPLIED"), None)
                    if instant:
                        from nicegui_app.services.member_display_time import school_deadlines
                        zone = request.get("displayTime", {}).get("timezone")
                        local = school_deadlines(zone, reply=None, final=instant)["final"]
                        effective_at = readable_deadline(local or instant, english=L(False, True), zone=zone or "UTC")
                proposal_view(request["proposal"], consented_scopes=consented_scopes, status=request["status"],
                              effective_at=effective_at, compact=True, reply_closed=unavailable)
                active = not request.get("recheck") and request["status"] in {"WAITING_RECIPIENT", "WAITING_HEAD", "AWAITING_PUBLICATION"}
                if active:
                    render_request_deadlines(request)
                if head and active and not request["displayTime"].get("replyClosed") and request["role"] in {"applicant", "recipient"}:
                    ui.label(L("你可使用本隊 Head 權限直接處理；對方仍須親自同意。", "You may act directly as this team's Head; counterpart consent is still required.")).props("role=status")
                if request["administrativeExceptionAvailable"]:
                    ui.link(L("核對管理員例外安排", "Review an administrative arrangement"),
                            f"/members/security/occupancy?request_id={request['id']}&version={request['version']}").classes("min-h-11")
                if request.get("administrativeRetirementAvailable"):
                    ui.link(L("核對結束待處理申請", "Review closure of the pending request"),
                            f"/members/security/occupancy?request_id={request['id']}&version={request['version']}&disposition=retire").classes("min-h-11")
                target = request.get("administrativeFreshTarget")
                if target:
                    if target["draftId"]:
                        ui.link(L("前往目前草稿", "Open the current draft"),
                                f"/members/head/rosters/{target['draftId']}").classes("min-h-11")
                    else:
                        ui.link(L("從目前正式安排開啟新處置", "Start a new decision from the current roster"),
                                f"/members/security/occupancy?publication={target['scheduleId']}").classes("min-h-11")
                if request["policyRevision"] != request["proposal"]["policyRevision"]:
                    ui.label(L("審核政策已明確遷移至", "Review policy explicitly migrated to")+f' v{request["policyRevision"]} · '+
                        L("政策遷移本身不是 Head 批准；下方保留原始同意內容。", "Migration itself is not Head approval; original consent terms are retained below.")).props("data-testid=exchange-policy-migration")
                workload = request["proposal"].get("workload")
                applied = request["status"] == "APPLIED"
                if active or applied:
                    render_workload_summary(workload, history=applied)
                if request["proposal"]["reason"]:
                    with ui.element("details").classes("duty-change-details"):
                        with ui.element("summary"):
                            ui.label(L("查看申請原因", "View request reason"))
                        ui.label(request["proposal"]["reason"])
                if request["status"] == "APPLIED" and request["proposal"].get("kind") not in {"RECIPROCAL_WAIVER", "RECIPROCAL_RECONFIRM"}:
                    ui.label(L("下載的圖片及 PDF 是當時版本的快照。請查看網站上的最新正式安排。",
                        "Downloaded images and PDFs are snapshots. Check the website for the latest official arrangement."))
                action_slot = ui.column().classes("w-full gap-3").props("data-testid=exchange-next-action")
                if not head and destination != "/members":
                    all_duties = L("查看全部當值", "View all my duties") if request["status"] == "APPLIED" else L("我的當值", "My duties")
                    guarded_navigation_link(ui.link(all_duties, "/members").classes("min-h-11"))
                if workload is not None:
                    from nicegui_app.ui.lazy_sections import lazy_expansion
                    detail_label = (L("次數、分鐘與公平權重詳情", "Duty counts, minutes and fairness details") if active or applied
                                    else L("查看原提案試算（未生效）", "View original estimate (not applied)"))
                    lazy_expansion(detail_label, icon="info", test_id="exchange-workload-details",
                                   render=lambda: render_workload(workload, history=not active))
                if request.get("restoration"):
                    restored = request["restoration"]
                    inbox_task_link(inbox, L("後續恢復申請：", "Subsequent restoration: ")+status_label(restored["status"], "REVERSAL"),
                        ("/members/head/exchanges/" if head else "/members/exchanges/")+restored["id"]).classes("min-h-11").props("data-testid=exchange-restoration")
                if (not head and request["status"] == "APPLIED" and request["proposal"].get("kind") in {None, "DIRECT", "ONE_WAY_COVER", "RECIPROCAL_COVER"}
                        and (not request.get("restoration") or request["restoration"]["status"] not in {"WAITING_RECIPIENT", "WAITING_HEAD", "AWAITING_PUBLICATION", "APPLIED"})):
                    inbox_task_link(inbox, L("核對開始前恢復原安排", "Review pre-start restoration"), "/members/exchanges/"+identity+"/reversal").classes("min-h-11").props("data-testid=exchange-propose-reversal")
                if request["proposal"].get("kind") == "REVERSAL":
                    current_owners = bool(request["proposal"].get("ownershipVersion")) and not head
                    inbox_task_link(inbox, L("補當值進度及恢復結果", "Current obligation and restoration result") if current_owners else L("原調更與歷史", "Original exchange and history"),
                        ("/members/reciprocal/" if current_owners else "/members/head/exchanges/" if head else "/members/exchanges/")+
                        request["proposal"]["originalRequestId"]).classes("min-h-11").props("data-testid=reversal-original")
                if request["proposal"].get("kind") in {"RECIPROCAL_COVER", "RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN", "RECIPROCAL_WAIVER", "RECIPROCAL_RECONFIRM"} and request["status"] == "APPLIED":
                    inbox_task_link(inbox, L("查看待處理的補當值", "View return-cover obligation"),
                        ("/members/head/reciprocal/" if head else "/members/reciprocal/") + request["proposal"].get("obligationId", identity)).classes("min-h-11").props("data-testid=exchange-obligation")
                render_request_history(request, active=active)
                async def presented(result):
                    if result["backupStatus"] != "pending":
                        # The sole action form on this detail page has settled, regardless of entry route.
                        client.run_javascript("document.body.dataset.syFormDirty = 'false'")
                        inbox_receipt.clear()
                        with inbox_receipt:
                            render_inbox_receipt_return(inbox, result, picture_guide=not head)
                    await client.run_javascript("document.querySelector('[data-testid=exchange-action-receipt]')?.focus({preventScroll:true})")
                    if mutation.alive() and result["backupStatus"] != "pending":
                        await load()

                render_request_actions(portal, request, actions, action_slot, mutation, receipt, head=head,
                    after=presented, result_path=result_path)
            # Only replace the recovery link when the committed detail rendered here.
            if mutation.settled_receipt and request["id"] == mutation.settled_receipt["id"]:
                mutation.result_link.set_visibility(False)
        await load()


@ui.page("/members/exchanges/{request_id}")
async def own_request(request_id: str):
    await request_detail(request_id)


@ui.page("/members/head/exchanges/{request_id}")
async def head_request(request_id: str, view: str = "", filter: str = ""):
    await request_detail(request_id, head=True, phase=view if view in {"review", "apply"} else "",
        group=filter if filter in review_groups() else "")
