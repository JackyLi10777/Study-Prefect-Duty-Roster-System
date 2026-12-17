"""One persistence adapter for the pure dated-availability contract."""
from dataclasses import replace
from datetime import timedelta
import hashlib
import json
from sqlalchemy import func, select

from roster_core.effective_availability import AvailabilityChange, DutyRestriction, resolve_availability
from roster_policy import SchoolDay
from nicegui_app.persistence.models import AvailabilityChangeRecord, AvailabilityReductionRecord, PrefectAvailabilityRecord, TeamRecord, OperationCommandRecord, TeamMembershipRecord
from nicegui_app.services.operation_context import current_operation_actor

STUDY_TEAM = "study_prefects"


SCHEDULING_CHANGE = "head_scheduling_changed"


def scheduling_states(session, membership_ids):
    """Resolve the Head's latest instruction for each school-year membership in a single read."""
    states = {key: dict(membershipId=key, paused=False, revision=0) for key in membership_ids}
    if not states:
        return states
    receipts = select(OperationCommandRecord.result_json).where(
        OperationCommandRecord.operation_type == SCHEDULING_CHANGE,
        OperationCommandRecord.status == "committed",
        func.json_extract(OperationCommandRecord.result_json, "$.scheduling.membershipId").in_(tuple(states)))
    for document in session.scalars(receipts):
        state = json.loads(document)["scheduling"]
        key = state["membershipId"]
        if state["revision"] > states[key]["revision"]:
            states[key] = state
    return states


def change_statement():
    # A member's request owns a personal restriction. A shared school activity
    # belongs to the Head batch receipt, without creating applications on behalf of pupils.
    rule = func.json_extract(AvailabilityReductionRecord.intent, "$.scope.restriction")
    activity = func.json_extract(OperationCommandRecord.result_json, "$.scope.activity")
    return select(AvailabilityChangeRecord, rule, activity).outerjoin(AvailabilityReductionRecord,
        AvailabilityChangeRecord.request_id == AvailabilityReductionRecord.id).outerjoin(OperationCommandRecord,
        (AvailabilityChangeRecord.command_id == OperationCommandRecord.command_id)
        & (OperationCommandRecord.operation_type == "head_dated_availability_batch"))


def membership_change(member, row, restriction, window):
    if member is None or member.person_id != row.person_id or member.membership_id != row.membership_id:
        raise ValueError("Availability membership provenance is inconsistent.")
    start = max(member.starts_on, row.start_date or member.starts_on)
    end = min(member.ends_before - timedelta(days=1), row.end_date or member.ends_before - timedelta(days=1))
    if start > end:
        return None
    limit = None
    if window is not None:
        limit = DutyRestriction.school_activity(json.loads(window))
    elif restriction is not None:
        limit = DutyRestriction(row.request_id, **json.loads(restriction))
    return AvailabilityChange(row.person_id, row.weekday, row.allowed, row.sequence,
                              row.command_id, limit.request_id if limit else row.request_id, start, end,
                              recurring=row.start_date is None, restriction=limit)


def resolve(session, *, team_id, rule_profile, baselines, dates, preview_changes=(), membership_activity=None):
    dates = tuple(dates)
    if session.get(TeamRecord, team_id) is None:
        raise ValueError("Unknown availability team scope.")
    rows = session.execute(change_statement().where(
        AvailabilityChangeRecord.team_id == team_id, AvailabilityChangeRecord.rule_profile == rule_profile,
        AvailabilityChangeRecord.person_id.in_(tuple(baselines))).order_by(AvailabilityChangeRecord.sequence)).all()
    memberships = session.scalars(select(TeamMembershipRecord).where(
        TeamMembershipRecord.person_id.in_(tuple(baselines)), TeamMembershipRecord.team_id == team_id)).all()
    by_id = {row.membership_id: row for row in memberships}
    changes = []
    for row, restriction, window in rows:
        change = membership_change(by_id.get(row.membership_id), row, restriction, window)
        if change is not None:
            changes.append(change)
    from nicegui_app.persistence.models import AvailabilityApplicationRecord
    questionnaire_commands = set(session.scalars(select(AvailabilityApplicationRecord.command_id).where(
        AvailabilityApplicationRecord.status == 'applied',
        AvailabilityApplicationRecord.membership_id.in_(tuple(by_id)))))
    resolved = resolve_availability(team_id=team_id, rule_profile=rule_profile, baselines=baselines,
        dates=dates, changes=changes, preview_changes=preview_changes, questionnaire_commands=questionnaire_commands)
    baseline_days = {key: set() for key in by_id}
    for identity, day in session.execute(select(PrefectAvailabilityRecord.membership_id, PrefectAvailabilityRecord.day)
            .where(PrefectAvailabilityRecord.membership_id.in_(tuple(by_id)))):
        baseline_days[identity].add(int(SchoolDay[day]))
    by_person = {identity: [] for identity in baselines}
    for membership in memberships:
        by_person[membership.person_id].append(membership)
    decisions = []
    from nicegui_app.services.questionnaire_availability import scheduling_statuses
    questionnaire_states = scheduling_statuses(session, (member for member in memberships
        if any(member.starts_on <= day < member.ends_before for day in dates)))
    instructions = scheduling_states(session, questionnaire_states)
    for decision in resolved.decisions:
        matching = [row for row in by_person[decision.person_id] if row.starts_on <= decision.duty_date < row.ends_before]
        if len(matching) > 1:
            raise ValueError("Overlapping membership profiles require identity correction.")
        member = matching[0] if matching else None
        effective = member is not None and (membership_activity or {}).get(member.membership_id, member.active)
        allowed = (decision.allowed if decision.sequence else rule_profile == "cp" or
                   member is not None and decision.duty_date.weekday() in baseline_days[member.membership_id])
        blocker = None
        if not effective:
            blocker = "membership_not_effective"
        elif instructions[member.membership_id]["paused"]:
            blocker = "scheduling_paused"
        elif not questionnaire_states[member.membership_id]['automaticEligible']:
            blocker = "questionnaire_ineligible"
        decisions.append(replace(decision, allowed=bool(allowed and blocker is None),
            questionnaire_allowed=bool(allowed) if effective and blocker else None,
            membership_id=member.membership_id if member else None,
            membership_version=member.membership_version if member else 0,
            preview=decision.preview or member is not None and member.membership_id in (membership_activity or {}),
            blocker=blocker))
    revision = rows[-1][0].sequence if rows else 0
    fingerprint = hashlib.sha256(json.dumps([resolved.fingerprint, revision, [item.payload() for item in decisions]],
        separators=(",", ":")).encode()).hexdigest()
    return replace(resolved, decisions=tuple(decisions), revision=revision, fingerprint=fingerprint)


def project_people(session, people, dates, *, team_id=STUDY_TEAM, rule_profile="weekly", preview_changes=(), membership_activity=None):
    people = tuple(people)
    dates = tuple(dates)
    resolution = resolve(session, team_id=team_id, rule_profile=rule_profile,
        baselines={person.id: person.available_days for person in people}, dates=dates, preview_changes=preview_changes,
        membership_activity=membership_activity)
    by_person = {person.id: [] for person in people}
    for decision in resolution.decisions:
        by_person[decision.person_id].append(decision)
    projected = tuple(replace(person, dated_availability=tuple(by_person[person.id]),
                         availability_fingerprint=resolution.fingerprint) for person in people)
    from nicegui_app.services.phase_b import project_people as coordination_people
    return coordination_people(session, projected, dates)


def append_changes(session, person_id, weekdays, allowed, *, now, rule_profile="weekly",
                   start=None, end=None, request_id=None, team_id=STUDY_TEAM, command_id=None, membership_id=None):
    actor = current_operation_actor()
    command_id = command_id or (actor.command_id if actor else None)
    command = session.get(OperationCommandRecord, command_id) if command_id else None
    if command is None or command.status != "pending":
        raise RuntimeError("Availability ordering requires this transaction's claimed command.")
    query = select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == person_id, TeamMembershipRecord.team_id == team_id)
    if membership_id is not None:
        query = query.where(TeamMembershipRecord.membership_id == membership_id)
    elif start is not None and end is not None:
        query = query.where(TeamMembershipRecord.starts_on <= end, TeamMembershipRecord.ends_before > start)
    else:
        query = query.where(TeamMembershipRecord.is_current.is_(True))
    members = session.scalars(query.order_by(TeamMembershipRecord.year_start)).all()
    if not members:
        raise ValueError("No membership covers this availability change.")
    weekdays = tuple(sorted(set(weekdays)))
    if start is not None and end is not None:
        requested = (start + timedelta(days=offset) for offset in range((end-start).days + 1))
        if any(sum(member.starts_on <= day < member.ends_before for member in members) != 1
               for day in requested if day.weekday() in weekdays):
            raise ValueError("The selected dates need one confirmed membership each; no partial availability change was saved.")
    rows = []
    for weekday in weekdays:
        change = AvailabilityChange(person_id, weekday, allowed, 1, command_id, request_id, start, end)
        for member in members:
            row = AvailabilityChangeRecord(team_id=team_id, person_id=person_id, membership_id=member.membership_id,
                rule_profile=rule_profile, weekday=change.weekday, allowed=change.allowed, start_date=start, end_date=end,
                request_id=request_id, command_id=command_id, committed_at=now)
            session.add(row)
            rows.append(row)
    session.flush()
    return tuple(row.sequence for row in rows)


def record_baseline(session, person_id, desired, *, now, request_id=None, touched_days=(), command_id=None, membership_id):
    current = set(session.scalars(select(PrefectAvailabilityRecord.day).where(
        PrefectAvailabilityRecord.membership_id == membership_id)).all())
    desired = set(desired)
    # Explicit approval establishes new precedence even if the permanent bit
    # was already false while a newer temporary addition was in effect.
    touched = (current ^ desired) | set(touched_days)
    for allowed in (False, True):
        append_changes(session, person_id, (int(SchoolDay[day]) for day in touched if (day in desired) == allowed),
            allowed, now=now, request_id=request_id, command_id=command_id, membership_id=membership_id)


def initialize_baselines(session, records, inputs, *, now, command_id):
    """Batch insertion for newly created people, with the same ordered facts.

    Only the directory's already claimed atomic import calls this initializer;
    it is not a second update path or a per-row query/backup loop.
    """
    command = session.get(OperationCommandRecord, command_id)
    if command is None or command.status != "pending":
        raise RuntimeError("An initial baseline requires the claimed directory import.")
    values = tuple(zip(records, inputs, strict=True))
    session.add_all([PrefectAvailabilityRecord(prefect_id=person.id, membership_id=person.membership_id, day=day)
        for person, item in values for day in item.available_days])
    session.add_all([AvailabilityChangeRecord(team_id=STUDY_TEAM, person_id=person.id, membership_id=person.membership_id,
        rule_profile="weekly", weekday=int(day), allowed=day.name in item.available_days, command_id=command_id, committed_at=now)
        for person, item in values for day in SchoolDay])
