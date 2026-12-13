"""Transactional request evidence/claims; publication is still the duty authority."""
from roster_policy.configurable import parse_business_id
import json
from sqlalchemy import delete, func, or_, select, update
from nicegui_app.persistence.models import (ExchangeEventRecord, ExchangeReservationRecord, MemberExchangeRecord,
    MemberNotificationRecord, MemberAccountRecord, PublicationOccupancyRecord, DraftExchangeReservationRecord)

ACTIVE = ("WAITING_RECIPIENT", "WAITING_HEAD", "AWAITING_PUBLICATION")


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def assignment(publication, seat):
    from roster_policy.configurable import row_for_seat
    cell = next((cell for cell in publication.plan.cells if cell.key == seat), None)
    if publication.status != "published" or cell is None or cell.state != "assigned":
        raise ValueError("The reviewed assignment is no longer effective.")
    row = row_for_seat(publication.plan.schedule, seat)
    return {"date": seat.duty_date.isoformat(), "post": seat.business.value, "seatIndex": seat.seat_index,
        "personId": cell.prefect_id, "name": cell.prefect_name, "room": row.room,
        "serviceStart": row.service.start, "serviceEnd": row.service.end}


def same_assignment(old, new):
    # A spelling correction does not invent a new duty/consent. Dates, people,
    # post, seat, room and service windows are material.
    return all(old[key] == new[key] for key in old if key != "name")


def receiving_scopes(proposal):
    """Exact receivers shared by feasibility and committed one-off proof reads."""
    before, after = proposal.get("before"), proposal.get("after")
    if proposal.get("kind") == "RECIPROCAL_RECONFIRM":
        people = proposal.get("parties")
        if (type(people) is not list or len(people) != 2 or people[0] == people[1]
                or any(type(p) is not str or not p for p in people) or type(before) is not list or len(before) != 1
                or after != before or before[0].get("personId") not in people or proposal.get("oneOffRequested") != []):
            raise ValueError("Reconfirmation needs two exact parties and an unchanged existing duty.")
        return tuple(people), []
    if proposal.get("kind") == "REVERSAL":
        people = proposal.get("parties")
        if (type(people) is not list or len(people) != 2 or any(type(p) is not str or not p for p in people)
                or people[0] == people[1] or type(before) is not list or type(after) is not list
                or not 1 <= len(before) <= 2 or len(after) != len(before)):
            raise ValueError("Restoration needs the two reviewed people and exact affected duties.")
        keys, result = set(), []
        for old, new in zip(before, after):
            fields = ("scheduleId", "date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")
            key = tuple(old[name] for name in fields[:4])
            if (key in keys or any(old[name] != new.get(name) for name in fields)
                    or old["personId"] not in people or new.get("personId") not in people or old["personId"] == new["personId"]):
                raise ValueError("Restoration cannot add unrelated duties or parties.")
            keys.add(key)
            result.append({**{name: old[name] for name in fields}, "personId": new["personId"],
                "party": "applicant" if new["personId"] == people[0] else "recipient"})
        if (sorted({item["scheduleId"] for item in before}) != proposal.get("restorationScheduleIds")
                or proposal.get("scheduleId") not in proposal["restorationScheduleIds"]):
            raise ValueError("Restoration must identify every owning publication.")
        return tuple(people), result
    if proposal.get("kind") == "RECIPROCAL_WAIVER":
        people = proposal.get("parties")
        if (before != [] or after != [] or proposal.get("oneOffRequested") != [] or type(people) is not list
                or len(people) != 2 or any(type(p) is not str or not p for p in people) or people[0] == people[1]):
            raise ValueError("A waiver needs two exact parties and no duty changes or weekday exceptions.")
        return tuple(people), []
    if proposal.get("kind") == "ONE_WAY_COVER" and (type(proposal.get("selfServicePolicyVersion")) is not int
            or proposal.get("selfServicePolicyVersion") != 2
            or "returnTerms" in proposal or "obligationId" in proposal):
        raise ValueError("One-way cover needs its prospective policy and cannot create return terms.")
    cover = proposal.get("kind") in {"ONE_WAY_COVER", "RECIPROCAL_COVER", "RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN"}
    if (proposal.get("kind") not in (None, "DIRECT", "ONE_WAY_COVER", "RECIPROCAL_COVER", "RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN") or type(before) is not list
            or type(after) is not list or len(before) != (1 if cover else 2) or len(after) != len(before)):
        raise ValueError("Invalid exact member proposal shape.")
    people = (before[0]["personId"], proposal.get("recipientPersonId") if cover else before[1]["personId"])
    if any(type(person) is not str or not person for person in people) or people[0] == people[1]:
        raise ValueError("The proposal needs distinct explicit members.")
    result = []
    for index, old in enumerate(before):
        party = "recipient" if index == 0 else "applicant"
        expected = {**{key: old[key] for key in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")},
            "personId": people[1-index], "party": party}
        if any(after[index].get(key) != value for key, value in expected.items() if key != "party"):
            raise ValueError("The proposed receiving duty differs from its exact source.")
        result.append(expected)
    return people, result


def consent_scopes_for_schedule(document, identity):
    scopes = document.get("oneOffRequested", [])
    if document.get("kind") == "REVERSAL":
        return [{k: v for k, v in item.items() if k != "scheduleId"} for item in scopes if item["scheduleId"] == identity]
    return scopes if document["scheduleId"] == identity else []


def reservation_key(request, item):
    from datetime import date
    return (request.draft_id or item.get("scheduleId", request.schedule_id), date.fromisoformat(item["date"]), item["post"], item["seatIndex"])


def reservation_model(request):
    return DraftExchangeReservationRecord if request.draft_id else ExchangeReservationRecord


def mark_recheck_drafts(session, identities, *, exclude=None):
    query = update(MemberExchangeRecord).where(MemberExchangeRecord.status.in_(ACTIVE), MemberExchangeRecord.draft_id.in_(identities))
    if exclude is not None:
        query = query.where(MemberExchangeRecord.id != exclude)
    session.execute(query.values(needs_recheck=True))


def reservation_party(document, index):
    if document.get("kind") in {"REVERSAL", "RECIPROCAL_RECONFIRM"}:
        return "applicant" if document["before"][index]["personId"] == document["parties"][0] else "recipient"
    return "applicant" if index == 0 else "recipient"


def schedule_scope(identities):
    # Restorations have at most two distinct publications, not unbounded swap chains.
    return or_(MemberExchangeRecord.schedule_id.in_(identities),
        func.json_extract(MemberExchangeRecord.document, "$.supersedesReturn.scheduleId").in_(identities),
        func.json_extract(MemberExchangeRecord.document, "$.restorationScheduleIds[0]").in_(identities),
        func.json_extract(MemberExchangeRecord.document, "$.restorationScheduleIds[1]").in_(identities))


def event(session, request, action, *, actor_id, basis, command_id, now, evidence=None, membership_date=None, notify=True):
    session.add(ExchangeEventRecord(request_id=request.id, version=request.version, action=action,
        actor_id=actor_id, actor_basis=basis, command_id=command_id, created_at=now, evidence=encoded(evidence or {})))
    if not notify:
        return
    for identity in (request.applicant_id, request.recipient_id):
        session.add(MemberNotificationRecord(request_id=request.id, version=request.version, account_id=identity,
            kind="DEADLINE_EXTENDED" if action == "DEADLINE_EXTENDED" else request.status, created_at=now))
    if request.status in {"WAITING_HEAD", "AWAITING_PUBLICATION", "APPLIED"}:
        from .person_notices import record_team_notice
        kind = {"WAITING_HEAD":"exchange_review_required", "AWAITING_PUBLICATION":"exchange_publication_pending",
            "APPLIED":"team_arrangement_changed"}[request.status]
        if action == "DEADLINE_EXTENDED":
            kind = "exchange_deadline_extended"
        record_team_notice(session, membership_date=membership_date, command_id=command_id, person_ids=(), team_id="study_prefects", kind=kind,
            head_kind=kind, now=now, reference=[request.id, request.version])


def finish(session, request, status, *, actor_id, basis, command_id, now, evidence=None, notify=True):
    request.status, request.updated_at = status, now
    request.needs_recheck = False
    request.version += 1
    model = reservation_model(request)
    session.execute(delete(model).where(model.request_id == request.id))
    event(session, request, status, actor_id=actor_id, basis=basis, command_id=command_id, now=now, evidence=evidence, notify=notify)
    if json.loads(request.document).get("kind") in {"RECIPROCAL_RETURN", "RECIPROCAL_RECONFIRM", "DRAFT_RECIPROCAL_RETURN"}:
        from nicegui_app.persistence.reciprocal import release_return
        release_return(session, request, actor_id=actor_id, command_id=command_id, now=now, notify=notify)
    if json.loads(request.document).get("kind") == "RECIPROCAL_WAIVER":
        from nicegui_app.persistence.models import ReciprocalObligationRecord
        obligation = session.get(ReciprocalObligationRecord, json.loads(request.document)["obligationId"])
        if obligation and obligation.waiver_request_id == request.id:
            obligation.waiver_request_id = None


def mark_recheck_schedules(session, identities, *, exclude=None):
    if identities:
        query = update(MemberExchangeRecord).where(MemberExchangeRecord.status.in_(ACTIVE), schedule_scope(identities))
        if exclude is not None:
            query = query.where(MemberExchangeRecord.id != exclude)
        session.execute(query.values(needs_recheck=True))


def mark_recheck_people(session, identities):
    if not identities:
        return
    accounts = select(MemberAccountRecord.id).where(MemberAccountRecord.prefect_id.in_(identities))
    schedules = select(PublicationOccupancyRecord.schedule_id).where(PublicationOccupancyRecord.person_id.in_(identities))
    session.execute(update(MemberExchangeRecord).where(MemberExchangeRecord.status.in_(ACTIVE), or_(
        MemberExchangeRecord.applicant_id.in_(accounts), MemberExchangeRecord.recipient_id.in_(accounts),
        schedule_scope(schedules))).values(needs_recheck=True))


def invalidate_for_publication(session, publication, *, command_id, now, previous=None):
    from datetime import date
    from roster_policy.configurable import BusinessId, SeatKey
    for request in session.scalars(select(MemberExchangeRecord).where(
            schedule_scope({publication.identity.value}), MemberExchangeRecord.status.in_(ACTIVE))):
        original = [item for item in json.loads(request.document)["before"]
            if item.get("scheduleId", request.schedule_id) == publication.identity.value]
        try:
            unchanged = all(same_assignment({k: v for k, v in item.items() if k != "scheduleId"}, assignment(publication,
                SeatKey(date.fromisoformat(item["date"]), parse_business_id(item["post"]), item["seatIndex"]))) for item in original)
        except ValueError:
            unchanged = False
        if not unchanged:
            finish(session, request, "INVALIDATED", actor_id=None, basis="publication_change", command_id=command_id,
                now=now, evidence={"cause": "reviewed_assignment_changed", "publicationVersion": publication.version})
    # A new CP/other-week assignment can also block a proposed incoming duty.
    # Mark, do not infer invalidity or mutate another publication here.
    old = {cell.key: cell for cell in previous.plan.cells} if previous else {}
    people = {person for cell in publication.plan.cells
        if previous is None or previous.status != publication.status or old.get(cell.key) != cell
        for person in (cell.prefect_id, old[cell.key].prefect_id if cell.key in old else None) if person}
    mark_recheck_people(session, people)
    mark_recheck_schedules(session, {publication.identity.value})
    from nicegui_app.persistence.reciprocal import recheck_publication
    recheck_publication(session, publication, command_id=command_id, now=now)
