"""Private person notices link to current authorized views, never raw evidence."""
from nicegui_app.ui.member_surface import L

ADMINISTRATOR_NOTICE_LABELS = {
    "confirm_head": ("Head 身份已核實，任內可管理更表及帳戶", "Head identity verified for roster and account management during your term"),
    "administrator_initial": ("你已獲委任為首位系統管理員", "You were appointed as the first system administrator"),
    "administrator_handover": ("你已接任系統管理員", "You took over system administration"),
    "administrator_recovery": ("你已獲授權接管系統管理", "You received administrator access through recovery"),
    "administrator_revoked": ("你的系統管理權已撤銷", "Your administrator access was revoked"),
}

ROSTER_NOTICE_LABELS = {
    'roster_published': ('更表已發布', 'Roster published'),
    'roster_revised': ('更表已修訂', 'Published roster revised'),
    'roster_withdrawn': ('更表已撤回', 'Roster withdrawn'),
    'roster_republished': ('更表已重新發布', 'Roster republished'),
}


def presentation(kind):
    if kind in ADMINISTRATOR_NOTICE_LABELS:
        return L(*ADMINISTRATOR_NOTICE_LABELS[kind]), "/members/security"
    if kind in ROSTER_NOTICE_LABELS:
        return L(*ROSTER_NOTICE_LABELS[kind]), '/members'
    if kind == "availability_review_required":
        return L("可當值日變更申請待 Head 審核", "Availability change needs Head review"), "/members/head/availability"
    if kind == "team_availability_changed":
        return L("隊員可當值日或申請狀態已更新", "Team availability or request status updated"), "/members/head/availability"
    if kind in {"availability_changed", "dated_availability_changed"}:
        return L("可當值日已更新，請另行核對已發布當值", "Your availability has changed. Check published duties separately."), "/members/availability"
    if kind == "availability_reduction_pending":
        return L("已申請減少可當值日，等待 Head 審核", "Request to remove available days submitted. Awaiting Head review."), "/members/availability"
    if kind.startswith("availability_reduction_"):
        labels = {"approved":L("減少可當值日的申請已獲批准", "Request to remove available days approved"),
            "rejected":L("減少可當值日的申請未獲批准", "Request to remove available days declined"),
            "withdrawn":L("已撤回減少可當值日的申請", "Request to remove available days withdrawn")}
        return labels.get(kind.removeprefix("availability_reduction_"), L("可當值日申請已有結果", "Availability request decision recorded")), "/members/availability"
    if kind in {"exchange_review_required", "exchange_publication_pending", "team_arrangement_changed", "exchange_deadline_extended"}:
        labels = {"exchange_review_required":L("調更申請待 Head 審核", "Exchange request needs Head review"),
            "exchange_deadline_extended":L("調更期限例外已記錄；審核及發布仍須分開處理", "Exchange deadline exception recorded; review and publication remain separate"),
            "exchange_publication_pending":L("調更已同意，等待發布處理", "Exchange agreed; publication action pending"),
            "team_arrangement_changed":L("已提交調更或補當值決定，請核對", "Exchange or obligation decision committed; review required")}
        return labels[kind], "/members/head/exchanges"
    if kind == "membership_enrolled":
        return L("新學年隊籍已保存", "School-year membership saved"), "/members"
    if kind == "team_membership_changed":
        return L("隊籍設定已更新", "Team membership updated"), "/members/head/memberships"
    if kind.startswith("departure_") or kind.startswith("membership_ended"):
        return L("離隊／後續安排已更新", "Departure or remaining arrangements updated"), "/members"
    if kind == "system_obligation_waived":
        return L("行政豁免已記錄；並非已完成服務", "Administrative waiver recorded; not service fulfilment"), "/members/reciprocal"
    if kind == "obligation_ownership_corrected":
        return L("已更正補當值雙方的身分，請核對", "Return obligation ownership corrected; review required"), "/members/reciprocal"
    if kind == "phase_b_synthetic_received":
        return L("跨隊伍安排已更新，請核對當值", "Cross-team arrangements updated; review your duties"), "/members"
    if kind == "cross_team_overlap_exception":
        return L("涉及本隊、曾有行政例外的跨隊當值已更新，請核對現行安排",
                 "A cross-team duty with an administrative exception has changed. Review the current arrangements."), "/members"
    if kind == "system_occupancy_exception":
        return L("當值行政例外已記錄，請核對安排", "Administrative duty exception recorded; review your duties"), "/members"
    return L("身份／帳戶變更已記錄，請核對", "Identity or account change recorded; review required"), "/members/security"
