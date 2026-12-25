"""A/B scheduling with the ordinary generator and an immutable input capture."""
from dataclasses import dataclass, replace
from datetime import date, timedelta
import math

from roster_policy import AssistAssignmentMode
from roster_policy.configurable import BusinessId, ScheduleExceptions, SeatKey, SeatState, row_for_seat
from .assist_seats import plan_policy, supervisor_history
from .cp_draft import CpDraft
from .dated_draft import WeeklyDraft, _compiled_policy_schedule, accepted_assist_ownership, generate_draft, locked_cells
from .ordinary_fairness import ordinary_duty_weight
from .policy_settings import PolicyRevision


class ScenarioConflictError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ScenarioSource:
    identity: str
    version: int
    kind: str
    plan: WeeklyDraft | CpDraft
    publication_id: str | None = None


@dataclass(frozen=True)
class ScenarioInputs:
    reference: PolicyRevision
    week_start: date
    people: tuple
    leaves: tuple = ()
    occupied: tuple = ()
    previous_assist: tuple = ()
    publication_history: tuple = ()
    effective_policies: tuple = ()
    source: ScenarioSource | None = None
    ordinary_history: object = None
    operational_events: tuple = ()


@dataclass(frozen=True)
class PersonScenario:
    person_id: str
    name: str
    class_name: str
    existing_duties: int | None
    existing_weight: float | None
    added_duties: int
    added_minutes: int
    added_weight: float | None
    existing_minutes: int | None = None


@dataclass(frozen=True)
class ScenarioSummary:
    required: int
    assigned: int
    vacant: int
    total_minutes: int
    changed: int | None
    people: tuple[PersonScenario, ...]
    history_start: date | None = None
    history_before: date | None = None


@dataclass(frozen=True)
class ScenarioComparison:
    week_start: date
    baseline: WeeklyDraft
    proposed: WeeklyDraft
    source: ScenarioSource | None
    baseline_history_multiplier: float
    proposed_history_multiplier: float
    baseline_summary: ScenarioSummary
    proposed_summary: ScenarioSummary
    changed_between_scenarios: int


def validate_scenario_request(year_start, proposed_policy, week_start, *weights):
    PolicyRevision(year_start, 1, proposed_policy)
    if (type(week_start) is not date or week_start.weekday() != 0
            or week_start < date(year_start, 9, 1)
            or week_start + timedelta(days=4) > date(year_start + 1, 8, 31)):
        raise ValueError('Choose a Monday whose full week belongs to this school year.')
    if any(type(value) not in (float, int) or not math.isfinite(value) or not .8 <= value <= 2
           for value in weights):
        raise ValueError('Choose history weights from 0.8 to 2.')


def select_scenario_source(week_start, drafts, publications):
    """A published correction supersedes its own draft, never another source."""
    issued = {item.source.identity: item for item in publications}
    sources = {}
    for identity, version, plan in drafts:
        if not isinstance(plan, WeeklyDraft) or plan.custom is not None or plan.schedule.dates[0] != week_start:
            continue
        current = issued.get(identity)
        if current is not None and current.status == 'published':
            sources[identity] = ScenarioSource(current.identity.value, current.version, 'published',
                                               current.plan, current.identity.value)
        else:
            sources[identity] = ScenarioSource(identity, version, 'draft', plan)
    # A publication can remain available after its source is outside a caller's draft selection.
    for item in publications:
        plan = item.plan
        if (item.status == 'published' and isinstance(plan, WeeklyDraft) and plan.custom is None
                and plan.schedule.dates[0] == week_start):
            sources[item.source.identity] = ScenarioSource(item.identity.value, item.version,
                                                           'published', plan, item.identity.value)
    if len(sources) > 1:
        raise ScenarioConflictError('ambiguous_source', 'More than one regular roster exists for this week. Review the source rosters first.')
    return next(iter(sources.values()), None)


def _differences(before, after):
    def values(plan):
        result = {}
        for cell in plan.cells:
            row = row_for_seat(plan.schedule, cell.key)
            result[cell.key] = (cell.state, cell.prefect_id, row.room, row.business_name, row.service, row.opening)
        return result
    first, last = values(before), values(after)
    return sum(first.get(key) != last.get(key) for key in first.keys() | last.keys())


def _summary(plan, inputs, source):
    corrections = frozenset(inputs.ordinary_history.current_nonservice) if inputs.ordinary_history else ()
    assignments = tuple(cell for cell in plan.cells if cell.state == 'assigned')
    from .ordinary_allocation import context_for_plan
    anchor = SeatKey(plan.schedule.dates[0], BusinessId.STUDY_ROOM, 1)
    context = context_for_plan(plan)
    dated = context is not None and plan_policy(plan, anchor.duty_date).uses_allocation
    history_start = context.period(anchor)[0] if dated else None
    def minutes(cell):
        return row_for_seat(plan.schedule, cell.key).service_minutes
    entries = []
    for person in inputs.people:
        own = tuple(cell for cell in assignments if cell.prefect_id == person.id)
        credited = tuple(cell for cell in own if (person.id, cell.key.value) not in corrections) if corrections else own
        past = context.facts(person.id, history_start, anchor.duty_date-timedelta(days=1)) if dated else ()
        existing_duties = len(past) if dated else person.history_duties
        existing_weight = sum(item.workload_weight for item in past) if dated else person.history_weight
        entries.append(PersonScenario(person.id, person.name, person.class_name, existing_duties,
            existing_weight, len(credited), sum(minutes(cell) for cell in own),
            sum(ordinary_duty_weight(cell.key.business, plan_policy(plan, cell.key.duty_date)) for cell in credited)))
    vacant = sum(cell.state == 'vacant' for cell in plan.cells)
    return ScenarioSummary(len(assignments) + vacant, len(assignments), vacant,
        sum(item.added_minutes for item in entries), _differences(source.plan, plan) if source else None,
        tuple(entries), history_start, anchor.duty_date if dated else None)


def build_scenario_comparison(inputs, proposed_policy, *, history_multiplier=1.0, proposed_history_multiplier=1.0):
    validate_scenario_request(inputs.reference.year_start, proposed_policy, inputs.week_start,
                              history_multiplier, proposed_history_multiplier)
    source = inputs.source
    plan = source.plan if source else None
    exceptions = plan.exceptions if plan else ScheduleExceptions()
    events = plan.operational_events if plan else inputs.operational_events
    mode = plan.assist_mode if plan else AssistAssignmentMode.LEGACY_FIXED_WEEKDAY
    choices = plan.assist_choices if plan else ()
    seed = plan.generation_seed if plan else None
    fixed = locked_cells(plan) if plan else ()
    proposed_ref = PolicyRevision(inputs.reference.year_start, inputs.reference.revision, proposed_policy)
    def generate(reference, effective, weight):
        friday = inputs.week_start + timedelta(days=4)
        friday_ref = dict(effective)[friday] if effective else reference
        rotation = friday_ref.policy.supervisor_rotation
        history = supervisor_history(rotation, inputs.publication_history, friday) if rotation else ()
        try:
            if choices:
                schedule = _compiled_policy_schedule(reference, inputs.week_start, exceptions, None, effective, events)
                required = {seat.key for row in schedule.rows for seat in row.seats if seat.state is SeatState.REQUIRED}
                originally_required = {cell.key for cell in plan.cells if cell.state in {'assigned', 'vacant'}}
                if any(choice.status == 'active' and choice.seat in originally_required and choice.seat not in required
                       for choice in choices):
                    raise ValueError('An active daily choice would no longer have an open duty.')
            draft = generate_draft(reference, inputs.week_start, inputs.people, exceptions=exceptions,
                leaves=inputs.leaves, occupied=inputs.occupied, assist_mode=mode, history_multiplier=weight,
                previous_assist=dict(inputs.previous_assist), locked_cells=fixed, assist_choices=choices,
                generation_seed=seed, supervisor_history=history, effective_policies=effective, preserved_plan=plan,
                ordinary_history=inputs.ordinary_history, operational_events=events)
        except ValueError as error:
            if plan:
                raise ScenarioConflictError('incompatible_constraints',
                    'The proposed rules conflict with retained locks, closures or daily choices. Review those arrangements first.') from error
            raise
        # Match actual generation's returned ownership, without persisting its update map.
        return accepted_assist_ownership(replace(draft, output_style=plan.output_style if plan else 'sing_yin_regular_weekly_v1'))[0]
    baseline = generate(inputs.reference, inputs.effective_policies, history_multiplier)
    proposed = generate(proposed_ref, (), proposed_history_multiplier)
    return ScenarioComparison(inputs.week_start, baseline, proposed, source,
        history_multiplier, proposed_history_multiplier, _summary(baseline, inputs, source),
        _summary(proposed, inputs, source), _differences(baseline, proposed))
