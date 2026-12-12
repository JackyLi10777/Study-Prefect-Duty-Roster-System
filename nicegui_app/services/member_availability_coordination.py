"""Head-only coordination of one reduction's affected published assignments.

Preparation is read-only. Storage is called inside the original member command
transaction, after its decision receipt is recorded but before the sole commit.
"""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from roster_policy.configurable import parse_business_id
from dataclasses import replace
from datetime import date
import hashlib
import json

from roster_core.dated_draft import RetainedWeekday
from roster_core.publication import PublicationId, correct_publication, encode_publication, effective_occupancy
from roster_core.schedule_draft import encode_draft, edit_draft
from roster_policy import SchoolDay
from roster_policy.configurable import BusinessId, SeatKey, row_for_seat
from nicegui_app.services.dated_document import service_display_fields
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.models import OperationCommandRecord
from nicegui_app.services.workflow_types import WorkflowConflictError


FIELDS = {"scheduleId", "version", "date", "post", "seatIndex", "action", "replacementId"}


def key(item):
    return item["scheduleId"], item["date"], item["post"], item["seatIndex"]


def normalize_resolutions(values):
    if not isinstance(values, (list, tuple)):
        raise ValueError("Provide explicit per-assignment resolutions.")
    result = []
    for item in values:
        if type(item) is not dict or set(item) - {"serviceTime", "postLabel", "postLabelZh"} != FIELDS:
            raise ValueError("Each resolution must identify its exact reviewed assignment and action.")
        PublicationId(item["scheduleId"])
        SeatKey(date.fromisoformat(item["date"]), parse_business_id(item["post"]), item["seatIndex"])
        if type(item["version"]) is not int or item["version"] < 1:
            raise ValueError("Each resolution requires its reviewed publication version.")
        if item["action"] not in {"keep", "replace", "vacant"}:
            raise ValueError("Choose retain, replacement, or explicit vacancy for each assignment.")
        replacement = item["replacementId"]
        if ((item["action"] == "replace" and (type(replacement) is not str or not 1 <= len(replacement) <= 64))
                or (item["action"] != "replace" and replacement is not None)):
            raise ValueError("Only a replacement action can carry a selected person.")
        # Preview text is never a command input. Validate authority against the live seat.
        result.append({name: value for name, value in item.items() if name in FIELDS})
    if len({key(item) for item in result}) != len(result):
        raise ValueError("An assignment cannot have two resolutions.")
    return tuple(sorted(result, key=key))


def child_command(parent, identity):
    return "availability-pub:" + hashlib.sha256((parent + "\0" + identity).encode()).hexdigest()[:40]


def reviewed_people(people, person_id, preview):
    """Preview eligibility only; re-read committed deltas before storing children.

    A preview-marked projection cannot survive strict persisted draft decoding.
    Unrelated dates (including a second Wednesday) retain their current result.
    """
    result = []
    scope = preview.get("scope")
    from nicegui_app.services.member_dated_availability import DAY_CODES
    removals = {DAY_CODES.index(day) for day in preview["removals"]}
    additions = {int(SchoolDay[day]) for day in preview.get("added", ())}
    for entry in people:
        if entry.id != person_id:
            result.append(entry)
            continue
        decisions = entry.dated_availability
        if decisions is not None:
            def change(item):
                if scope and not scope["start"] <= item.duty_date.isoformat() <= scope["end"]:
                    return item
                if scope and scope.get("restriction"):
                    from roster_core.effective_availability import DutyRestriction
                    restriction = DutyRestriction(preview["requestId"], **scope["restriction"])
                    if item.duty_date.weekday() not in removals or restriction in item.restrictions:
                        return item
                    return replace(item, restrictions=(*item.restrictions, restriction), preview=True)
                blocked = item.blocker in {"questionnaire_ineligible", "questionnaire_continuing"}
                before = item.questionnaire_allowed if blocked else item.allowed
                if blocked and before is None:
                    raise WorkflowConflictError("Reload current questionnaire availability before previewing dated changes.")
                allowed = False if item.duty_date.weekday() in removals else True if item.duty_date.weekday() in additions else before
                if allowed == before:
                    return item
                return replace(item, questionnaire_allowed=allowed, preview=True) if blocked else replace(item, allowed=allowed, preview=True)
            decisions = tuple(change(item) for item in decisions)
        result.append(replace(entry, available_days=entry.available_days if scope else frozenset(SchoolDay[day] for day in preview["after"]),
            dated_availability=decisions))
    return tuple(result)


def prepare(workflow, session, person, preview, resolutions, *, decision_id, command_id):
    affected = {key(item): item for item in preview["affected"]}
    if {key(item) for item in resolutions} != set(affected):
        raise WorkflowConflictError("Resolve every affected assignment exactly once; unrelated assignments cannot be edited here.")
    if any(item["version"] != affected[key(item)]["version"] for item in resolutions):
        raise WorkflowConflictError("A reviewed publication version changed.")
    current = workflow._current_publications(session)
    by_id = {value.identity.value: value for value in current}
    affected_ids = {item["scheduleId"] for item in resolutions}
    unaffected = tuple(value for value in current if value.identity.value not in affected_ids)
    changed, summaries, fingerprints = [], [], []
    for identity in sorted({item["scheduleId"] for item in resolutions}):
        original = by_id[identity]
        selected = [item for item in resolutions if item["scheduleId"] == identity]
        people, leaves, occupied = workflow._publication_inputs(session, original.plan, exclude=original.identity, publications=current)
        people = reviewed_people(people, person.id, preview)
        retained = {item.seat: item for item in current_retentions(session, original)}
        cells = {cell.key: cell for cell in original.plan.cells}
        changes = {}
        for item in selected:
            seat = SeatKey(date.fromisoformat(item["date"]), parse_business_id(item["post"]), item["seatIndex"])
            before = cells[seat]
            if original.status != "published" or before.state != "assigned" or before.prefect_id != person.id:
                raise WorkflowConflictError("The affected assignment is no longer owned by this request's person.")
            if item["action"] == "keep":
                retained.setdefault(seat, RetainedWeekday(seat, person.id, identity, original.version, decision_id))
            else:
                if item["replacementId"] == person.id:
                    raise ValueError("Use retain for the existing person; replacement must be someone else.")
                changes[seat] = item["replacementId"]
        evidence = tuple(sorted(retained.values(), key=lambda item: item.seat.value))
        proof_plan = replace(original.plan, retained_weekdays=evidence)
        from roster_core.publication import continuing_questionnaire_people
        people = continuing_questionnaire_people(original, changes, people)
        # Full state validation also works when every choice is retain and no
        # publication version needs writing. That preview is not a publication.
        validated = edit_draft(proof_plan, changes, people=people, leaves=leaves, occupied=occupied,
            locks=tuple(seat for seat in original.plan.locks if seat not in changes),
            **ordinary_history_arguments(original.plan, unaffected, session=session))
        fingerprints.append([identity, original.version, encode_draft(validated)])
        updated = correct_publication(original, changes, reason="Head-coordinated availability decision",
            command_id=child_command(command_id, identity), people=people, leaves=leaves, occupied=occupied,
            retained_weekdays=evidence,
            **ordinary_history_arguments(original.plan, unaffected, session=session)) if changes else None
        if updated:
            changed.append((original, updated))
        final_cells = {cell.key: cell for cell in validated.cells}
        for item in selected:
            seat = SeatKey(date.fromisoformat(item["date"]), parse_business_id(item["post"]), item["seatIndex"])
            row = row_for_seat(original.plan.schedule, seat)
            summaries.append({**item, "beforeName": cells[seat].prefect_name, "afterName": final_cells[seat].prefect_name,
                **service_display_fields(original.plan, seat),
                "serviceStart": row.service.start, "serviceEnd": row.service.end, "room": row.room,
                "resultVersion": updated.version if updated else original.version})
    final_by_id = {**by_id, **{new.identity.value: new for _, new in changed}}
    final = tuple(final_by_id.values())
    effective_occupancy(final)  # Detect cross-publication same-date collisions.
    # Recheck new adjacent/custom occupancy as a whole, not each old half.
    for index, (original, updated) in enumerate(changed):
        people, leaves, occupied = workflow._publication_inputs(session, updated.plan, exclude=updated.identity, publications=final)
        people = reviewed_people(people, person.id, preview)
        people = continuing_questionnaire_people(updated, {}, people)
        validated = edit_draft(updated.plan, {}, people=people, leaves=leaves, occupied=occupied,
            **ordinary_history_arguments(updated.plan, final, exclude=updated.identity, session=session))
        if getattr(validated, "ordinary_history", None) is not None:
            changed[index] = (original, replace(updated,
                plan=replace(updated.plan, ordinary_history=validated.ordinary_history)))
    digest = hashlib.sha256(json.dumps([preview, resolutions, fingerprints], ensure_ascii=False,
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    summaries.sort(key=lambda item: (item["date"], item["scheduleId"], item["post"], item["seatIndex"]))
    return {**preview, "fingerprint": digest, "resolutions": list(resolutions), "assignments": summaries,
        "authority": "head_availability_coordination", "changedPublications": len(changed)}, tuple(changed)


def publication_receipts(prepared):
    return [{"commandId": value.command_id, "scheduleId": value.identity.value, "version": value.version,
        "documentDigest": hashlib.sha256(encode_publication(value).encode()).hexdigest()} for _, value in prepared]


def store(workflow, session, prepared, *, parent_command):
    for original, value in prepared:
        record, replay = workflow._claim_operation_command(session, operation_type="publication_corrected", command_id=value.command_id,
            payload={"parentCommand": parent_command, "scheduleId": value.identity.value, "expectedVersion": original.version})
        if replay is not None:
            raise WorkflowConflictError("A child publication command already exists without its parent result.")
        receipt = publication_receipts(((original, value),))[0]
        workflow._commit_operation_command(session, record=record,
            result={name: item for name, item in receipt.items() if name != "commandId"}, roster_week_id=None)
        workflow._store_publication(session, original, value)
        workflow._audit(session, "publication_corrected", None, {"version": value.version, "parentCommand": parent_command})


def backup_commands(workflow, session, receipt, *, parent_command):
    """Only finish children proven to belong to the parent's verified snapshot."""
    commands = []
    for item in receipt.get("publications", []):
        command_id = child_command(parent_command, item["scheduleId"])
        expected = {key: value for key, value in item.items() if key != "commandId"}
        record = session.get(OperationCommandRecord, command_id)
        fingerprint = workflow._operation_fingerprint("publication_corrected", {"parentCommand": parent_command,
            "scheduleId": item["scheduleId"], "expectedVersion": item["version"] - 1})
        if (command_id != item["commandId"] or record is None or record.status != "committed"
                or record.operation_type != "publication_corrected" or record.request_fingerprint != fingerprint
                or workflow._decode_operation_receipt(record.result_json) != expected):
            raise WorkflowConflictError("The coordinated publication receipt requires recovery review.")
        workflow._read_publication_receipt(session, command_id, expected)
        commands.append(command_id)
    return tuple(commands)
