"""One deadline-routing decision, separate from consent and publication."""
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import aliased
from nicegui_app.persistence.models import CollaborationPolicyRecord, ExchangeEventRecord, MemberExchangeRecord


def emergency_reviewed(session, request):
    return session.scalar(select(ExchangeEventRecord.version).where(
        ExchangeEventRecord.request_id == request.id,
        ExchangeEventRecord.action == "APPROVED_EMERGENCY")) is not None


def pending_transition(session, request, document, policy, timing):
    if timing["closed"] or not timing["emergency"] or document.get("initialEmergency", True):
        return None
    if policy.pending_boundary == "STOP_FOR_RECONFIRMATION":
        return "NEEDS_RECONFIRMATION"
    if (request.status == "AWAITING_PUBLICATION" and policy.near_start == "EMERGENCY_HEAD_REVIEW"
            and timing["review"] == "HEAD_REQUIRED"
            and not emergency_reviewed(session, request)):
        return "WAITING_HEAD"
    return None


def boundary_due(now):
    """Narrow SQL candidates; authoritative policy/source checks still run before writes."""
    policy = aliased(CollaborationPolicyRecord)
    original_policy = aliased(CollaborationPolicyRecord)
    reviewed = select(ExchangeEventRecord.version).where(
        ExchangeEventRecord.request_id == MemberExchangeRecord.id,
        ExchangeEventRecord.action == "APPROVED_EMERGENCY").correlate(MemberExchangeRecord).exists()
    requires_head = select(policy.revision).where(policy.revision == MemberExchangeRecord.policy_revision,
        func.json_extract(policy.document, "$.near_start") == "EMERGENCY_HEAD_REVIEW").correlate(MemberExchangeRecord).exists()
    needs_route = and_(MemberExchangeRecord.status == "AWAITING_PUBLICATION", ~reviewed, requires_head)
    applicable = select(original_policy.revision).where(
        original_policy.revision == func.json_extract(MemberExchangeRecord.document, "$.policyRevision"),
        or_(func.json_extract(original_policy.document, "$.pending_boundary") == "STOP_FOR_RECONFIRMATION",
            and_(func.json_extract(original_policy.document, "$.pending_boundary") == "RECHECK_AND_ROUTE", needs_route))).exists()
    return and_(MemberExchangeRecord.status.in_(("WAITING_RECIPIENT", "WAITING_HEAD", "AWAITING_PUBLICATION")),
        func.json_extract(MemberExchangeRecord.document, "$.initialEmergency") == 0,
        func.datetime(func.json_extract(MemberExchangeRecord.document, "$.ordinaryCutoff")) <= func.datetime(now),
        applicable)
