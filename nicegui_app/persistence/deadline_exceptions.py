"""Exact committed deadline evidence; never consent, review or publication power."""
from datetime import datetime
import hashlib
import json
from sqlalchemy import select
from .member_exchanges import encoded
from .models import ExchangeEventRecord, OperationCommandRecord

ACTION = "DEADLINE_EXTENDED"
OPERATION = "system_exchange_deadline_extended"
BASIS = "system_administrator_deadline_exception"


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def verified_exception(session, request):
    rows = session.scalars(select(ExchangeEventRecord).where(
        ExchangeEventRecord.request_id == request.id, ExchangeEventRecord.action == ACTION)
        .order_by(ExchangeEventRecord.version)).all()
    evidence_rows = []
    for event in rows:
        command = session.get(OperationCommandRecord, event.command_id)
        evidence_rows.append((event.version, event.actor_id, event.actor_basis, event.evidence,
            command.operation_type if command else None, command.status if command else None,
            command.result_json if command else None))
    return from_rows(request.id, request.document, request.final_deadline, evidence_rows)


def from_rows(identity, document, final_deadline, rows):
    previous = json.loads(document).get("finalCutoff")
    result = None
    for version, actor_id, basis, raw, operation, status, receipt_raw in rows:
        evidence = json.loads(raw)
        receipt = json.loads(receipt_raw) if status == "committed" else {}
        actor = evidence.get("actorEvidence", {})
        until = evidence.get("until")
        if (operation != OPERATION or basis != BASIS
                or actor.get("accountId") != actor_id or actor_id is None
                or type(actor.get("globalGrantVersion")) is not int or actor["globalGrantVersion"] < 1
                or receipt.get("actorEvidence") != actor or receipt.get("id") != identity
                or receipt.get("version") != version or receipt.get("deadlineException") != evidence
                or receipt.get("status") not in {"WAITING_HEAD", "AWAITING_PUBLICATION"}
                or evidence.get("reviewedVersion") != version-1
                or receipt.get("proposalDigest") != digest(json.loads(document))
                or evidence.get("proposalDigest") != receipt.get("proposalDigest")
                or evidence.get("previousDeadline") != previous
                or evidence.get("consentUnchanged") is not True or evidence.get("headReviewUnchanged") is not True
                or evidence.get("confirmed") is not True or type(evidence.get("reason")) is not str
                or type(until) is not str or not until.endswith("Z")):
            raise ValueError("The deadline exception lacks its exact committed global evidence.")
        parsed = datetime.fromisoformat(until.removesuffix("Z"))
        if parsed.tzinfo is not None or previous is None or parsed <= datetime.fromisoformat(previous.removesuffix("Z")):
            raise ValueError("The deadline exception is not an explicit extension.")
        previous, result = until, evidence
    if result and final_deadline != datetime.fromisoformat(result["until"].removesuffix("Z")):
        raise ValueError("The effective deadline differs from its committed exception.")
    if not result and final_deadline != (datetime.fromisoformat(previous.removesuffix("Z")) if previous else None):
        raise ValueError("The request deadline has no committed exception.")
    return result


def validate_history(connection):
    """Deep integrity/recovery only, not a polling health probe."""
    groups = {}
    for row in connection.execute("SELECT e.request_id,e.version,e.actor_id,e.actor_basis,e.evidence,"
            "c.operation_type,c.status,c.result_json FROM exchange_events e LEFT JOIN operation_commands c "
            "ON c.command_id=e.command_id WHERE e.action='DEADLINE_EXTENDED' ORDER BY e.request_id,e.version"):
        groups.setdefault(row[0], []).append(row[1:])
    for identity, document, final in connection.execute("SELECT id,document,final_deadline FROM member_exchanges"):
        from_rows(identity, document, datetime.fromisoformat(final) if final else None, groups.pop(identity, []))
    if groups:
        raise ValueError("An exception has no owning request.")


def effective_timing(session, request, timing, now):
    grant = verified_exception(session, request)
    if grant is None:
        return timing
    until = datetime.fromisoformat(grant["until"].removesuffix("Z"))
    return {**timing, "finalCutoff": until, "closed": now >= until, "deadlineException": grant}
