"""Readable projections of recorded request events; no inferred application."""
from nicegui_app.ui.roster_ui_common import L


def event_summary(event, *, kind=None):
    action = event["action"]
    evidence = event.get("evidence") or {}
    label = {
        "SUBMITTED": L("申請人提出邀請", "Applicant submitted the invitation"),
        "ACCEPTED": L("對方同意提案", "Counterpart accepted the proposal"),
        "ACCEPTED_BY_BOUNDS": L("按雙方原有同意核對", "Reviewed against prior bilateral consent"),
        "ROUTED_TO_HEAD": L("交由 Head 核對", "Referred to Head for review"),
        "APPROVED": L("Head 批准提案", "Head approved the proposal"),
        "APPROVED_EMERGENCY": L("Head 記錄緊急批准", "Head recorded emergency approval"),
        "DECLINED": L("提案未獲同意／批准", "Proposal declined"),
        "CANCELLED": L("申請人撤回邀請", "Applicant withdrew the invitation"),
        "EXPIRED": L("回覆／處理期限已過", "Reply or processing deadline passed"),
        "INVALIDATED": L("安排或資格已變，提案失效", "Arrangement or eligibility changed; proposal invalidated"),
        "APPLIED": L("套用處理結果", "Applied the decision"),
        "POLICY_MIGRATED": L("按目前政策重新核對", "Rechecked against the current policy"),
    }.get(action, action)
    if action == "INVALIDATED" and evidence.get("cause") == "system_request_retired":
        return {"label": L("管理員結束待處理申請", "Administrator closed the pending request"),
                "result": L("已解除本申請的預留，原正式更表維持原狀。", "This request's reservations were released. Published duties are unchanged."),
                "time": event["createdAt"], "reason": "", "version": event["version"]}
    applied = evidence.get("application") == "APPLIED"
    if applied:
        result = (L("已更新補當值紀錄，已發布的當值不變。", "Obligation updated; published duties unchanged.")
                  if kind in {"RECIPROCAL_WAIVER", "RECIPROCAL_RECONFIRM"} else
                  L("更表已更新，調更已生效。", "The roster was updated and the change took effect."))
    elif evidence.get("application") == "AWAITING_PUBLICATION":
        result = L("當時尚待套用，更表未改變。", "Duties were unchanged pending application or publication.")
    else:
        result = ""
    return {"label": label, "result": result, "time": event["createdAt"],
            "reason": evidence.get("reason") or "", "version": event["version"]}


def return_event_label(event):
    """Use the recorded reason for the decision, including who granted a waiver."""
    action, basis = event["action"], event["basis"]
    if action == "DEPARTURE_OBLIGATION_WAIVED":
        return (L("管理員在離隊時豁免補當值", "Administrator waived return duty on departure")
                if basis == "system_administrator_override" else
                L("Head 在離隊時豁免補當值", "Head waived return duty on departure"))
    if action == "OBLIGATION_WAIVED":
        return (L("按規則豁免補當值", "Return duty waived under the policy")
                if basis == "policy_no_manual_review" else L("Head 批准豁免補當值", "Head approved the waiver"))
    labels = {
        "FIRST_COVER_APPLIED": ("代崗已生效", "Cover took effect"),
        "RETURN_PROPOSED": ("已提出補當值安排", "Return duty proposed"),
        "RETURN_APPLIED": ("補當值安排已生效", "Return duty took effect"),
        "RETURN_REQUEST_ENDED": ("補當值申請已結束", "Return request closed"),
        "RETURN_CONFIRMATION_PROPOSED": ("已提議用原有當值補回", "Existing duty proposed as the return"),
        "RETURN_RECONFIRMED": ("雙方已確認以原有當值補回", "Both parties confirmed the existing duty as the return"),
        "LINKED_PUBLICATION_CHANGED": ("相關更表已更新", "Related roster updated"),
        "BILATERAL_RESTORATION_APPLIED": ("已恢復雙方原有當值", "Original duties restored for both parties"),
        "AUTOMATIC_FULFILMENT": ("系統已按更表記錄完成補當值", "Completion recorded from the published roster"),
        "SETTLEMENT_RECHECK_FAILED": ("未能核對補當值安排", "Return duty could not be verified"),
        "HEAD_NON_FULFILMENT": ("Head 已記錄未完成補當值", "Head recorded a missed return duty"),
        "HEAD_EXCEPTION_CORRECTED": ("Head 已更正未完成紀錄", "Head corrected the missed duty record"),
        "SYSTEM_OBLIGATION_WAIVED": ("管理員已豁免補當值", "Administrator waived return duty"),
        "IDENTITY_OWNERSHIP_CORRECTED": ("已更正當事人身分", "Party identity corrected"),
    }
    return L(*labels.get(action, ("補當值紀錄已更新", "Return duty record updated")))
