"""Obligation transitions in the owning member/publication transaction."""
from roster_policy.configurable import parse_business_id
import json
from sqlalchemy import func, select, update
from .models import ReciprocalObligationRecord, ReciprocalEventRecord, MemberExchangeRecord, MemberNotificationRecord
from .member_exchanges import encoded, assignment, same_assignment


def transition(session, obligation, status, action, *, actor_id, basis, command_id, now, evidence, notify=True):
    from .member_exchanges import ACTIVE
    session.execute(update(MemberExchangeRecord).where(MemberExchangeRecord.status.in_(ACTIVE),
        func.json_extract(MemberExchangeRecord.document, "$.kind") == "REVERSAL",
        func.json_extract(MemberExchangeRecord.document, "$.originalRequestId") == obligation.id).values(needs_recheck=True))
    if obligation.waiver_request_id:
        from .member_exchanges import ACTIVE, finish
        pending = session.get(MemberExchangeRecord, obligation.waiver_request_id)
        if pending and pending.status in ACTIVE:
            finish(session, pending, "INVALIDATED", actor_id=None, basis="obligation_change", command_id=command_id, now=now,
                evidence={"cause": "reviewed_obligation_changed"}, notify=notify)
    obligation.version += 1
    obligation.status, obligation.updated_at = status, now
    session.add(ReciprocalEventRecord(obligation_id=obligation.id, version=obligation.version, action=action,
        actor_id=actor_id, actor_basis=basis, command_id=command_id, created_at=now, evidence=encoded(evidence)))
    if not notify:
        return
    first = session.get(MemberExchangeRecord, obligation.id)
    recipients = {first.applicant_id, first.recipient_id}
    if obligation.ownership_version is not None:
        from .models import MemberAccountRecord
        recipients.update(session.scalars(select(MemberAccountRecord.id).where(MemberAccountRecord.prefect_id.in_(
            (obligation.obligor_person_id, obligation.entitled_person_id)))))
    for identity in recipients:
        session.add(MemberNotificationRecord(scope="reciprocal", request_id=obligation.id, version=obligation.version,
            account_id=identity, kind=status, created_at=now))


def release_return(session, request, *, actor_id, command_id, now, notify=True):
    document = json.loads(request.document)
    obligation = session.get(ReciprocalObligationRecord, document["obligationId"])
    if obligation and obligation.return_request_id == request.id and obligation.status in {"RETURN_PROPOSED", "UNFULFILLED"}:
        obligation.return_request_id = None
        transition(session, obligation, "UNFULFILLED" if obligation.exception_version else
            "NEEDS_COORDINATION" if obligation.return_document or request.status in {"INVALIDATED", "NEEDS_RECONFIRMATION"} else "WAITING_RETURN",
            "RETURN_REQUEST_ENDED", actor_id=actor_id, basis="request_outcome", command_id=command_id, now=now,
            evidence={"returnRequestId": request.id, "requestStatus": request.status}, notify=notify)


def recheck_publication(session, publication, *, command_id, now):
    from datetime import date
    from roster_policy.configurable import BusinessId, SeatKey
    from .member_exchanges import ACTIVE, finish
    first_ids = select(MemberExchangeRecord.id).where(MemberExchangeRecord.schedule_id == publication.identity.value)
    rows = session.scalars(select(ReciprocalObligationRecord).where(
        (ReciprocalObligationRecord.id.in_(first_ids) | ReciprocalObligationRecord.return_request_id.in_(first_ids)),
        ReciprocalObligationRecord.status.in_(("WAITING_RETURN", "RETURN_PROPOSED", "RETURN_EFFECTIVE", "FULFILLED", "UNFULFILLED"))))
    for obligation in rows:
        first = session.get(MemberExchangeRecord, obligation.id)
        pending = session.get(MemberExchangeRecord, obligation.return_request_id) if obligation.return_request_id else None
        if first.schedule_id == publication.identity.value:
            expected = json.loads(first.document)["after"][0]
        elif pending and pending.status in ACTIVE and json.loads(pending.document).get("supersedesReturn"):
            # The old retired snapshot is history, not a current target to
            # reassign. Its revival is checked by the new request's live guard.
            continue
        elif obligation.return_document and json.loads(obligation.return_document)["scheduleId"] == publication.identity.value:
            expected = json.loads(obligation.return_document)["assignment"]
        else:
            continue  # pending return requests are handled by the request owner
        try:
            actual = assignment(publication, SeatKey(date.fromisoformat(expected["date"]), parse_business_id(expected["post"]), expected["seatIndex"]))
            if same_assignment(expected, actual):
                continue
        except ValueError:
            pass
        if pending and pending.status in ACTIVE:
            finish(session, pending, "INVALIDATED", actor_id=None, basis="publication_change", command_id=command_id,
                now=now, evidence={"cause": "linked_cover_changed"})
        if obligation.status != "NEEDS_COORDINATION":
            transition(session, obligation, "UNFULFILLED" if obligation.exception_version else "NEEDS_COORDINATION", "LINKED_PUBLICATION_CHANGED", actor_id=None,
                basis="publication_change", command_id=command_id, now=now,
                evidence={"scheduleId": publication.identity.value, "version": publication.version})
