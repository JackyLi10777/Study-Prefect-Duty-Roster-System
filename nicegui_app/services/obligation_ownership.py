"""Current responsibility without aliasing historical actors or their consent."""
import json
from sqlalchemy import select, and_, or_
from nicegui_app.persistence.models import (
    ReciprocalObligationRecord, ReciprocalEventRecord, MemberExchangeRecord,
    MemberAccountRecord, OperationCommandRecord, PersonRecord,
)
from nicegui_app.services.member_security import digest
from nicegui_app.services.workflow_types import WorkflowConflictError

ACTION = "IDENTITY_OWNERSHIP_CORRECTED"


def parties(session, first, *, verify=True):
    obligation = session.get(ReciprocalObligationRecord, first.id)
    original = json.loads(first.document)
    original_ids = (original["before"][0]["personId"], original["recipientPersonId"])
    if obligation.ownership_version is None:
        if obligation.obligor_person_id is not None or obligation.entitled_person_id is not None:
            raise WorkflowConflictError("Obligation ownership lacks its correction evidence.")
        ids, version = original_ids, 0
    else:
        ids = (obligation.obligor_person_id, obligation.entitled_person_id)
        version = obligation.ownership_version
        event = session.get(ReciprocalEventRecord, (first.id, version))
        command = session.get(OperationCommandRecord, event.command_id) if event else None
        evidence = json.loads(event.evidence) if event else {}
        expected = {"obligationId": first.id, "ownershipVersion": version,
                    "people": list(ids), "originDigest": digest(original),
                    "firstCover": evidence.get("ownership", {}).get("firstCover")}
        if (len(set(ids)) != 2 or None in ids or event is None or event.action != ACTION
                or event.actor_basis != "identity_correction" or evidence.get("ownership") != expected):
            raise WorkflowConflictError("The current obligation owner differs from its recorded decision.")
        if verify:
            receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
            if (command is None or command.operation_type != "person_identity_corrected"
                    or expected not in receipt.get("ownership", [])
                    or receipt.get("actorEvidence", {}).get("accountId") != event.actor_id
                    or receipt.get("actorEvidence", {}).get("globalGrantVersion") is None):
                raise WorkflowConflictError("Obligation ownership needs committed correction provenance.")
    from nicegui_app.services.member_authorization import has_verified_login
    rows = session.execute(select(MemberAccountRecord, has_verified_login()).where(MemberAccountRecord.prefect_id.in_(ids))).all()
    accounts = {row.prefect_id: row.id for row, verified in rows}
    usable = {row.prefect_id for row, verified in rows if row.status == "active" and verified}
    names = dict(session.execute(select(PersonRecord.id, PersonRecord.name_zh).where(PersonRecord.id.in_(ids))).all())
    return {"version": version, "originalPeople": list(original_ids),
            "originalAccounts": [first.applicant_id, first.recipient_id],
            "people": list(ids), "accounts": [accounts.get(identity) for identity in ids],
            "names": [names[identity] for identity in ids],
            "blockers": [{"code": "current_party_account_unavailable", "personId": identity,
                          "role": "obligor" if index == 0 else "entitled", "nextActor": "team_head",
                          "actions": ["review_account_binding"]} for index, identity in enumerate(ids) if identity not in usable]}


def first_cover_assignment(workflow, session, first):
    """An attributed current link does not replace the immutable original cover."""
    ownership = parties(session, first)
    original = json.loads(first.document)["after"][0]
    if not ownership["version"]:
        return original
    from roster_core.publication import PublicationId
    from nicegui_app.persistence.member_exchanges import assignment, same_assignment
    from nicegui_app.services.member_exchange_validation import seat, seat_value
    event = session.get(ReciprocalEventRecord, (first.id, ownership["version"]))
    link = json.loads(event.evidence)["ownership"]["firstCover"]
    if (not isinstance(link, dict) or link.get("scheduleId") != first.schedule_id
            or link.get("assignment", {}).get("personId") != ownership["people"][1]
            or seat_value(link["assignment"]) != seat_value(original)):
        raise WorkflowConflictError("Attributed first-cover responsibility needs review.")
    saved = workflow._read_publication(session, PublicationId(link["scheduleId"]), link["version"])
    if not same_assignment(link["assignment"], assignment(saved, seat(seat_value(original)))):
        raise WorkflowConflictError("Attributed first-cover link differs from its immutable publication.")
    return link["assignment"]


def visible_to(person_id, account_id):
    """SQL pagination stays ID-based; new ownership does not expose all history."""
    return or_(and_(ReciprocalObligationRecord.ownership_version.is_(None),
                   or_(MemberExchangeRecord.applicant_id == account_id, MemberExchangeRecord.recipient_id == account_id)),
               ReciprocalObligationRecord.obligor_person_id == person_id,
               ReciprocalObligationRecord.entitled_person_id == person_id)


def require_proposal_parties(session, first, request, document, *, reverse=False):
    current = parties(session, first)
    expected = current["accounts"][::-1] if reverse else current["accounts"]
    actual = [request.applicant_id, request.recipient_id]
    if (None in expected or (actual != expected if reverse else set(actual) != set(expected))
            or document.get("ownershipVersion", 0) != current["version"]):
        raise WorkflowConflictError("Current obligation ownership changed; obtain new personal consent.")
    return current
