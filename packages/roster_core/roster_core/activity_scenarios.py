"""Read-only CP and custom comparisons through their existing generators."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import math

from roster_policy import AssistAssignmentMode
from roster_policy.configurable import ScheduleExceptions, SeatState, row_for_seat
from roster_policy.custom import CustomSchedule, compile_custom
from .cp_draft import CpDraft, CpPolicyRevision, compile_cp_operating, generate_cp_draft
from .dated_draft import WeeklyDraft, generate_draft, locked_cells
from .ordinary_fairness import ordinary_duty_weight
from .assist_seats import plan_policy
from .policy_settings import PolicyRevision
from .policy_scenarios import PersonScenario, ScenarioConflictError, ScenarioSource, ScenarioSummary, _differences
from .effective_policy import operational_closures, validate_calendar_versions, validate_operational_events


@dataclass(frozen=True)
class ActivityScenarioSpec:
    reference: PolicyRevision | CpPolicyRevision
    start: date
    end: date
    dates: tuple[date, ...]
    leaves: tuple = ()
    exceptions: ScheduleExceptions = ScheduleExceptions()
    custom: CustomSchedule | None = None
    assist_mode: AssistAssignmentMode = AssistAssignmentMode.LEGACY_FIXED_WEEKDAY
    history_multiplier: float = 1.0
    operational_events: tuple = ()
    operational_calendar_versions: tuple = ()


@dataclass(frozen=True)
class ActivityScenarioInputs:
    people: tuple
    occupied: tuple = ()
    history: tuple = ()
    source: ScenarioSource | None = None
    ordinary_history: object | None = None


@dataclass(frozen=True)
class ActivityScenarioComparison:
    rule_mode: str
    baseline_spec: ActivityScenarioSpec
    proposed_spec: ActivityScenarioSpec
    baseline: WeeklyDraft | CpDraft
    proposed: WeeklyDraft | CpDraft
    source: ScenarioSource | None
    baseline_summary: ScenarioSummary
    proposed_summary: ScenarioSummary
    changed_between_scenarios: int


def compile_activity(reference, start, end, dates, exceptions, *, custom=None, operational_events=()):
    if custom is not None:
        if (start, end, dates) != (custom.start, custom.end, custom.dates):
            raise ValueError('The custom period and selected dates must match the proposed schedule.')
        validate_operational_events(dates, operational_events)
        scoped, closed_services = operational_closures(reference.policy, dates, operational_events, exceptions)
        return compile_custom(reference.policy, custom, year_start=reference.year_start, exceptions=scoped,
                              closed_services=closed_services)
    if not isinstance(reference, CpPolicyRevision):
        raise ValueError('Ordinary rules require an explicit custom schedule in an activity comparison.')
    return compile_cp_operating(reference.policy, start=start, end=end, selected_dates=dates,
                                rooms_confirmed=True, exceptions=exceptions, operational_events=operational_events)


def validate_activity_spec(spec):
    if not isinstance(spec, ActivityScenarioSpec) or not isinstance(spec.reference, (PolicyRevision, CpPolicyRevision)):
        raise ValueError('Choose typed CP or custom activity settings.')
    if type(spec.dates) is not tuple:
        raise ValueError('Choose an explicit ordered tuple of activity dates.')
    schedule = compile_activity(spec.reference, spec.start, spec.end, spec.dates, spec.exceptions,
                                custom=spec.custom, operational_events=spec.operational_events)
    validate_calendar_versions(spec.dates, spec.operational_calendar_versions)
    if schedule.dates != spec.dates:
        raise ValueError('Choose unique activity dates in chronological order.')
    if (type(spec.leaves) is not tuple or any(type(item) is not tuple or len(item) != 2
            or type(item[0]) is not str or not item[0] or item[1] not in spec.dates for item in spec.leaves)):
        raise ValueError('Activity unavailability must identify a person and selected date.')
    if isinstance(spec.reference, CpPolicyRevision):
        if spec.assist_mode is not AssistAssignmentMode.LEGACY_FIXED_WEEKDAY or spec.history_multiplier != 1.0:
            raise ValueError('CP uses its own minute history, not ordinary Supervisor or weighted-history controls.')
    elif (not isinstance(spec.assist_mode, AssistAssignmentMode) or type(spec.history_multiplier) not in (int, float)
          or not math.isfinite(spec.history_multiplier) or not .8 <= spec.history_multiplier <= 2):
        raise ValueError('Choose a supported Supervisor mode and history weight from 0.8 to 2.')
    return schedule


def activity_spec_from_plan(plan):
    custom = plan.custom
    return ActivityScenarioSpec(plan.policy_ref, custom.start if custom else plan.start,
        custom.end if custom else plan.end, plan.schedule.dates, plan.leaves, plan.exceptions, custom,
        getattr(plan, 'assist_mode', AssistAssignmentMode.LEGACY_FIXED_WEEKDAY), getattr(plan, 'history_multiplier', 1.0),
        plan.operational_events, plan.operational_calendar_versions)


def _activity_summary(plan, inputs, directory, *, cp, source):
    counts, minutes, weights = defaultdict(int), defaultdict(int), defaultdict(float)
    # The saved A plan stays frozen. Apply the same live corrections to both summaries.
    corrections = frozenset(inputs.ordinary_history.current_nonservice) if not cp and inputs.ordinary_history else ()
    assigned = 0
    for cell in plan.cells:
        if cell.state != 'assigned':
            continue
        assigned += 1
        minutes[cell.prefect_id] += row_for_seat(plan.schedule, cell.key).service_minutes
        if corrections and (cell.prefect_id, cell.key.value) in corrections:
            continue
        counts[cell.prefect_id] += 1
        if not cp:
            weights[cell.prefect_id] += ordinary_duty_weight(cell.key.business, plan_policy(plan, cell.key.duty_date))
    current = {person.id: person for person in inputs.people}
    history = {identity: (minute, count) for identity, minute, count in inputs.history}
    rows = []
    for identity, person in sorted(directory.items()):
        live = current.get(identity)
        past_minutes, past_count = history.get(identity, (0, 0)) if live is not None else (None, None)
        rows.append(PersonScenario(identity, person.name, person.class_name,
            past_count if cp else live.history_duties if live else None,
            live.history_weight if live is not None and not cp else None,
            counts[identity], minutes[identity], weights[identity] if not cp else None,
            past_minutes if cp else None))
    vacant = sum(cell.state == 'vacant' for cell in plan.cells)
    return ScenarioSummary(assigned + vacant, assigned, vacant, sum(minutes.values()),
        _differences(source.plan, plan) if source else None, tuple(rows))


def build_activity_comparison(inputs, baseline, proposed):
    first_schedule, last_schedule = validate_activity_spec(baseline), validate_activity_spec(proposed)
    if (type(baseline.reference) is not type(proposed.reference)
            or baseline.reference.year_start != proposed.reference.year_start
            or (baseline.custom is None) != (proposed.custom is None)):
        raise ValueError('Compare settings within the same activity type, rule profile and school year.')
    cp = isinstance(proposed.reference, CpPolicyRevision)
    source = inputs.source
    if source:
        plan = source.plan
        if (type(plan.policy_ref) is not type(proposed.reference)
                or plan.policy_ref.year_start != proposed.reference.year_start
                or (plan.custom is None) != (proposed.custom is None)):
            raise ValueError('The source must use the selected activity type, rule profile and school year.')
        # Source A remains its exact saved arrangement; the request cannot relabel it.
        baseline = activity_spec_from_plan(plan)
    def generate(spec, schedule):
        preserved = source.plan if source else None
        fixed = locked_cells(preserved) if preserved else ()
        horizon = set(spec.dates)
        if not cp:
            horizon.update(day + timedelta(days=offset) for day in spec.dates for offset in (-1, 1)
                if date.min.toordinal() <= day.toordinal() + offset <= date.max.toordinal())
        occupied = tuple(item for item in inputs.occupied if item.duty_date in horizon)
        options = dict(people=inputs.people, leaves=spec.leaves, occupied=occupied,
                       exceptions=spec.exceptions, locked_cells=fixed, custom=spec.custom, preserved_plan=preserved,
                       operational_events=spec.operational_events, operational_calendar_versions=spec.operational_calendar_versions)
        try:
            if cp:
                return generate_cp_draft(spec.reference, start=spec.start, end=spec.end, selected_dates=spec.dates,
                    rooms_confirmed=True, history=inputs.history, **options)
            choices = preserved.assist_choices if preserved else ()
            if choices:
                required = {seat.key for row in schedule.rows for seat in row.seats if seat.state is SeatState.REQUIRED}
                previous = {cell.key for cell in preserved.cells if cell.state in {'assigned', 'vacant'}}
                if any(item.status == 'active' and item.seat in previous and item.seat not in required for item in choices):
                    raise ValueError('An active daily Supervisor choice would lose its original date or open duty.')
            return generate_draft(spec.reference, spec.dates[0], assist_mode=spec.assist_mode,
                history_multiplier=spec.history_multiplier, assist_choices=choices, ordinary_history=inputs.ordinary_history,
                generation_seed=preserved.generation_seed if preserved else None, **options)
        except ValueError as error:
            if source:
                raise ScenarioConflictError('incompatible_constraints',
                    'The proposal conflicts with retained locks, approvals, closures or daily choices. Review the affected arrangements first.') from error
            raise
    original = source.plan if source else generate(baseline, first_schedule)
    changed = generate(proposed, last_schedule)
    directory = {person.id: person for person in (*original.people, *changed.people, *inputs.people)}
    return ActivityScenarioComparison('cp' if cp else 'weekly', baseline, proposed, original, changed, source,
        _activity_summary(original, inputs, directory, cp=cp, source=source),
        _activity_summary(changed, inputs, directory, cp=cp, source=source), _differences(original, changed))
