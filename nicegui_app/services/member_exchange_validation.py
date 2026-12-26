"""Shared live exchange checks for member commands and read-only reconciliation.

A validated proposal is never consent, Head approval or publication authority.
"""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from roster_policy.configurable import parse_business_id
import hashlib
import json
from datetime import date

from sqlalchemy import select
from roster_core.dated_draft import WeeklyDraft
from roster_core.effective_availability import available_for_duty, matching_restrictions
from roster_core.exchange_time import window
from roster_core.publication import PublicationId, correct_publication
from roster_core.weekday_consent import from_scopes
from roster_policy import SchoolDay
from roster_policy.configurable import BusinessId, SeatKey
from nicegui_app.persistence.member_exchanges import assignment, encoded, same_assignment, receiving_scopes
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.models import MemberAccountRecord, MemberEmailRecord, PrefectRecord
from nicegui_app.services.workflow_types import WorkflowConflictError


def seat(value):
    if type(value) is not dict or set(value) != {"date", "post", "seatIndex"}:
        raise ValueError("Select an exact date, post and seat index.")
    return SeatKey(date.fromisoformat(value["date"]), parse_business_id(value["post"]), value["seatIndex"])


def seat_value(value):
    return {key: value[key] for key in ("date", "post", "seatIndex")}


def available_for_transfer(person, duty):
    return available_for_duty(person, date.fromisoformat(duty["date"]), duty["post"],
                              duty["serviceStart"], duty["serviceEnd"])


def _matching_limits(scopes, people):
    """Bind only overlapping restrictions, without sharing their identifiers or reasons."""
    if not scopes:
        return {}
    members = {person.id: person for person in people}
    evidence = {}
    for scope in scopes:
        person = members.get(scope["personId"])
        if person is None:
            continue
        day = date.fromisoformat(scope["date"])
        for rule in matching_restrictions(person, day, scope["post"], scope["serviceStart"], scope["serviceEnd"]):
            evidence[hashlib.sha256(encoded([scope, rule.request_id]).encode()).hexdigest()] = None
        # An approved day change is independent of overlapping intervals. Bind the
        # effective decision, not every edit to this person's availability.
        for decision in person.dated_availability or ():
            if decision.duty_date == day and not decision.allowed and not decision.blocker and decision.command_id:
                key = encoded([scope, "whole-day", decision.command_id])
                evidence[hashlib.sha256(key.encode()).hexdigest()] = decision.sequence
    return evidence


def reviewed_exceptions(scopes, people):
    evidence = sorted(_matching_limits(scopes, people))
    return {"oneOffRequested": scopes, **({"oneOffLimits": evidence} if evidence else {})}


def check_reviewed_exceptions(document, people, *, session=None, request_id=None, schedule_id=None):
    """A new restriction needs new consent. Removing an old one does not widen the duty."""
    scopes = document.get("oneOffRequested", ())
    if schedule_id is not None:
        scopes = [scope for scope in scopes if scope["scheduleId"] == schedule_id]
    reviewed = set(document.get("oneOffLimits", ()))
    missing = {sequence for key, sequence in _matching_limits(scopes, people).items() if key not in reviewed}
    if not missing:
        return
    # Older proposals bound the exact duty and intervals, but omitted day hashes.
    # Only the winning day entries committed before submission can be grandfathered.
    if None not in missing and session is not None and request_id:
        from nicegui_app.persistence.models import AvailabilityChangeRecord, MemberExchangeRecord
        request = session.get(MemberExchangeRecord, request_id)
        if request and all((row := session.get(AvailabilityChangeRecord, sequence)) is not None
                           and row.committed_at < request.created_at for sequence in missing):
            return
    raise WorkflowConflictError("A newly approved duty restriction needs fresh consent.")


def requested_weekdays(before, people):
    available = {person.id: person for person in people}
    result = []
    for index, party in enumerate(("applicant", "recipient")):
        incoming, person = before[1-index], before[index]["personId"]
        if person not in available or not available_for_transfer(available[person], incoming):
            result.append({**{key: incoming[key] for key in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")},
                "party": party, "personId": person})
    return result


def active_party(session, person_id, *, expected_id=None):
    from nicegui_app.services.member_authorization import has_verified_login, member_business_time
    account = session.scalar(select(MemberAccountRecord).where(MemberAccountRecord.prefect_id == person_id))
    from nicegui_app.services.directory_identity import membership_on
    person = membership_on(session, person_id, on=member_business_time(session).membership_date)
    if (not account or account.status != "active" or not person or not person.active
            or not session.scalar(select(MemberAccountRecord.id).where(MemberAccountRecord.id == account.id, has_verified_login()))
            or (expected_id is not None and account.id != expected_id)):
        raise ValueError("Both parties need the same active, verified, authorized member accounts.")
    return account


def regular_publication(workflow, session, identity):
    current = workflow._read_publication(session, PublicationId(identity))
    if not isinstance(current.plan, WeeklyDraft) or current.plan.custom is not None:
        raise ValueError("NOT_CONFIGURED: member exchanges outside regular same-week duties.")
    if current.status != "published":
        raise WorkflowConflictError("Select an effective published roster.")
    return current


def committed_member_consents(session, request, document):
    from nicegui_app.persistence.models import ExchangeEventRecord, OperationCommandRecord
    from nicegui_app.services.member_exchanges import digest
    actions = ["SUBMITTED"] + ([] if request.status == "WAITING_RECIPIENT" else ["ACCEPTED"])
    rows = session.scalars(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
        ExchangeEventRecord.action.in_(("SUBMITTED", "ACCEPTED"))).order_by(ExchangeEventRecord.version)).all()
    if [item.action for item in rows] != actions:
        raise WorkflowConflictError("New independently committed bilateral consent is required.")
    for index, item in enumerate(rows):
        command = session.get(OperationCommandRecord, item.command_id)
        result = json.loads(command.result_json) if command and command.status == "committed" else {}
        if (item.actor_id != (request.applicant_id, request.recipient_id)[index] or item.actor_basis != "member_consent"
                or command is None or command.operation_type != ("member_exchange_action" if index else "member_exchange_submitted")
                or result.get("id") != request.id or result.get("version") != item.version
                or result.get("proposalDigest") != digest(document)
                or json.loads(item.evidence).get("proposalDigest") != digest(document)):
            raise WorkflowConflictError("The committed consent evidence changed.")


def live_exchange(workflow, session, request, *, policy_override=None):
    document, current, policy, timing = _live_exchange(workflow, session, request, policy_override=policy_override)
    if document.get("kind") not in {"DRAFT_RECIPROCAL_RETURN", "RECIPROCAL_WAIVER"}:
        from nicegui_app.persistence.deadline_exceptions import effective_timing
        timing = effective_timing(session, request, timing, workflow._now())
    return document, current, policy, timing


def _live_exchange(workflow, session, request, *, policy_override=None):
    document = json.loads(request.document)
    if document.get("kind") == "DRAFT_RECIPROCAL_RETURN":
        from nicegui_app.services.member_draft_returns import live_draft_return
        return live_draft_return(workflow, session, request, document, policy_override=policy_override)
    if document.get("kind") == "REVERSAL":
        from nicegui_app.services.member_reversals import live_reversal
        return live_reversal(workflow, session, request, document, policy_override=policy_override)
    if document.get("kind") == "RECIPROCAL_WAIVER":
        from nicegui_app.services.reciprocal_waiver import live_waiver
        policy = live_waiver(workflow, session, request, document, policy_override=policy_override)
        from nicegui_app.services.reciprocal_waiver import review_mode
        return document, None, policy, {"closed": False, "emergency": False, "review": review_mode(policy)}
    current = regular_publication(workflow, session, request.schedule_id)
    people, _ = receiving_scopes(document)
    for person, account_id in zip(people, (request.applicant_id, request.recipient_id)):
        active_party(session, person, expected_id=account_id)
    for original in document["before"]:
        if not same_assignment(original, assignment(current, seat(seat_value(original)))):
            raise WorkflowConflictError("The exact reviewed assignment changed.")
    from nicegui_app.persistence.member_review_policy import request_policy
    policy = request_policy(session, request, document)
    if "selfServicePolicyVersion" in document and (type(document["selfServicePolicyVersion"]) is not int
            or document["selfServicePolicyVersion"] != policy.self_service_version):
        raise WorkflowConflictError("The proposal policy version differs from its original evidence.")
    if document.get("kind") == "ONE_WAY_COVER" and policy.missing_for("one_way_cover"):
        raise WorkflowConflictError("One-way cover requires the captured V10 policy.")
    if policy_override is not None:
        policy = policy_override
    if document.get("kind") == "RECIPROCAL_RETURN":
        from nicegui_app.services.member_returns import validate_link
        validate_link(workflow, session, request, document)
    if document.get("kind") == "RECIPROCAL_RECONFIRM":
        from nicegui_app.services.member_return_confirmation import validate_confirmation
        validate_confirmation(workflow, session, request, document, current)
    return document, current, policy, window(document["before"], policy, workflow._now())


def proposed_correction(workflow, session, request, current, document, *, command_id):
    if document.get("kind") == "DRAFT_RECIPROCAL_RETURN":
        from nicegui_app.services.member_draft_returns import prepare_live_intent
        return prepare_live_intent(workflow, session, request, current, document)
    if document.get("kind") == "RECIPROCAL_RECONFIRM":
        from nicegui_app.services.member_return_confirmation import validate_existing_duty
        validate_existing_duty(workflow, session, current)
        return None  # Binding confirmation, not a changed publication.
    if document.get("kind") == "REVERSAL":
        from nicegui_app.services.member_reversals import prepare_reversal
        return prepare_reversal(workflow, session, current, document, request_id=request.id, command_id=command_id)
    if document.get("kind") == "RECIPROCAL_WAIVER":
        return None  # No assignment changes; never construct a fake publication.
    people, leaves, occupied = workflow._publication_inputs(session, current.plan, exclude=current.identity)
    requested = document.get("oneOffRequested", [])
    _, scopes = receiving_scopes(document)
    available = {person.id: person for person in people}
    needed = [item for item in scopes if item["personId"] not in available
        or not available_for_transfer(available[item["personId"]], item)]
    if any(item not in requested for item in needed):
        raise WorkflowConflictError("A newly needed weekday exception was never included in this proposal.")
    check_reviewed_exceptions(document, people, session=session, request_id=request.id)
    granted = from_scopes(requested, schedule_id=request.schedule_id, source_version=current.version,
        request_id=request.id, proposal_digest=hashlib.sha256(encoded(document).encode()).hexdigest())
    changes = {seat(seat_value(item)): item["personId"] for item in document["after"]}
    return correct_publication(current, changes, reason="Bilateral member exchange", command_id=command_id,
        people=people, leaves=leaves, occupied=occupied, retained_weekdays=current_retentions(session, current), weekday_consents=granted,
        **ordinary_history_arguments(current.plan, workflow._current_publications(session), exclude=current.identity, session=session))
