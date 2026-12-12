"""Read-only, applicant-scoped reminders; directory mapping is not identity.

An optional operator-supplied JSON file connects the existing team directory to
stable Person IDs. No name matching, enrolment, message sending or database write.
"""
import json
import os
from pathlib import Path
import re

from nicegui_app.services.workflow_types import WorkflowConflictError
from roster_core.publication import PublicationError


def contact_for(team_id, person_id):
    path = os.getenv("SING_YIN_TEAM_DIRECTORY_FILE", "").strip()
    if not path:
        return {"status": "unconfigured", "number": None}
    try:
        with Path(path).open("rb") as source:
            data = source.read(1_048_577)
        if len(data) > 1_048_576:
            raise ValueError("Directory too large")
        payload = json.loads(data)
        if payload.get("schemaVersion") != 1 or type(payload.get("contacts")) is not list:
            raise ValueError("Unknown directory contract")
        matches = [row for row in payload["contacts"]
                   if row["teamId"] == team_id and row["personId"] == person_id]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"status": "invalid", "number": None}
    if len(matches) != 1:
        return {"status": "missing" if not matches else "ambiguous", "number": None}
    raw = matches[0].get("internationalPhone")
    # An explicit '+' is the declaration of international format. A local-only
    # number is never assigned an inferred country, even for this HK school.
    if type(raw) is not str or not re.fullmatch(r"\+[0-9 ()\-.]+", raw):
        return {"status": "invalid", "number": None}
    number = re.sub(r"[ ()\-.]", "", raw[1:])
    if not re.fullmatch(r"[1-9][0-9]{5,14}", number):
        return {"status": "invalid", "number": None}
    return {"status": "ready", "number": number}


def prepare_reminder(portal, identity):
    """One consistent authorized read, deliberately without command/reconciliation."""
    portal._guard()
    exchanges = portal._exchange_actions()
    with portal._workflow._session() as session:
        portal._workflow._begin_consistent_read(session)
        account, request = exchanges._request(session, identity)
        if request.applicant_id != account.id:
            raise PermissionError("Only the applicant can prepare this reminder.")
        if request.status != "WAITING_RECIPIENT":
            return {"available": False, "status": request.status}
        document = json.loads(request.document)
        if document.get("kind") not in {None, "DIRECT", "ONE_WAY_COVER", "RECIPROCAL_COVER"}:
            return {"available": False, "status": "UNSUPPORTED_REMINDER"}
        now = portal._workflow._now()
        if request.reply_deadline and now >= request.reply_deadline:
            return {"available": False, "status": "EXPIRED"}
        try:
            document, current, _, timing = exchanges._live(session, request)
            if timing["closed"]:
                return {"available": False, "status": "EXPIRED"}
            from nicegui_app.persistence.member_exchanges import reservation_key, reservation_model, reservation_party
            for index, item in enumerate(document["before"]):
                if reservation_party(document, index) == "applicant":
                    claim = session.get(reservation_model(request), reservation_key(request, item))
                    if claim is None or claim.request_id != request.id:
                        raise WorkflowConflictError("The applicant's claim changed.")
            from nicegui_app.services.member_exchange_validation import proposed_correction
            proposed_correction(portal._workflow, session, request, current, document,
                                command_id="read-only-reminder-preview")
        except (ValueError, WorkflowConflictError, PublicationError):
            return {"available": False, "status": "INVALIDATED"}
        from nicegui_app.persistence.models import MemberAccountRecord, PersonRecord
        recipient = session.get(MemberAccountRecord, request.recipient_id)
        person = session.get(PersonRecord, recipient.prefect_id)
        # _live checks that this account still owns the exact proposal party.
        return {"available": True, "requestId": request.id, "version": request.version,
                "status": request.status, "kind": document.get("kind", "DIRECT"),
                "recipient": person.name_zh, "contact": contact_for("study_prefects", person.id),
                "before": [{k: row[k] for k in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")}
                           for row in document["before"]],
                "href": "/members/exchanges/" + request.id}
