"""Review exact live conflicts on an immutable Study draft before its first publication."""
from collections import defaultdict

from sqlalchemy import select
from roster_core import assignment_exception, occupancy_exception
from roster_core.dated_draft import DutyCommitment
from roster_core.effective_availability import membership_allows_date
from nicegui_app.services.phase_b import review_overlap
from roster_core.publication import DraftSource, effective_occupancy
from roster_core.schedule_draft import draft_kind
from roster_policy.configurable import row_for_seat
from nicegui_app.persistence.member_exchanges import ACTIVE
from nicegui_app.persistence.models import MemberExchangeRecord, PublicationSeriesRecord
from nicegui_app.services.operation_context import head_roster_scope
from nicegui_app.services.study_exception_scope import plan_in_year
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.ordinary_history import ordinary_history_arguments

def diagnose(workflow, session, snapshot, *, command_id):
    scope = head_roster_scope(workflow)
    authority = scope[1](session) if scope else {}
    draft = snapshot.draft
    year = draft.policy_ref.year_start
    if (authority.get("role") != "system_administrator" or authority.get("teamId") != "study_prefects"
            or authority.get("yearStart") != year or not plan_in_year(draft, year)):
        raise PermissionError("An active System Administrator and the current Study work scope are required.")
    if session.scalar(select(PublicationSeriesRecord.schedule_id).where(
            PublicationSeriesRecord.source_draft_id == snapshot.schedule_id)) is not None:
        raise WorkflowConflictError("This source already has a publication.")

    source = DraftSource.capture(snapshot.schedule_id, snapshot.version, draft)
    schedule_id = "ROSTER-" + source.identity[6:]
    current = workflow._current_publications(session)
    by_roster = {value.identity.value: value for value in current}
    people, leaves, occupied = workflow._publication_inputs(session, draft, publications=current)
    by_person = {person.id: person for person in people}
    from roster_core.ordinary_allocation import context_for_plan
    history_args = ordinary_history_arguments(draft, current, session=session)
    allocation = context_for_plan(draft, history_args["ordinary_history"]) if history_args else None
    assigned = {cell.key: by_person[cell.prefect_id] for cell in draft.cells
        if cell.state == "assigned" and cell.prefect_id in by_person}
    commitments = defaultdict(list)
    for duty in effective_occupancy(current):
        commitments[duty.person_id].append(duty)
    occupied_rules, assignment_rules, warnings, blockers, external_reviews = [], [], [], [], []
    prior = defaultdict(list)
    for cell in draft.cells:
        seat = [cell.key.duty_date.isoformat(), cell.key.business.value, cell.key.seat_index]
        if cell.state == "vacant":
            blockers.append({"rules": ["vacancy"], "seat": seat})
        if cell.state != "assigned":
            continue
        person = by_person.get(cell.prefect_id)
        marker = {"seat": seat, "personId": cell.prefect_id, "name": cell.prefect_name,
                  "room": row_for_seat(draft.schedule, cell.key).room}
        if person is None or not membership_allows_date(person, cell.key.duty_date):
            blockers.append({**marker, "rules": ["membership_or_questionnaire"]})
            continue
        if person.name != cell.prefect_name:
            blockers.append({**marker, "rules": ["person_changed"]})
            continue
        if allocation is not None:
            limits = allocation.violations(cell.key, cell.prefect_id, assigned)
            if limits:
                blockers.append({**marker, "rules": list(limits)})
        fact = occupancy_exception.fact_for(draft, schedule_id, cell)
        external, overlap = review_overlap(draft, cell, person, fact)
        if overlap:
            external_reviews.append({**overlap, "name": person.name, "room": marker["room"]})
        if external:
            assignment_rules.append(assignment_exception.AssignmentException(
                fact, ("external_overlap",), command_id, 0, external))
            warnings.append({**marker, "rules": ["external_overlap"], "assignments": [fact.payload()]})
        rules = assignment_exception.violations(draft, cell, person, leaves)
        if "training" in rules:
            blockers.append({**marker, "rules": ["training"]})
            rules = tuple(rule for rule in rules if rule != "training")
        if rules:
            assignment_rules.append(assignment_exception.AssignmentException(fact, rules, command_id, 0))
            warnings.append({**marker, "rules": list(rules), "assignments": [fact.payload()]})

        for duty in commitments[person.id]:
            other = DutyCommitment.from_occupied(duty).assignment
            rules = occupancy_exception.pair_rules(fact, other)
            if not rules:
                continue
            row = {**marker, "rules": list(rules), "assignments": [fact.payload(), other.payload()],
                   "otherVersion": duty.version}
            if not plan_in_year(by_roster[duty.schedule_id.value].plan, year):
                blockers.append({**row, "rules": ["outside_scope", *rules]})
                continue
            occupied_rules.append(occupancy_exception.OccupancyException(fact, other, command_id, 0))
            warnings.append(row)
        for other in prior[person.id]:
            rules = occupancy_exception.pair_rules(fact, other, plan=draft)
            if rules:
                occupied_rules.append(occupancy_exception.OccupancyException(fact, other, command_id, 0))
                warnings.append({**marker, "rules": list(rules), "assignments": [fact.payload(), other.payload()]})
        prior[person.id].append(fact)
    if session.scalar(select(MemberExchangeRecord.id).where(
            MemberExchangeRecord.draft_id == source.identity, MemberExchangeRecord.status.in_(ACTIVE)).limit(1)):
        blockers.append({"rules": ["pending_return"]})
    review = {"source": [source.identity, source.version, source.digest], "mode": draft_kind(draft),
              "warnings": warnings, "blockers": blockers, "authority": authority, "externalOverlaps": external_reviews}
    return review, (people, leaves, occupied, current), occupancy_exception.canonical(occupied_rules), assignment_exception.canonical(assignment_rules)
