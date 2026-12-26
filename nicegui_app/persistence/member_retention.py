"""Private Head-decision proof lookup; no recurring eligibility is widened.

Only current-version decisions or evidence carried continuously by a publication
can be used. A removed/reassigned/withdrawn duty cannot revive an old exception.
"""
from roster_policy.configurable import parse_business_id
import hashlib
import json
from datetime import date

from sqlalchemy import bindparam, text

from roster_core.dated_draft import RetainedWeekday, WeeklyDraft
from roster_policy import SchoolDay
from roster_policy.configurable import BusinessId, SeatKey


PROOF_QUERY = """SELECT r.id,r.prefect_id,r.status,r.decision,r.decision_actor_id,r.decided_at,
    c.status,c.operation_type FROM availability_reductions r
    LEFT JOIN operation_commands c ON c.command_id=r.decision_command_id"""


def proofs_from_rows(rows):
    proofs = {}
    for identity, person, status, document, actor, decided, command_status, operation in rows:
        if status != "approved" or command_status != "committed":
            continue
        if not actor or not decided or operation not in {"availability_reduction_decided", "head_availability_maintained"}:
            raise ValueError("Retained availability has no committed Head decision.")
        value = json.loads(document)
        if value.get("basis") not in {"head_review", "head_maintenance", "head_direct_review", "head_direct_maintenance"} or value.get("publishedAction") not in {"KEEP_EXISTING", "COORDINATE"}:
            continue
        preview = value["preview"]
        entries = []
        for item in preview["affected"]:
            if value["publishedAction"] == "COORDINATE" and not any(
                resolution["action"] == "keep" and all(resolution[field] == item[field]
                    for field in ("scheduleId", "version", "date", "post", "seatIndex"))
                for resolution in value.get("resolutions", ())):
                continue
            duty_date = date.fromisoformat(item["date"])
            from calendar import day_name
            if day_name[duty_date.weekday()].upper() not in preview["removals"]:
                raise ValueError("Retention differs from the approved weekday reduction.")
            scope = preview.get("scope")
            if scope and not scope["start"] <= item["date"] <= scope["end"]:
                raise ValueError("Retention exceeds the approved actual-date bounds.")
            entries.append(RetainedWeekday(SeatKey(duty_date, parse_business_id(item["post"]), item["seatIndex"]),
                person, item["scheduleId"], item["version"], identity))
        proofs[identity] = tuple(entries)
    return proofs


# Head batches are direct decisions. Use their original, committed receipt and
# corresponding person/day ledger rows, without inventing a member application.
BATCH_QUERY = """SELECT a.command_id, c.result_json,
    json_group_array(json_array(a.person_id, a.weekday, a.start_date, a.end_date, a.rule_profile, a.team_id))
    FROM availability_changes a JOIN operation_commands c ON c.command_id = a.command_id
    WHERE c.operation_type = 'head_dated_availability_batch' AND c.status = 'committed'
    AND a.allowed = 0 AND a.request_id IS NULL"""
BATCH_ORDER = " GROUP BY a.command_id ORDER BY min(a.sequence)"


def batch_proofs(rows):
    from uuid import NAMESPACE_URL, uuid5

    proofs = {}
    for command, result, ledger in rows:
        receipt = json.loads(result)
        review = receipt["review"]
        scope = receipt["scope"]
        fingerprint = review.pop("fingerprint", None)
        if (receipt["status"] != "saved" or receipt["allowed"] is not False or review["allowed"] is not False
                or fingerprint != hashlib.sha256(json.dumps(review, sort_keys=True).encode()).hexdigest()
                or receipt["publishedAction"] != "KEEP_EXISTING" or review["basis"] != "head_dated_batch"
                or review["scope"] != scope or review["publishedAction"] != "KEEP_EXISTING"):
            continue
        changes = {tuple(change) for change in json.loads(ledger)}
        decision = str(uuid5(NAMESPACE_URL, "service-weave:head-dated-batch:" + command))
        entries = []
        for row in review["people"]:
            person = row["personId"]
            if not row["changedDates"] or person not in receipt["changedPersonIds"]:
                continue
            changed_dates = {d["date"] for d in row["calendar"]
                             if d.get("activityChanged", d["before"] != d["after"])}
            for item in row["affected"]:
                if item["date"] not in changed_dates:
                    continue
                day = date.fromisoformat(item["date"])
                change = (person, day.weekday(), scope["start"], scope["end"], scope["ruleProfile"], scope["teamId"])
                if change in changes and scope["start"] <= item["date"] <= scope["end"]:
                    seat = SeatKey(day, parse_business_id(item["post"]), item["seatIndex"])
                    entries.append(RetainedWeekday(seat, person, item["scheduleId"], item["version"], decision))
        if entries:
            proofs[decision] = tuple(entries)
    return proofs


def _batch_proofs(session, assignments):
    if not assignments:
        return {}
    days = [seat.duty_date for seat, _ in assignments]
    sql = BATCH_QUERY + " AND a.person_id IN :people AND a.start_date <= :last AND a.end_date >= :first" + BATCH_ORDER
    query = text(sql).bindparams(bindparam("people", expanding=True))
    return batch_proofs(session.execute(query, dict(people=sorted({person for _, person in assignments}),
                                                    first=min(days).isoformat(), last=max(days).isoformat())))


def _read_proofs(session, column, values):
    if not values:
        return {}
    query = text(PROOF_QUERY + " WHERE r." + column + " IN :values ORDER BY r.decided_at,r.id").bindparams(
        bindparam("values", expanding=True))
    return proofs_from_rows(session.execute(query, {"values": sorted(values)}))


def validate_retention_proofs(publications, proofs):
    for publication in publications:
        for entry in getattr(publication.plan, "retained_weekdays", ()):
            if entry not in proofs.get(entry.decision_id, ()):
                raise ValueError("Publication retention has no matching approved decision evidence.")


def validate_stored_retentions(session, publications):
    entries = [item for value in publications for item in getattr(value.plan, "retained_weekdays", ())]
    proofs = _read_proofs(session, "id", {item.decision_id for item in entries})
    proofs.update(_batch_proofs(session, {(item.seat, item.person_id) for item in entries if item.decision_id not in proofs}))
    validate_retention_proofs(publications, proofs)


def current_retentions(session, current):
    if current.status != "published":
        return ()
    assigned = {(cell.key, cell.prefect_id) for cell in current.plan.cells if cell.state == "assigned"}
    proofs = _read_proofs(session, "prefect_id", {person for _, person in assigned})
    proofs.update(_batch_proofs(session, assigned))
    validate_retention_proofs((current,), proofs)
    by_seat = {item.seat: item for item in current.plan.retained_weekdays}
    for entries in proofs.values():
        for item in entries:
            if (item.schedule_id == current.identity.value and item.source_version == current.version
                    and (item.seat, item.person_id) in assigned):
                by_seat.setdefault(item.seat, item)
    return tuple(sorted(by_seat.values(), key=lambda item: item.seat.value))
