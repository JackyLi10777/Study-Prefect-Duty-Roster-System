"""Read-only, applicant-scoped reminders; directory mapping is not identity.

An optional operator-supplied JSON file connects the existing team directory to
stable Person IDs. No name matching, enrolment, message sending or database write.
"""
import json
import os
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit
import re

from nicegui_app.services.workflow_types import WorkflowConflictError
from roster_core.publication import PublicationError


REMINDER_KINDS = frozenset({
    "DIRECT", "ONE_WAY_COVER", "RECIPROCAL_COVER", "RECIPROCAL_RETURN",
    "DRAFT_RECIPROCAL_RETURN", "RECIPROCAL_RECONFIRM",
})


def public_member_origin(value):
    """Only an operator-configured HTTPS site can be included in an invitation."""
    parsed = urlsplit(value)
    host = parsed.hostname
    if (parsed.scheme != "https" or not host or parsed.username is not None or parsed.password is not None
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
            or "\\" in value or any(ch.isspace() for ch in value) or parsed.port == 0):
        raise ValueError("Configure the canonical HTTPS website origin.")
    try:
        local = not ip_address(host).is_global
    except ValueError:
        local = "." not in host or host.rstrip(".").lower().endswith((".localhost", ".local"))
    if local:
        raise ValueError("Use a public site, not a local address.")
    return value.rstrip("/")


def configured_member_origin():
    # The site's historical default also serves the maintenance page.
    value = os.getenv("SING_YIN_PUBLIC_URL", "").strip()
    try:
        return public_member_origin(value) if value else None
    except ValueError:
        return None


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
        if document.get("kind", "DIRECT") not in REMINDER_KINDS:
            return {"available": False, "status": "UNSUPPORTED_REMINDER"}
        now = portal._workflow._now()
        if request.reply_deadline and now >= request.reply_deadline:
            return {"available": False, "status": "EXPIRED"}
        try:
            from nicegui_app.services.member_exchange_timing import pending_transition
            document, current, policy, timing = exchanges._live(session, request)
            if timing["closed"]:
                return {"available": False, "status": "EXPIRED"}
            if transition := pending_transition(session, request, document, policy, timing):
                return {"available": False, "status": transition}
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
