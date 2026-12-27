"""Policy-driven ordinary drafts, independent of UI, SQL and public exports.

The frozen document is the read/edit seam: no operation consults current policy
behind the caller's back. Publication must revalidate live eligibility later.
Single-seat defaults retain their existing modes; explicit weekday/seat owners
extend the same dated constraints to multiple Assist seats.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
import json
import math
import re

from roster_policy import AssistAssignmentMode, PrefectRole, SchoolDay, is_chinese_display_name
from roster_policy.configurable import parse_business_id
from roster_policy.configurable import (
    ApprovedUnavailable, BusinessId, CompiledSchedule, ScheduleExceptions,
    ScheduleMode, SeatKey, SeatState, compile_weekly,
)
from roster_policy.policy_codec import decode_weekly_policy, encode_weekly_policy, _unique_object, _reject_nonfinite
from roster_policy.custom import CustomSchedule, compile_custom, custom_payload, decode_custom
from .generator import (
    RosterGenerationError, _assist_schedule, _candidate_score,
    _normalized_history_priority_multiplier, legacy_assist_weekday_mapping,
)
from .models import Prefect
from .weekday_consent import WeekdayConsent
from .policy_settings import PolicyRevision
from .effective_policy import OperationalEvent, operational_closures, validate_calendar_versions, validate_operational_events
from .assist_seats import (
    assist_settings_for, configured_owners, plan_policy, plan_rotation, seat_role_allowed, solve_assist_seats,
    solve_effective_assist,
    solve_supervisor_rotation, supervisor_thursday_friday, validate_supervisor_history,
)
from .ordinary_fairness import ORDINARY_WEIGHTS as _WEIGHTS, ordinary_duty_weight
from .ordinary_allocation import OrdinaryHistory, uses_dated_history
from .daily_assist import AssistChoice, canonical_choices, validate_choices, active_choices, supersede_choices
from . import occupancy_exception as occupancy_rules
from . import assignment_exception as assignment_rules


SEARCH_NODE_LIMIT = 50_000
SEARCH_WORK_LIMIT = 1_000_000
_VACANCY_REASONS = frozenset({
    "no_eligible_person", "constraints_require_review", "search_limit",
    "assist_constraints_require_review", "operator_vacancy", "manual_assignment", "fixed_assignment", "rotation_assignment",
})


class DraftError(ValueError):
    """A draft request or saved snapshot violates its ordinary rules."""


class DraftLockError(DraftError):
    """An explicit seat lock conflicts with a proposed change or live inputs."""


@dataclass(frozen=True)
class DraftCell:
    key: SeatKey
    state: str
    prefect_id: str | None = None
    prefect_name: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class DutyCommitment:
    person_id: str
    duty_date: date
    mode: ScheduleMode
    assignment: occupancy_rules.OccupancyFact | None = None

    def payload(self):
        return [self.person_id, self.duty_date.isoformat(), self.mode.value] + ([self.assignment.payload()] if self.assignment else [])

    @classmethod
    def decode(cls, raw):
        if type(raw) is not list or len(raw) not in (3, 4):
            raise DraftError("Invalid duty commitment.")
        return cls(raw[0], date.fromisoformat(raw[1]), ScheduleMode(raw[2]),
                   occupancy_rules.OccupancyFact.decode(raw[3]) if len(raw) == 4 else None)

    @classmethod
    def from_occupied(cls, item):
        return cls(item.person_id, item.duty_date, item.mode, occupancy_rules.OccupancyFact(
            item.schedule_id.value, item.seat, item.person_id, item.mode, item.start_minute, item.end_minute))


@dataclass(frozen=True)
class RetainedWeekday:
    """Head-kept existing assignment, not recurring availability or attendance."""
    seat: SeatKey
    person_id: str
    schedule_id: str
    source_version: int
    decision_id: str

    def __post_init__(self):
        if (not isinstance(self.seat, SeatKey)
                or type(self.person_id) is not str or not 1 <= len(self.person_id) <= 64
                or type(self.schedule_id) is not str or re.fullmatch(r"ROSTER-[0-9a-f]{32}", self.schedule_id) is None
                or type(self.source_version) is not int or not 1 <= self.source_version <= 2**63 - 1
                or type(self.decision_id) is not str
                or re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", self.decision_id) is None):
            raise DraftError("Retained availability requires an exact assignment and recorded decision.")


@dataclass(frozen=True)
class GeneratedSelection:
    seat: SeatKey
    person_id: str
    name: str
    position: int | None
    candidate_count: int | None
    activity_totals: tuple[int, int] | None = None

    def __post_init__(self):
        if (not isinstance(self.seat, SeatKey)
                or type(self.person_id) is not str or not 1 <= len(self.person_id) <= 64
                or type(self.name) is not str or not is_chinese_display_name(self.name)):
            raise DraftError("Generation evidence requires an actual duty and the original member.")
        if (self.position, self.candidate_count) != (None, None) and (
                type(self.position) is not int or type(self.candidate_count) is not int
                or not 1 <= self.position <= self.candidate_count):
            raise DraftError("A ranked selection must bind the original candidate position and pool size.")
        if self.activity_totals is not None and (type(self.activity_totals) is not tuple
                or len(self.activity_totals) != 2 or any(type(value) is not int or value < 0 for value in self.activity_totals)):
            raise DraftError("Generation requires nonnegative activity minutes and counts.")

    def payload(self):
        return [_key(self.seat), self.person_id, self.name, self.position, self.candidate_count] + (
            [list(self.activity_totals)] if self.activity_totals is not None else [])

    @classmethod
    def from_payload(cls, item, read_key):
        if type(item) is not list or len(item) not in (5, 6):
            raise DraftError("Invalid generated selection fields.")
        return cls(read_key(item[0]), *item[1:5], tuple(item[5]) if len(item) == 6 else None)


@dataclass(frozen=True)
class RankedGeneration:
    complete: bool
    selections: tuple[GeneratedSelection, ...]

    def __post_init__(self):
        if (type(self.complete) is not bool or type(self.selections) is not tuple or not self.selections
                or any(type(item) is not GeneratedSelection or item.position is None for item in self.selections)):
            raise DraftError("Ranked generation evidence requires a saved result and exact selections.")
        keys = tuple(item.seat.value for item in self.selections)
        if len(set(keys)) != len(keys) or keys != tuple(sorted(keys)):
            raise DraftError("Generated selections must identify distinct duties in canonical order.")

    def payload(self):
        return {"complete": self.complete, "selections": [item.payload() for item in self.selections]}

    @classmethod
    def from_payload(cls, value, read_key):
        return cls(value["complete"], tuple(GeneratedSelection.from_payload(item, read_key) for item in value["selections"]))


@dataclass(frozen=True)
class SupervisorSelection:
    choice: GeneratedSelection
    basis: str

    def __post_init__(self):
        if (type(self.choice) is not GeneratedSelection or self.choice.seat.business is not BusinessId.ASSIST_IN_CHARGE
                or self.choice.activity_totals is not None or self.basis not in
               ("fixed_rule", "weekday", "flexible", "friday_rotation", "substitute", "daily_fixed", "daily_random")):
            raise DraftError("Supervisor generation evidence requires a supported assignment method.")

    def payload(self):
        return [self.choice.payload(), self.basis]

    @classmethod
    def from_payload(cls, entry, read_key):
        choice, basis = entry
        return cls(GeneratedSelection.from_payload(choice, read_key), basis)


@dataclass(frozen=True)
class WeeklyDraft:
    policy_ref: PolicyRevision
    schedule: CompiledSchedule
    people: tuple[Prefect, ...]
    exceptions: ScheduleExceptions
    leaves: tuple[tuple[str, date], ...]
    occupied: tuple[DutyCommitment, ...]
    assist_mode: AssistAssignmentMode
    history_multiplier: float
    previous_assist: tuple[tuple[SchoolDay, str], ...]
    cells: tuple[DraftCell, ...]
    locks: tuple[SeatKey, ...] = ()
    custom: CustomSchedule | None = None
    retained_weekdays: tuple[RetainedWeekday, ...] = ()
    weekday_consents: tuple[WeekdayConsent, ...] = ()
    occupancy_exceptions: tuple[occupancy_rules.OccupancyException, ...] = ()
    assignment_exceptions: tuple[assignment_rules.AssignmentException, ...] = ()
    assist_choices: tuple[AssistChoice, ...] = ()
    generation_seed: str | None = None
    output_style: str | None = None
    supervisor_history: tuple[tuple[str, int, int, date | None], ...] = ()
    effective_policies: tuple[tuple[date, PolicyRevision], ...] = ()
    ordinary_history: OrdinaryHistory | None = None
    ordinary_generation: RankedGeneration | None = None
    supervisor_generation: tuple[SupervisorSelection, ...] = ()
    operational_events: tuple[OperationalEvent, ...] = ()
    operational_calendar_versions: tuple[tuple[int, int], ...] = ()


def _compiled_policy_schedule(reference, monday, exceptions, custom, effective_policies, operational_events=()):
    if type(effective_policies) is not tuple:
        raise DraftError('Effective policies require a frozen date-policy tuple.')
    if custom is not None:
        validate_operational_events(custom.dates, operational_events)
        scoped, closed_services = operational_closures(reference.policy, custom.dates, operational_events, exceptions)
        if effective_policies:
            raise DraftError('A custom roster retains its own explicit rules; use an ordinary dated policy schedule here.')
        return compile_custom(reference.policy, custom, year_start=reference.year_start, exceptions=scoped,
                              closed_services=closed_services)
    if type(operational_events) is not tuple:
        raise DraftError('Calendar events require a frozen tuple.')
    if operational_events:
        days = tuple(monday + timedelta(days=index) for index in range(5))
        validate_operational_events(days, operational_events)
    if effective_policies:
        from .effective_policy import compile_frozen_week
        return compile_frozen_week(reference, effective_policies, monday, exceptions=exceptions, operational_events=operational_events)
    if operational_events:
        exceptions, closed_services = operational_closures(reference.policy, days, operational_events, exceptions)
        return compile_weekly(reference.policy, monday, exceptions=exceptions, closed_services=closed_services)
    return compile_weekly(reference.policy, monday, exceptions=exceptions)


def canonical_locks(keys):
    if type(keys) is not tuple or any(not isinstance(key, SeatKey) for key in keys) or len(set(keys)) != len(keys):
        raise DraftLockError("Locks require unique actual-date seats.")
    return tuple(sorted(keys, key=lambda key: key.value))


def validate_locks(draft):
    if canonical_locks(draft.locks) != draft.locks:
        raise DraftLockError("Locks require canonical seat order.")
    assigned = {cell.key for cell in draft.cells if cell.state == "assigned"}
    if any(key not in assigned for key in draft.locks):
        raise DraftLockError("A locked assignment was removed or closed. Unlock it explicitly before changing settings.")


def edit_locks(draft, changes, locks):
    # Omitted locks protect existing assignments. An explicit final lock set is
    # part of a version-bound batch (unlock -> replace -> relock, one save).
    # The page-owned editor still requires an explicit unlock before staging.
    selected = draft.locks if locks is None else canonical_locks(locks)
    original = {cell.key: cell.prefect_id for cell in draft.cells}
    if locks is None and any(key in changes and changes[key] != original[key] for key in draft.locks):
        raise DraftLockError("Unlock the selected assignment before replacing, moving or clearing it.")
    return selected


def locked_cells(draft):
    return tuple(cell for cell in draft.cells if cell.key in draft.locks)


def _preserved_generation(source, schedule, reference, effective_policies, cells):
    """Keep only exact approved assignments; never turn a proof into eligibility."""
    if source is None:
        return tuple(cells), {}, frozenset()
    if isinstance(source, WeeklyDraft):
        validate_draft(source)
    else:
        from .cp_draft import validate_cp_draft
        validate_cp_draft(source)
    if source.schedule.mode != schedule.mode:
        raise DraftError('Approved arrangements belong to the original schedule mode.')
    proofs = {name: getattr(source, name) for name in (
        'retained_weekdays', 'weekday_consents', 'occupancy_exceptions', 'assignment_exceptions') if hasattr(source, name)}
    keys = {item.seat for item in (*source.retained_weekdays, *getattr(source, 'weekday_consents', ()))}
    keys.update(item.anchor.seat for item in (*source.occupancy_exceptions, *source.assignment_exceptions))
    keys.update(item.other.seat for item in source.occupancy_exceptions
                if item.other.schedule_id == item.anchor.schedule_id)
    from roster_policy.configurable import rows_by_seat
    from .assist_seats import plan_policy
    before, after = rows_by_seat(source.schedule), rows_by_seat(schedule)
    required = {seat.key for row in schedule.rows for seat in row.seats if seat.state is SeatState.REQUIRED}
    policies = dict(effective_policies)
    canonical_locks(tuple(cell.key for cell in cells))
    combined = {cell.key: cell for cell in cells}
    for cell in source.cells:
        if cell.key not in keys:
            continue
        old, new = before[cell.key], after.get(cell.key)
        if (cell.state != 'assigned' or cell.key not in required or new is None
                or (old.room, old.service) != (new.room, new.service)):
            raise DraftError('An approved assignment cannot move to a different location, time or closed duty.')
        if cell.key.business is BusinessId.ASSIST_IN_CHARGE and cell.key.duty_date.weekday() == 4:
            old_policy = plan_policy(source, cell.key.duty_date)
            new_policy = policies.get(cell.key.duty_date, reference).policy
            def eligibility(policy):
                return frozenset(policy.supervisor_rotation.friday_order) if policy.supervisor_rotation else None
            if eligibility(old_policy) != eligibility(new_policy):
                raise DraftError('Review the approved Friday Supervisor arrangement before changing its eligible group.')
        if cell.key in combined and combined[cell.key].prefect_id != cell.prefect_id:
            raise DraftError('An approved assignment cannot be replaced by a different generation lock.')
        combined[cell.key] = cell
    return tuple(sorted(combined.values(), key=lambda cell: cell.key.value)), proofs, frozenset(keys)


def lock_seed(schedule, people, values):
    """Build a sparse, reviewable seed for validation before any search starts."""
    values = tuple(values)
    if any(not isinstance(cell, DraftCell) or cell.state != "assigned" for cell in values):
        raise DraftLockError("Only assigned seats can be locked.")
    locks = canonical_locks(tuple(cell.key for cell in values))
    seats = {seat.key: seat for row in schedule.rows for seat in row.seats}
    directory = {person.id: person for person in people}
    for cell in values:
        if cell.key not in seats or seats[cell.key].state is not SeatState.REQUIRED or cell.prefect_id not in directory:
            raise DraftLockError(f"Locked seat {cell.key.value} no longer has an active person or open seat. Review and unlock it first.")
    frozen = {cell.key: replace(cell, prefect_name=directory[cell.prefect_id].name) for cell in values}
    cells = tuple(frozen.get(seat.key, DraftCell(seat.key, "vacant", reason="operator_vacancy")
                  if seat.state is SeatState.REQUIRED else DraftCell(seat.key, seat.state.value))
                  for row in schedule.rows for seat in row.seats)
    return locks, cells


def _pairs(values, people, dates, label):
    pairs = tuple(values)
    ids = {person.id for person in people}
    if any(type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str
           or pair[0] not in ids or type(pair[1]) is not date or pair[1] not in dates for pair in pairs):
        raise DraftError(f"{label} must identify a known person and an actual schedule date.")
    if len(set(pairs)) != len(pairs):
        raise DraftError(f"{label} must not repeat.")
    return tuple(sorted(pairs))


def _people(values, *, weekly_rules=True):
    from .external_duties import validate_people
    values = tuple(values)
    validate_people(values)
    people = tuple(values)
    if not all(isinstance(person, Prefect) for person in people):
        raise DraftError("Eligibility requires Prefect values.")
    for person in people:
        if (type(person.id) is not str or not person.id or len(person.id) > 64
                or type(person.name) is not str or not is_chinese_display_name(person.name)
                or not isinstance(person.role, PrefectRole)
                or type(person.available_days) is not frozenset
                or any(not isinstance(day, SchoolDay) for day in person.available_days)
                or type(person.history_weight) not in (int, float)
                or not math.isfinite(person.history_weight) or person.history_weight < 0
                or type(person.history_duties) is not int or person.history_duties < 0
                or type(person.needs_mentoring) is not bool
                or any(type(value) is not str for value in (person.form, person.class_name, person.remarks, person.fixed_general_duty))):
            raise DraftError("A person has invalid eligibility or authoritative name data.")
        if weekly_rules and person.role is PrefectRole.ASSISTANT_HEAD and person.fixed_general_duty != "NONE":
            try:
                fixed = SchoolDay[person.fixed_general_duty]
            except KeyError as error:
                raise DraftError("Invalid fixed Assist weekday.") from error
            if fixed not in person.available_days:
                raise DraftError("Fixed Assist weekday must be available.")
    if len({person.id for person in people}) != len(people):
        raise DraftError("Duplicate person identity.")
    fixed = [person.fixed_general_duty for person in people
             if person.role is PrefectRole.ASSISTANT_HEAD and person.fixed_general_duty != "NONE"]
    if weekly_rules and len(set(fixed)) != len(fixed):
        raise DraftError("Multiple people claim the same fixed Assist weekday.")
    return tuple(sorted(people, key=lambda person: person.id))


def _commitments(values, people, dates, *, adjacent=False):
    commitments = tuple(values)
    if adjacent:
        dates = {date.fromordinal(day.toordinal()+offset) for day in dates for offset in (-1,0,1)
                 if 1 <= day.toordinal()+offset <= date.max.toordinal()}
    ids = {person.id for person in people}
    if any(not isinstance(item, DutyCommitment) or type(item.person_id) is not str
           or item.person_id not in ids or type(item.duty_date) is not date
           or item.duty_date not in dates or not isinstance(item.mode, ScheduleMode)
           for item in commitments):
        raise DraftError("Occupancy requires a known person, actual schedule date and explicit mode.")
    for item in commitments:
        fact = item.assignment
        if fact is not None and (not isinstance(fact, occupancy_rules.OccupancyFact)
                or (fact.person_id, fact.seat.duty_date, fact.mode) != (item.person_id, item.duty_date, item.mode)):
            raise DraftError("Occupancy must preserve its assignment identity and actual interval.")
    keys = [item.assignment.key if item.assignment else (item.person_id, item.duty_date) for item in commitments]
    if len(set(keys)) != len(keys):
        raise DraftError("Occupancy must not repeat an assignment or an unidentified person/date.")
    return tuple(sorted(commitments, key=lambda item: (item.person_id, item.duty_date, item.mode.value,
        item.assignment.key if item.assignment else ("", ""))))


def _excluded_dates(leaves, occupied, dates):
    # Ordinary no-consecutive duty is a hard rule, including other published
    # ordinary schedules. CP commitments only block their actual date.
    return set(leaves) | {
        (item.person_id, day) for item in occupied for day in dates
        if abs((day - item.duty_date).days) <= (1 if item.mode is ScheduleMode.WEEKLY else 0)
    }


def _eligible(person, key, excluded, *, schedule=None, retained=False, rotation=None, policy=None):
    from .effective_availability import available_for_seat, membership_allows_date
    return (seat_role_allowed(person, key, rotation, policy) and membership_allows_date(person, key.duty_date)
            and (retained or available_for_seat(person, key, schedule))
            and (person.id, key.duty_date) not in excluded)


def retained_assignments(draft):
    values = draft.retained_weekdays
    if (type(values) is not tuple or any(not isinstance(item, RetainedWeekday) for item in values)
            or tuple(sorted(values, key=lambda item: item.seat.value)) != values
            or len({item.seat for item in values}) != len(values)):
        raise DraftError("Retained assignments require unique canonical seats.")
    assigned = {(cell.key, cell.prefect_id) for cell in draft.cells if cell.state == "assigned"}
    keys = {(item.seat, item.person_id) for item in values}
    if not keys <= assigned:
        raise DraftError("A retained weekday cannot authorize a different or empty assignment.")
    return keys


def consented_assignments(draft):
    values = draft.weekday_consents
    if (type(values) is not tuple or any(not isinstance(item, WeekdayConsent) for item in values)
            or tuple(sorted(values, key=lambda item: item.seat.value)) != values
            or len({item.seat for item in values}) != len(values)):
        raise DraftError("Weekday consents require unique canonical seats.")
    assigned = {(cell.key, cell.prefect_id) for cell in draft.cells if cell.state == "assigned"}
    from roster_policy.configurable import rows_by_seat
    rows = rows_by_seat(draft.schedule)
    for item in values:
        row = rows.get(item.seat)
        if ((item.seat, item.person_id) not in assigned or row is None
                or (row.service.start, row.service.end, row.room) != (item.service_start, item.service_end, item.room)):
            raise DraftError("Weekday consent cannot authorize a changed duty, person, room or service window.")
    return {(item.seat, item.person_id) for item in values}


def custom_leaves(custom, people, leaves):
    if custom is None:
        return leaves
    active = {person.id for person in people}
    return tuple(sorted(set(leaves) | {pair for pair in custom.unavailability if pair[0] in active}))


def validate_custom_unavailability(draft):
    if custom_leaves(draft.custom, draft.people, draft.leaves) != draft.leaves:
        raise DraftError("Custom unavailability cannot be dropped from the reviewed inputs.")


def validate_draft(draft: WeeklyDraft, *, live_limits=False) -> None:
    if not isinstance(draft, WeeklyDraft) or not isinstance(draft.policy_ref, PolicyRevision):
        raise DraftError("An ordinary draft requires an immutable policy reference.")
    if draft.output_style not in (None, "sing_yin_regular_weekly_v1") or (draft.output_style is not None and draft.custom is not None):
        raise DraftError("Unsupported frozen weekly output style.")
    expected_schedule = _compiled_policy_schedule(draft.policy_ref, draft.schedule.dates[0],
        draft.exceptions, draft.custom, draft.effective_policies, draft.operational_events)
    validate_calendar_versions(draft.schedule.dates, draft.operational_calendar_versions)
    if draft.schedule != expected_schedule:
        raise DraftError("The saved rows, dates or minutes differ from the frozen rules.")
    validate_custom_unavailability(draft)
    try:
        validate_choices(draft)
    except ValueError as error:
        raise DraftError(str(error)) from error
    policy = draft.policy_ref.policy
    rotation = plan_rotation(draft)
    try:
        validate_supervisor_history(rotation, draft.supervisor_history, draft.schedule.dates[-1])
        overrides = {item.seat for item in draft.assist_choices}
        required_assist = [seat.key for row in draft.schedule.rows
            if row.business is BusinessId.ASSIST_IN_CHARGE for seat in row.seats
            if seat.state is SeatState.REQUIRED and seat.key not in overrides]
        if draft.effective_policies:
            for day, reference in draft.effective_policies:
                if reference.policy.supervisor_rotation is None:
                    configured_owners(reference.policy.businesses[0], [key for key in required_assist if key.duty_date == day])
        elif rotation is None:
            configured_owners(assist_settings_for(policy, draft.custom), required_assist)
    except ValueError as error:
        raise DraftError(str(error)) from error
    has_rotation = any(reference.policy.supervisor_rotation is not None for _, reference in draft.effective_policies) if draft.effective_policies else rotation is not None
    if _people(draft.people, weekly_rules=not has_rotation) != draft.people:
        raise DraftError("Eligibility snapshots require canonical person order.")
    if not isinstance(draft.assist_mode, AssistAssignmentMode):
        raise DraftError("An explicit supported Assist mode is required.")
    if type(draft.history_multiplier) not in (int, float):
        raise DraftError("History multiplier must be numeric, not boolean.")
    _normalized_history_priority_multiplier(draft.history_multiplier)
    if (_pairs(draft.leaves, draft.people, draft.schedule.dates, "Leave") != draft.leaves
            or _commitments(draft.occupied, draft.people, draft.schedule.dates, adjacent=draft.custom is not None) != draft.occupied):
        raise DraftError("Date constraints require canonical order.")
    if (type(draft.previous_assist) is not tuple
            or any(type(item) is not tuple or len(item) != 2 or not isinstance(item[0], SchoolDay)
                   or type(item[1]) is not str or not item[1] for item in draft.previous_assist)
            or len({item[0] for item in draft.previous_assist}) != len(draft.previous_assist)
            or tuple(sorted(draft.previous_assist)) != draft.previous_assist):
        raise DraftError("Previous Assist assignments require unique canonical weekdays.")
    expected = tuple(seat for row in draft.schedule.rows for seat in row.seats)
    if type(draft.cells) is not tuple or len(expected) != len(draft.cells):
        raise DraftError("The draft must preserve every display cell.")
    if draft.ordinary_generation is not None:
        ordinary = {seat.key for seat in expected if seat.key.business is not BusinessId.ASSIST_IN_CHARGE}
        if (type(draft.ordinary_generation) is not RankedGeneration or any(
                item.seat not in ordinary or item.activity_totals is not None for item in draft.ordinary_generation.selections)):
            raise DraftError("Generation evidence must refer to this roster's duties.")
    if type(draft.supervisor_generation) is not tuple or any(type(entry) is not SupervisorSelection for entry in draft.supervisor_generation):
        raise DraftError("Supervisor evidence requires frozen selections.")
    if draft.supervisor_generation:
        supervisor = {seat.key for seat in expected if seat.key.business is BusinessId.ASSIST_IN_CHARGE}
        ordered = tuple(entry.choice.seat.value for entry in draft.supervisor_generation)
        if (ordered != tuple(sorted(set(ordered))) or any(entry.choice.seat not in supervisor for entry in draft.supervisor_generation)):
            raise DraftError("Supervisor evidence must identify distinct duties in this roster in canonical order.")
    validate_locks(draft)
    retained = retained_assignments(draft) | consented_assignments(draft)
    assignment_rules.validate(draft)
    people = {person.id: person for person in draft.people}
    excluded = set(draft.leaves)
    for cell, seat in zip(draft.cells, expected, strict=True):
        if not isinstance(cell, DraftCell) or cell.key != seat.key:
            raise DraftError("Draft cells must match the ordered actual-date seats.")
        if seat.state is not SeatState.REQUIRED:
            if cell != DraftCell(seat.key, seat.state.value):
                raise DraftError("Closed/unavailable seats cannot contain assignments or personal data.")
        elif cell.state == "vacant":
            if cell.prefect_id is not None or cell.prefect_name is not None or cell.reason not in _VACANCY_REASONS:
                raise DraftError("Vacant cells require an explicit supported reason and no person.")
        elif cell.state == "assigned":
            person = people.get(cell.prefect_id)
            from .effective_availability import membership_allows_date
            if (person is None or cell.prefect_name != person.name or cell.reason is not None
                    or not membership_allows_date(person, cell.key.duty_date, continuing=True)
                    or set(assignment_rules.violations(draft, cell, person, excluded,
                        retained_availability=(cell.key, person.id) in retained, continuing=True)) - assignment_rules.allowed(draft, cell)):
                raise DraftError("The selected person is not eligible for this seat.")
        else:
            raise DraftError("An open seat must be assigned or explicitly vacant.")
    try:
        occupancy_rules.check_plan(draft)
        from .ordinary_allocation import validate_allocation
        validate_allocation(draft, frozen=not live_limits)
    except ValueError as error:
        raise DraftError(str(error)) from error


def _minimum_regular_gaps(base, allocation, locked):
    """A lower bound, never a promise that all remaining seats can be filled."""
    possible = defaultdict(set)
    limits = defaultdict(int)
    for key, candidates in base.items():
        day = key.duty_date
        monday = day - timedelta(days=day.weekday())
        sunday = monday + timedelta(days=6)
        for person in candidates:
            limit = 4  # at most four non-consecutive dates in a week
            if allocation is not None:
                for _, left, start, end in allocation.remaining_limits(key, person.id, locked):
                    # A partial window cannot bound the whole week, e.g. 31 Aug / 1 Sep.
                    if start <= monday and sunday <= end:
                        limit = min(limit, left)
            if limit <= 0:
                continue
            scope = monday, person.id
            possible[scope].add(day.weekday())
            # A midweek rule change or an exact non-service exemption can loosen the bound.
            limits[scope] = max(limits[scope], limit)
    capacity = 0
    for scope, weekdays in possible.items():
        previous, count = -2, 0
        for day in sorted(weekdays):
            if day > previous + 1:
                count += 1
                previous = day
        capacity += min(count, limits[scope])
    return max(0, len(base) - capacity)


def _solve_regular(keys, people, excluded, multiplier, *, locked=None, preference=None, eligible=_eligible, tie_break=None, rotation=None, rotation_for_date=None, policy_for_date=None, allocation=None, fixed_people=None, selected_ranks=None):
    """Keep rank order on ties. Seek fewer vacancies within one search budget."""
    locked = locked or {}
    fixed_people = fixed_people or {}
    fixed_ranks = {key: {person: index for index, person in enumerate(choices)} for key, choices in fixed_people.items()}
    keys = tuple(keys)
    order = dict.fromkeys((*_WEIGHTS, *(key.business for key in keys)))
    order = {business: index for index, business in enumerate(order)}
    keys = [key for key in keys if key not in locked]
    # Qualification and external intervals can differ by business and date.
    # Capacity rows of the same business still share their qualified pool.
    pools = {}
    for key in keys:
        scope = (key.duty_date, key.business, fixed_people.get(key))
        if scope not in pools:
            rotation_order = allocation.rotation(key) if allocation is not None else None
            group = frozenset(rotation_order[1]) if rotation_order is not None else None
            pools[scope] = tuple(person for person in people if (scope[2] is None or person.id in fixed_ranks[key])
                                 and (group is None or person.id in group)
                                 and eligible(person, key, excluded))
    base = {key: pools[key.duty_date, key.business, fixed_people.get(key)] for key in keys}
    chosen = {}
    days = defaultdict(dict)
    load = defaultdict(float)
    nodes = 0
    exhausted = False
    failed = set()
    work = 0
    weights = {key: ordinary_duty_weight(key.business, policy_for_date(key.duty_date) if policy_for_date else None)
               for key in (*keys, *locked)}

    class SearchBudgetReached(Exception):
        pass

    def available(key, person):
        return all(abs((day - key.duty_date).days) > 1
            or supervisor_thursday_friday(rotation, previous, key, person.id, rotation_for_date=rotation_for_date)
            for day, previous in days[person.id].items()) and (
                allocation is None or not allocation.adding_violations(key, person, chosen))

    def charge(key):
        nonlocal work
        work += len(base[key])
        if work > SEARCH_WORK_LIMIT:
            raise SearchBudgetReached

    def options(key):
        configured = allocation is not None and key.business is not BusinessId.ASSIST_IN_CHARGE and allocation.has_ranking(key)
        def rank(person):
            if key in fixed_ranks:
                return (fixed_ranks[key][person.id],)
            if configured:
                return allocation.rank(key, person, chosen)
            result = _candidate_score(person, load, multiplier)
            if tie_break is not None:
                result = (*result[:-1], tie_break(key, person), person.name)
            return (*(preference(key, person, load) if preference else ()), *result, person.id)
        return sorted((person for person in base[key] if available(key, person)), key=rank)

    def choose(key, person):
        chosen[key] = person
        days[person.id][key.duty_date] = key
        # A correction changes the score, not the retained duty or its date.
        added = weights[key] if allocation is None or allocation.counts(key, person.id) else 0
        load[person.id] += added
        return added

    for key, person in locked.items():
        choose(key, person)
    # Resolve viable primary bindings before optional backups can claim them.
    # Full-roster search may still backtrack when assignments compete.
    primary_ready = {key for key in keys if key in fixed_people and any(
        person.id == fixed_people[key][0] and available(key, person)
        for person in base[key])}
    keys.sort(key=lambda key: (key not in primary_ready, key not in fixed_people,
                               key.duty_date, order[key.business], key.seat_index))

    # If the first-ranked choices fill every seat, they are already the first
    # solution the ordered search would return. Keep this baseline on exhaustion.
    seed_ranks = {}
    for key in keys:
        candidates = options(key)
        if candidates:
            choose(key, candidates[0])
            seed_ranks[key] = (1, len(candidates))
    vacancies = len(keys) - len(seed_ranks)
    if not vacancies:
        if selected_ranks is not None:
            selected_ranks.update(seed_ranks)
        return chosen, {}
    seed = chosen.copy()
    chosen.clear()
    days.clear()
    load.clear()
    for key, person in locked.items():
        choose(key, person)

    def enough_people(index, gaps):
        # One person can take at most one seat that day. Ranking the entire
        # future week at each branch is both costly and premature.
        pending = defaultdict(list)
        for key in keys[index:]:
            pending[key.duty_date].append(key)
        for daily in pending.values():
            seen = set()
            pools_checked = set()
            for key in daily:
                scope = (key.business, fixed_people.get(key))
                if scope in pools_checked and not (allocation and allocation.nonservice):
                    continue
                pools_checked.add(scope)
                charge(key)
                for person in base[key]:
                    if person.id not in seen and available(key, person):
                        seen.add(person.id)
                        if len(seen) == len(daily):
                            break
                if len(seen) == len(daily):
                    break
            gaps -= len(daily) - len(seen)
            if gaps < 0:
                return False
        return True

    def solve(index, gaps):
        nonlocal nodes
        nodes += 1
        if nodes > SEARCH_NODE_LIMIT:
            raise SearchBudgetReached
        if index == len(keys):
            return True
        # Different services on the same day can carry different limits.
        state = (index, gaps, frozenset((key, person.id) for key, person in chosen.items()))
        if state in failed:
            return False
        if not enough_people(index, gaps):
            failed.add(state)
            return False
        key = keys[index]
        charge(key)
        candidates = options(key)
        for position, person in enumerate(candidates, 1):
            if partial and key in fixed_people and seed.get(key) != person:
                continue
            added = choose(key, person)
            if solve(index + 1, gaps):
                if selected_ranks is not None:
                    selected_ranks[key] = (position, len(candidates))
                return True
            del chosen[key]
            del days[person.id][key.duty_date]
            load[person.id] -= added
        if gaps and not (key in fixed_people and key in seed) and solve(index + 1, gaps - 1):
            return True
        failed.add(state)
        return False

    # Try full coverage first, then only strictly better partial schedules.
    # Supervisor policy has a separate fallback. For ordinary duties even a
    # fully flexible member cannot work on consecutive days.
    supervisors = any(key.business is BusinessId.ASSIST_IN_CHARGE for key in keys)
    minimum = 0 if supervisors else _minimum_regular_gaps(base, allocation, locked)
    improved = False
    try:
        for gaps in range(minimum, 1 if supervisors else vacancies):
            partial = gaps > 0
            if solve(0, gaps):
                improved = True
                break
    except SearchBudgetReached:
        exhausted = True
    if not improved:
        chosen = seed
        if selected_ranks is not None:
            selected_ranks.update(seed_ranks)
    reasons = {key: ("fixed_assignment" if key in fixed_people else "no_eligible_person" if not base[key]
                     else "search_limit" if exhausted else "constraints_require_review")
               for key in keys if key not in chosen}
    if allocation is not None:
        reasons.update((key, "rotation_assignment") for key in reasons if allocation.rotation(key) is not None)
    return chosen, reasons


def generate_draft(
    policy_ref: PolicyRevision, monday: date, people: tuple[Prefect, ...], *,
    exceptions: ScheduleExceptions = ScheduleExceptions(), leaves=(), occupied=(),
    assist_mode: AssistAssignmentMode = AssistAssignmentMode.LEGACY_FIXED_WEEKDAY,
    history_multiplier: float = 1.0, previous_assist: Mapping[SchoolDay, str] | None = None,
    locked_cells=(),
    custom: CustomSchedule | None = None,
    assist_choices: tuple[AssistChoice, ...] = (), generation_seed: str | None = None,
    supervisor_history=(), effective_policies=(), preserved_plan: WeeklyDraft | None = None, ordinary_history=None,
    operational_events=(), operational_calendar_versions=(),
) -> WeeklyDraft:
    if not isinstance(policy_ref, PolicyRevision):
        raise DraftError("Select an explicit school-year policy revision.")
    schedule = _compiled_policy_schedule(policy_ref, monday, exceptions, custom, effective_policies, operational_events)
    policies = dict(effective_policies)
    def policy_for_date(day):
        return policies[day].policy if policies else policy_ref.policy
    def rotation_for_date(day):
        return policy_for_date(day).supervisor_rotation if custom is None else None
    from .ordinary_allocation import AllocationContext
    allocation = (AllocationContext(ordinary_history, policy_ref.year_start, policy_for_date, history_multiplier)
                  if uses_dated_history(schedule.dates, policy_for_date, ordinary_history) else None)
    if allocation is None:
        ordinary_history = None
    rotation = rotation_for_date(schedule.dates[-1])
    try:
        assist_choices = canonical_choices(assist_choices)
        validate_supervisor_history(rotation, supervisor_history, schedule.dates[-1])
    except ValueError as error:
        raise DraftError(str(error)) from error
    people = _people(people, weekly_rules=not any(rotation_for_date(day) is not None for day in schedule.dates))
    leaves = _pairs(leaves, people, schedule.dates, "Leave")
    leaves = custom_leaves(custom, people, leaves)
    occupied = _commitments(occupied, people, schedule.dates, adjacent=custom is not None)
    if type(history_multiplier) not in (int, float):
        raise DraftError("History multiplier must be numeric, not boolean.")
    multiplier = _normalized_history_priority_multiplier(history_multiplier)
    if not isinstance(assist_mode, AssistAssignmentMode):
        raise DraftError("Select a supported Assist mode.")
    previous = tuple(sorted((previous_assist or {}).items()))
    locked_cells = tuple(locked_cells)
    fixed_cells, preserved_proofs, preserved_keys = _preserved_generation(preserved_plan, schedule, policy_ref, effective_policies, locked_cells)
    locks, seed = lock_seed(schedule, people, fixed_cells)
    requested_locks = {cell.key for cell in locked_cells}
    user_locks = tuple(key for key in locks if key in requested_locks)
    if locks:
        try:
            validate_draft(WeeklyDraft(policy_ref, schedule, people, exceptions, leaves, occupied,
                assist_mode, multiplier, previous, seed, locks, custom,
                assist_choices=assist_choices, generation_seed=generation_seed, supervisor_history=supervisor_history,
                effective_policies=effective_policies, ordinary_history=ordinary_history,
                operational_events=operational_events, operational_calendar_versions=operational_calendar_versions,
                **preserved_proofs), live_limits=True)
        except DraftError as error:
            raise DraftLockError("Locked assignments conflict with current eligibility, leave or occupancy. Review them before regenerating.") from error
    by_id = {person.id: person for person in people}
    fixed = {cell.key: by_id[cell.prefect_id] for cell in seed if cell.key in locks}
    required = [seat.key for row in schedule.rows for seat in row.seats if seat.state is SeatState.REQUIRED]
    manual = {key for key in required if policy_for_date(key.duty_date).requires_manual_assignment(
        key.business, key.duty_date.weekday())}
    excluded = _excluded_dates(leaves, occupied, schedule.dates)
    # Named qualification can overlap Supervisor and other services. Reserve
    # every fixed duty across those pools, including exact approved exceptions.
    reserved = {(fixed[approved].id, candidate) for approved in fixed for candidate in required
                if candidate != approved and abs((candidate.duty_date-approved.duty_date).days) <= 1
                and not supervisor_thursday_friday(rotation, approved, candidate, fixed[approved].id,
                                                   rotation_for_date=rotation_for_date)}
    from .external_duties import conflicts
    from functools import partial
    def eligible(person, key, excluded):
        if key in preserved_keys and fixed[key].id == person.id:
            return True  # This exact seed already passed all bound-proof validators.
        return ((person.id, key) not in reserved
                and _eligible(person, key, excluded, schedule=schedule, rotation=rotation_for_date(key.duty_date), policy=policy_for_date(key.duty_date))
                and not conflicts(person, key, schedule))
    solve = partial(_solve_regular, eligible=eligible, policy_for_date=policy_for_date,
                    **({'rotation_for_date': rotation_for_date} if policies else {}))
    assignments, reasons = {}, {}
    assist_keys = [key for key in required if key.business is BusinessId.ASSIST_IN_CHARGE]
    # Exact approved Assist pairs can be deliberately consecutive. Keep those
    # prevalidated assignments; the existing solver chooses only other dates.
    assignments.update({key: fixed[key] for key in assist_keys if key in preserved_keys})
    assist_keys = [key for key in assist_keys if key not in preserved_keys]
    assist_settings = assist_settings_for(policy_ref.policy, custom)
    selections = active_choices(assist_choices, assist_keys)
    if any(choice.mode == "random" and rotation_for_date(key.duty_date) is not None for key, choice in selections.items()):
        raise DraftError("Mixed Supervisor scheduling already chooses substitutes and rotates Friday. Clear Random choices to regenerate.")
    explicit_fixed = {}
    for key, choice in selections.items():
        if choice.mode != "fixed":
            continue
        person = by_id.get(choice.person_id)
        if person is None or not eligible(person, key, excluded):
            raise DraftError(f"Fixed Assist choice is not currently eligible for {key.value}. Choose a valid replacement or change mode.")
        if key in fixed and fixed[key].id != person.id:
            raise DraftLockError(f"Fixed Assist choice disagrees with the lock at {key.value}.")
        explicit_fixed[key] = person
    for key, person in explicit_fixed.items():
        if any(other.id == person.id and other_key != key and abs((other_key.duty_date-key.duty_date).days) <= 1
               and not supervisor_thursday_friday(rotation, other_key, key, person.id, rotation_for_date=rotation_for_date)
               for other_key, other in (fixed | explicit_fixed).items()):
            raise DraftError("Fixed Assist choices conflict with a same-day or adjacent-day assignment.")
    fixed.update(explicit_fixed)
    supervisor_ranks = {}
    if policies:
        try:
            chosen, missing = solve_effective_assist(policy_for_date, lambda day: supervisor_history if day.weekday() == 4 else (),
                assist_keys, people, excluded, multiplier, assist_mode, fixed, solve, eligible,
                choices=selections, generation_seed=generation_seed, previous_assist=dict(previous),
                selected_ranks=supervisor_ranks)
        except ValueError as error:
            raise DraftError(str(error)) from error
        if missing and explicit_fixed:
            raise DraftError("Fixed Assist choices cannot form a feasible complete Assist schedule.")
        chosen = {key: person for key, person in chosen.items() if key.business is BusinessId.ASSIST_IN_CHARGE}
        assignments.update(chosen)
        reasons.update(missing)
        excluded = excluded | {(person.id, day) for key, person in chosen.items() for day in schedule.dates
                               if abs((day - key.duty_date).days) <= 1}
        assist_keys = []
    elif rotation is not None:
        chosen, missing = solve_supervisor_rotation(assist_settings, rotation, supervisor_history, assist_keys,
            people, excluded, multiplier, fixed, solve, eligible, selected_ranks=supervisor_ranks)
        assignments.update(chosen)
        reasons.update(missing)
        # A Friday Supervisor can also belong to the ordinary prefect pool.
        # Reserve that assignment before calculating the ordinary study seats.
        excluded = excluded | {(person.id, day) for key, person in chosen.items() for day in schedule.dates
                               if abs((day - key.duty_date).days) <= 1}
        assist_keys = []
    elif assist_settings.capacity > 1 or assist_settings.assist_owners:
        try:
            chosen, missing = solve_assist_seats(assist_settings, assist_keys, people, excluded, multiplier, assist_mode,
                {key: person for key, person in fixed.items() if key.business is BusinessId.ASSIST_IN_CHARGE},
                solve, eligible, choices=selections, generation_seed=generation_seed, selected_ranks=supervisor_ranks)
        except ValueError as error:
            raise DraftError(str(error)) from error
        if missing and explicit_fixed:
            raise DraftError("Fixed Assist choices cannot form a feasible complete Assist schedule.")
        assignments.update(chosen)
        reasons.update(missing)
        assist_keys = []
    assist_weeks = defaultdict(list)
    for key in assist_keys:
        assist_weeks[key.duty_date-timedelta(days=key.duty_date.weekday())].append(key)
    prior = dict(previous)
    for week, keys in sorted(assist_weeks.items()):
        leave_days = defaultdict(set)
        from .effective_availability import available_for_seat
        # Keep permanent ownership stable, but apply the actual week's dated
        # restrictions to the legacy solver's exclusion input. Do not flatten
        # different Custom weeks into one recurring weekday mask.
        for person in people:
            for key in keys:
                if not available_for_seat(person, key, schedule) or conflicts(person, key, schedule) or (person.id, key) in reserved:
                    leave_days[person.id].add(SchoolDay(key.duty_date.weekday()))
        for identity, duty_date in excluded:
            if week <= duty_date <= week+timedelta(days=4):
                leave_days[identity].add(SchoolDay(duty_date.weekday()))
        fixed_week = {SchoolDay(key.duty_date.weekday()):fixed[key] for key in keys if key in fixed}
        try:
            selected = _assist_schedule(list(people),mode=assist_mode,leave_days=leave_days,
                history_priority_multiplier=multiplier,rotation_key=week.isoformat(),
                previous_assist_assignments=prior,scheduled_days=tuple(SchoolDay(key.duty_date.weekday()) for key in keys),
                locked=fixed_week, allow_unstaffed=not any(key in explicit_fixed for key in keys),
                override_days=frozenset(SchoolDay(key.duty_date.weekday()) for key in keys if key in selections),
                choice_seed=generation_seed,
                candidate_prefects=[replace(person, available_days=frozenset(
                    SchoolDay(key.duty_date.weekday()) for key in keys if available_for_seat(person, key, schedule) and not conflicts(person, key, schedule)
                    and (person.id, key) not in reserved))
                    for person in people])
        except RosterGenerationError as error:
            if any(key in explicit_fixed for key in keys):
                raise DraftError("Fixed Assist choices cannot form a feasible complete Assist schedule.") from error
            selected = fixed_week
        for key in keys:
            person = selected.get(SchoolDay(key.duty_date.weekday()))
            if person is not None:
                assignments[key] = person
            else:
                reasons[key] = ("assist_constraints_require_review" if any(eligible(p,key,excluded) for p in people)
                                else "no_eligible_person")
        prior = {day:person.id for day,person in selected.items()}
    supervisor_evidence = []
    for key, person in sorted(assignments.items(), key=lambda item: item[0].value):
        if key in requested_locks or key in preserved_keys:
            continue
        weekday = key.duty_date.weekday()
        settings = policy_for_date(key.duty_date).businesses[0] if policies else assist_settings
        owner = next((identity for day, index, identity in settings.assist_owners
                      if (day, index) == (weekday, key.seat_index)), None)
        active_rotation = rotation_for_date(key.duty_date)
        if key in selections:
            basis = 'daily_fixed' if key in explicit_fixed else 'daily_random'
        elif active_rotation is not None and weekday == 4:
            basis = 'friday_rotation'
        elif owner is not None and (active_rotation is not None or assist_mode is AssistAssignmentMode.LEGACY_FIXED_WEEKDAY):
            basis = 'fixed_rule' if person.id == owner else 'substitute'
        else:
            basis = 'weekday' if assist_mode is AssistAssignmentMode.LEGACY_FIXED_WEEKDAY else 'flexible'
        supervisor_evidence.append(SupervisorSelection(
            GeneratedSelection(key, person.id, person.name, *supervisor_ranks.get(key, (None, None))), basis))
    # Supervisor choices precede ordinary services. Carry their occupancy and
    # workload into the same search when configured qualification pools overlap.
    selected_ranks = {}
    regular, regular_reasons = solve([key for key in required
        if key.business is not BusinessId.ASSIST_IN_CHARGE and key not in manual],
        people, excluded, multiplier,
        locked={**assignments, **{key: person for key, person in fixed.items() if key.business is not BusinessId.ASSIST_IN_CHARGE}},
        fixed_people={key: choices for key in required if key.business is not BusinessId.ASSIST_IN_CHARGE
                      and (choices := policy_for_date(key.duty_date).fixed_candidates(key))},
        allocation=allocation, selected_ranks=selected_ranks)
    assignments.update(regular)
    reasons.update(dict.fromkeys(manual, "manual_assignment"))
    reasons.update(regular_reasons)
    cells = []
    for row in schedule.rows:
        for seat in row.seats:
            person = assignments.get(seat.key)
            cells.append(DraftCell(seat.key, seat.state.value) if seat.state is not SeatState.REQUIRED else
                         DraftCell(seat.key, "assigned", person.id, person.name) if person else
                         DraftCell(seat.key, "vacant", reason=reasons[seat.key]))
    recorded = tuple(GeneratedSelection(key, regular[key].id, regular[key].name, *selected_ranks[key])
                     for key in sorted(selected_ranks, key=lambda key: key.value))
    evidence = RankedGeneration(not regular_reasons, recorded) if recorded else None
    result = WeeklyDraft(policy_ref, schedule, people, exceptions, leaves, occupied, assist_mode,
                         multiplier, previous, tuple(cells), user_locks, custom,
                         assist_choices=assist_choices, generation_seed=generation_seed, supervisor_history=supervisor_history,
                         effective_policies=effective_policies, ordinary_history=ordinary_history,
                         ordinary_generation=evidence, supervisor_generation=tuple(supervisor_evidence),
                         operational_events=operational_events, operational_calendar_versions=operational_calendar_versions,
                         **preserved_proofs)
    validate_draft(result, live_limits=True)
    return result


def edit_draft(draft: WeeklyDraft, changes: Mapping[SeatKey, str | None], *,
               people: tuple[Prefect, ...] | None = None, leaves=None, occupied=None, locks=None, weekday_consents=(), occupancy_exceptions=(), assignment_exceptions=(), ordinary_history=None) -> WeeklyDraft:
    validate_draft(draft)
    if not isinstance(changes, Mapping) or any(key not in {cell.key for cell in draft.cells} for key in changes):
        raise DraftError("Every edit must identify an existing actual-date seat.")
    if (type(weekday_consents) is not tuple or any(not isinstance(item, WeekdayConsent) for item in weekday_consents)
            or len({item.seat for item in weekday_consents}) != len(weekday_consents)
            or any(item.seat not in changes or changes[item.seat] != item.person_id for item in weekday_consents)):
        raise DraftError("New weekday consent must bind an explicitly changed receiving assignment.")
    selected_locks = edit_locks(draft, changes, locks)
    has_rotation = any(plan_rotation(draft, day) is not None for day in draft.schedule.dates)
    live_people = draft.people if people is None else _people(people, weekly_rules=not has_rotation)
    people_by_id = {person.id: person for person in live_people}
    cells = []
    for cell in draft.cells:
        if cell.key in changes:
            identity = changes[cell.key]
            if identity is None:
                day = cell.key.duty_date
                manual = plan_policy(draft, day).requires_manual_assignment(cell.key.business, day.weekday())
                cell = DraftCell(cell.key, "vacant", reason="manual_assignment" if manual else "operator_vacancy")
            else:
                if type(identity) is not str or identity not in people_by_id:
                    raise DraftError("Select a known eligible person or explicitly choose vacancy.")
                from .effective_availability import blocks_new_assignment
                if (identity != cell.prefect_id and
                        blocks_new_assignment(people_by_id[identity], cell.key.duty_date)):
                    raise DraftError("This person is not eligible for a new assignment.")
                cell = DraftCell(cell.key, "assigned", identity, people_by_id[identity].name)
        elif cell.state == "assigned" and cell.prefect_id in people_by_id:
            cell = replace(cell, prefect_name=people_by_id[cell.prefect_id].name)
        cells.append(cell)
    assigned = {(cell.key, cell.prefect_id) for cell in cells if cell.state == "assigned"}
    consents = {item.seat: item for item in draft.weekday_consents if (item.seat, item.person_id) in assigned}
    for item in weekday_consents:
        if item.seat in consents and consents[item.seat] != item:
            raise DraftError("Existing consent cannot be silently replaced.")
        consents[item.seat] = item
    history = draft.ordinary_history if ordinary_history is None else ordinary_history
    if not uses_dated_history(draft.schedule.dates, lambda day: plan_policy(draft, day), history):
        history = None
    result = replace(draft, cells=tuple(cells), people=live_people, locks=selected_locks,
                     ordinary_history=history,
                     assist_choices=supersede_choices(draft.assist_choices, changes),
                     occupancy_exceptions=occupancy_rules.retained(draft, cells, occupancy_exceptions),
                     assignment_exceptions=assignment_rules.retained(draft, cells, assignment_exceptions, people=live_people),
                     weekday_consents=tuple(sorted(consents.values(), key=lambda item: item.seat.value)),
                     retained_weekdays=tuple(item for item in draft.retained_weekdays
                         if (item.seat, item.person_id) in assigned),
                     leaves=draft.leaves if leaves is None else _pairs(leaves, live_people, draft.schedule.dates, "Leave"),
                     occupied=draft.occupied if occupied is None else _commitments(occupied, live_people, draft.schedule.dates, adjacent=draft.custom is not None))
    validate_draft(result, live_limits=True)
    return result


def exception_layout(draft: WeeklyDraft, exceptions: ScheduleExceptions) -> WeeklyDraft:
    """Change explicit closures without regenerating unrelated assignments.

    Reopened seats are vacant: an old assignment must not silently return after
    its availability or approval changed. Publication still requires review.
    """
    validate_draft(draft)
    schedule = _compiled_policy_schedule(draft.policy_ref, draft.schedule.dates[0],
        exceptions, draft.custom, draft.effective_policies, draft.operational_events)
    previous = {cell.key: cell for cell in draft.cells}
    cells = []
    for row in schedule.rows:
        for seat in row.seats:
            old = previous[seat.key]
            cells.append(DraftCell(seat.key, seat.state.value) if seat.state is not SeatState.REQUIRED
                else old if old.state in {"assigned", "vacant"}
                else DraftCell(seat.key, "vacant", reason="operator_vacancy"))
    return replace(draft, schedule=schedule, exceptions=exceptions, cells=tuple(cells))


def revise_exceptions(draft: WeeklyDraft, exceptions: ScheduleExceptions, *, people=None, leaves=None,
                      occupied=None, ordinary_history=None, changes=None, locks=None) -> WeeklyDraft:
    """Check the complete edit against live inputs, including any replacement seats."""
    revised = exception_layout(draft, exceptions)
    return edit_draft(revised, {} if changes is None else changes, people=people, leaves=leaves,
                      occupied=occupied, ordinary_history=ordinary_history, locks=locks)


def draft_candidates(draft: WeeklyDraft, seat: SeatKey, *, people=None, leaves=None, occupied=None, ordinary_history=None):
    """Rank one seat's eligible choices without regenerating a complete roster."""
    from .candidate_review import review_candidates
    return review_candidates(draft, seat, people=people, leaves=leaves, occupied=occupied, ordinary_history=ordinary_history).eligible


def accepted_assist_ownership(draft: WeeklyDraft) -> tuple[WeeklyDraft, dict[str, str]]:
    """Return first accepted fixed weekdays for the caller's atomic commit.

    This reuses the existing leave-independent owner calculation. A temporary
    substitute never becomes a fixed owner. Unresolved Assist drafts cannot
    initialize ownership, and no existing explicit weekday is overwritten.
    """
    validate_draft(draft)
    if (draft.effective_policies or draft.assist_choices or draft.policy_ref.policy.supervisor_rotation is not None
            or draft.policy_ref.policy.businesses[0].capacity > 1 or draft.policy_ref.policy.businesses[0].assist_owners):
        return draft, {}
    active = [cell for cell in draft.cells if cell.key.business is BusinessId.ASSIST_IN_CHARGE
              and cell.state in {"assigned", "vacant"}]
    if draft.assist_mode is not AssistAssignmentMode.LEGACY_FIXED_WEEKDAY or not active or any(cell.state == "vacant" for cell in active):
        return draft, {}
    ownership = legacy_assist_weekday_mapping(list(draft.people))
    changes = {person.id: ownership[person.id][0].name for person in draft.people
               if person.role is PrefectRole.ASSISTANT_HEAD and person.fixed_general_duty == "NONE"
               and len(ownership.get(person.id, ())) == 1}
    people = tuple(replace(person, fixed_general_duty=changes.get(person.id, person.fixed_general_duty)) for person in draft.people)
    result = replace(draft, people=people)
    validate_draft(result)
    return result, changes


def _key(key):
    return [key.duty_date.isoformat(), key.business.value, key.seat_index]


def _row_payload(row, *, contexts=False):
    result = {"business": row.business.value, "name": row.business_name, "room": row.room,
              "index": row.seat_index, "opening": [row.opening.start, row.opening.end],
              "service": [row.service.start, row.service.end], "minutes": row.service_minutes}
    if contexts:
        result["contexts"] = [[seat.key.duty_date.isoformat(), _row_payload(seat.context)] for seat in row.seats]
    return result


def _payload(draft):
    from .effective_availability import frozen_payload
    from .external_duties import frozen_payload as external_payload
    from .effective_policy import policy_dates_payload
    return {
        **({"assistChoices": [item.payload() for item in draft.assist_choices],
            "assistGeneration": draft.generation_seed} if draft.assist_choices else {}),
        **({"weekdayConsents": [[_key(item.seat), item.person_id, item.schedule_id, item.source_version,
            item.request_id, item.proposal_digest, item.service_start, item.service_end, item.room,
            *([item.source_kind, item.source_digest] if item.source_kind != "publication" else [])]
            for item in draft.weekday_consents]} if draft.weekday_consents else {}),
        **({"retainedWeekdays": [[_key(item.seat), item.person_id, item.schedule_id, item.source_version, item.decision_id]
                                for item in draft.retained_weekdays]} if draft.retained_weekdays else {}),
        **({"locks": [_key(key) for key in draft.locks]} if draft.locks else {}),
        **({"outputStyle": draft.output_style} if draft.output_style is not None else {}),
        **({"supervisorHistory": [[identity, fridays, total, last.isoformat() if last else None]
                                  for identity, fridays, total, last in draft.supervisor_history]}
           if draft.supervisor_history else {}),
        "schemaVersion": 2 if draft.effective_policies else 1,
        **({"ordinaryHistory": draft.ordinary_history.payload()} if draft.ordinary_history is not None else {}),
        **({"ordinaryGeneration": draft.ordinary_generation.payload()} if draft.ordinary_generation is not None else {}),
        **({"supervisorGeneration": [item.payload() for item in draft.supervisor_generation]} if draft.supervisor_generation else {}),
        **({"operationalEvents": [item.payload() for item in draft.operational_events]} if draft.operational_events else {}),
        **({"operationalCalendarVersions": [list(pair) for pair in draft.operational_calendar_versions]}
           if draft.operational_calendar_versions else {}),
        **({"effectivePolicies": policy_dates_payload(draft.policy_ref, draft.effective_policies)} if draft.effective_policies else {}),
        "mode": "custom" if draft.custom else "weekly", "status": "draft",
        **({"custom":custom_payload(draft.custom),"ruleProfile":"weekly"} if draft.custom else {}),
        "policyRef": [draft.policy_ref.year_start, draft.policy_ref.revision],
        "policy": encode_weekly_policy(draft.policy_ref.policy),
        "dates": [day.isoformat() for day in draft.schedule.dates],
        "rows": [_row_payload(row, contexts=bool(draft.effective_policies)) for row in draft.schedule.rows],
        "people": [{"id": person.id, "name": person.name, "form": person.form, "class": person.class_name,
                    "role": person.role.value, "available": [int(day) for day in sorted(person.available_days)],
                    "weight": person.history_weight, "duties": person.history_duties,
                    "mentoring": person.needs_mentoring, "fixed": person.fixed_general_duty, "remarks": person.remarks,
                    **frozen_payload(person), **external_payload(person)}
                   for person in draft.people],
        "closed": [day.isoformat() for day in draft.exceptions.closed_dates],
        "unavailable": [[_key(entry.seat), entry.approval_reference] for entry in draft.exceptions.unavailable],
        **({"reopened": [_key(seat) for seat in draft.exceptions.reopened]} if draft.exceptions.reopened else {}),
        "leaves": [[identity, day.isoformat()] for identity, day in draft.leaves],
        "occupied": [item.payload() for item in draft.occupied],
        **({"occupancyExceptions": [item.payload() for item in draft.occupancy_exceptions]} if draft.occupancy_exceptions else {}),
        **({"assignmentExceptions": [item.payload() for item in draft.assignment_exceptions]} if draft.assignment_exceptions else {}),
        "assistMode": draft.assist_mode.value, "historyMultiplier": draft.history_multiplier,
        "previousAssist": [[int(day), identity] for day, identity in draft.previous_assist],
        "cells": [{"key": _key(cell.key), "state": cell.state, "person": cell.prefect_id,
                   "name": cell.prefect_name, "reason": cell.reason} for cell in draft.cells],
    }


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def encode_draft(draft: WeeklyDraft) -> str:
    validate_draft(draft)
    return _json(_payload(draft))


def _draft_fields(document):
    """Parse the weekly, CP or custom snapshot once, preserving strict JSON checks."""
    if type(document) is not str:
        raise DraftError("A saved draft must be JSON text.")
    try:
        return json.loads(document, object_pairs_hook=_unique_object, parse_constant=_reject_nonfinite)
    except (ValueError, RecursionError) as error:
        raise DraftError("Invalid schedule draft document.") from error


def decode_draft(document: str) -> WeeklyDraft:
    return _decode_weekly_fields(_draft_fields(document))[0]


def _decode_weekly_fields(raw):
    from .effective_availability import frozen_fields

    def key(raw):
        if type(raw) is not list or len(raw) != 3:
            raise DraftError("Invalid actual-date seat identity.")
        return SeatKey(date.fromisoformat(raw[0]), parse_business_id(raw[1]), raw[2])

    try:
        reference = PolicyRevision(*raw["policyRef"], decode_weekly_policy(raw["policy"]))
        exceptions = ScheduleExceptions(tuple(date.fromisoformat(value) for value in raw["closed"]),
                                        tuple(ApprovedUnavailable(key(value[0]), value[1]) for value in raw["unavailable"]),
                                        tuple(key(seat) for seat in raw.get("reopened", ())))
        custom = decode_custom(raw["custom"]) if "custom" in raw else None
        from .effective_policy import decode_policy_dates
        effective_policies = decode_policy_dates(raw["effectivePolicies"], reference) if "effectivePolicies" in raw else ()
        events = tuple(OperationalEvent.from_payload(value) for value in raw.get("operationalEvents", ()))
        schedule = _compiled_policy_schedule(reference, date.fromisoformat(raw["dates"][0]), exceptions, custom, effective_policies, events)
        from .external_duties import frozen_fields as external_fields
        people = tuple(Prefect(person["id"], person["name"], person["form"], person["class"], PrefectRole(person["role"]),
                               frozenset(SchoolDay(day) for day in person["available"]), person["weight"], person["duties"],
                               person["mentoring"], person["fixed"], person["remarks"], **frozen_fields(person),
                               **external_fields(person)) for person in raw["people"])
        generation = raw.get("ordinaryGeneration")
        evidence = RankedGeneration.from_payload(generation, key) if generation is not None else None
        result = WeeklyDraft(reference, schedule, people, exceptions,
                             tuple((identity, date.fromisoformat(day)) for identity, day in raw["leaves"]),
                             tuple(DutyCommitment.decode(item) for item in raw["occupied"]),
                             AssistAssignmentMode(raw["assistMode"]), raw["historyMultiplier"],
                             tuple((SchoolDay(day), identity) for day, identity in raw["previousAssist"]),
                             tuple(DraftCell(key(cell["key"]), cell["state"], cell["person"], cell["name"], cell["reason"])
                                   for cell in raw["cells"]), tuple(key(value) for value in raw.get("locks", [])), custom,
                             tuple(RetainedWeekday(key(item[0]), *item[1:]) for item in raw.get("retainedWeekdays", [])),
                             tuple(WeekdayConsent(key(item[0]), *item[1:]) for item in raw.get("weekdayConsents", [])),
                             tuple(occupancy_rules.OccupancyException.decode(item) for item in raw.get("occupancyExceptions", [])),
                             tuple(assignment_rules.AssignmentException.decode(item) for item in raw.get("assignmentExceptions", [])),
                             tuple(AssistChoice.decode(item) for item in raw.get("assistChoices", [])), raw.get("assistGeneration"), raw.get("outputStyle"),
                             tuple((identity, fridays, total, date.fromisoformat(last) if last is not None else None)
                                   for identity, fridays, total, last in raw.get("supervisorHistory", ())),
                             effective_policies=effective_policies,
                             ordinary_history=OrdinaryHistory.decode(raw["ordinaryHistory"]) if "ordinaryHistory" in raw else None,
                             ordinary_generation=evidence, supervisor_generation=tuple(
                                 SupervisorSelection.from_payload(item, key) for item in raw.get("supervisorGeneration", ())),
                             operational_events=events, operational_calendar_versions=tuple(tuple(pair) for pair in
                                 raw.get("operationalCalendarVersions", ())))
        validate_draft(result)
        canonical = _json(_payload(result))
        if canonical != _json(raw):
            raise DraftError("Snapshot fields, rows or canonical types differ from their frozen rules.")
        return result, canonical
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError, AttributeError) as error:
        raise DraftError("The saved ordinary draft is invalid; it cannot be replaced with defaults.") from error
