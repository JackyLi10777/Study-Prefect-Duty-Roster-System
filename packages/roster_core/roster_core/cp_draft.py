"""CP actual-date generation and edits; independent fairness, shared seat values."""
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
import json

from roster_policy import PrefectRole, SchoolDay
from roster_policy.configurable import parse_business_id
from roster_policy.configurable import (
    ApprovedUnavailable, CompiledSchedule, CpPolicy, ScheduleExceptions, ScheduleMode, SeatKey, SeatState, BusinessId, compile_cp,
)
from roster_policy.policy_codec import encode_cp_policy, decode_cp_policy, _unique_object, _reject_nonfinite
from roster_policy.custom import CustomSchedule, compile_custom, custom_payload, decode_custom
from .dated_draft import DraftCell, DraftError, DutyCommitment, GeneratedSelection, RankedGeneration
from .dated_draft import _people, _pairs, _commitments, _VACANCY_REASONS
from .dated_draft import DraftLockError, validate_locks, edit_locks, lock_seed
from .dated_draft import custom_leaves, validate_custom_unavailability
from .dated_draft import RetainedWeekday, retained_assignments
from .dated_draft import _preserved_generation
from .effective_policy import OperationalEvent, operational_closures, validate_calendar_versions, validate_operational_events
from .models import Prefect
from .effective_availability import available_for_seat, available_on, frozen_payload, frozen_fields, membership_allows_date
from .policy_settings import _year, _revision
from . import occupancy_exception as occupancy_rules
from . import assignment_exception as assignment_rules


@dataclass(frozen=True)
class CpPolicyRevision:
    """Frozen activity settings, not the ordinary school-year policy pointer."""
    year_start: int
    revision: int
    policy: CpPolicy

    def __post_init__(self):
        _year(self.year_start)
        _revision(self.revision)
        if not isinstance(self.policy, CpPolicy):
            raise DraftError("CP requires its explicitly reviewed activity settings.")


@dataclass(frozen=True)
class CpDraft:
    policy_ref: CpPolicyRevision
    start: date
    end: date
    schedule: CompiledSchedule
    people: tuple[Prefect, ...]
    exceptions: ScheduleExceptions
    leaves: tuple[tuple[str, date], ...]
    occupied: tuple[DutyCommitment, ...]
    # Only effective CP facts, never the ordinary/manual weighted fairness anchors.
    history: tuple[tuple[str, int, int], ...]
    cells: tuple[DraftCell, ...]
    locks: tuple[SeatKey, ...] = ()
    custom: CustomSchedule | None = None
    retained_weekdays: tuple[RetainedWeekday, ...] = ()
    occupancy_exceptions: tuple[occupancy_rules.OccupancyException, ...] = ()
    assignment_exceptions: tuple[assignment_rules.AssignmentException, ...] = ()
    cp_generation: RankedGeneration | None = None
    operational_events: tuple[OperationalEvent, ...] = ()
    operational_calendar_versions: tuple[tuple[int, int], ...] = ()


def compile_cp_operating(policy, *, start, end, selected_dates, rooms_confirmed, exceptions, operational_events):
    dates = tuple(selected_dates)
    validate_operational_events(dates, operational_events)
    scoped, closed_services = operational_closures(policy, dates, operational_events, exceptions)
    return compile_cp(policy, start=start, end=end, selected_dates=dates,
                      rooms_confirmed=rooms_confirmed, exceptions=scoped, closed_services=closed_services)


def _history(values, people):
    values = tuple(values)
    ids = {person.id for person in people}
    if any(type(row) is not tuple or len(row) != 3 or row[0] not in ids
           or any(type(value) is not int or value < 0 for value in row[1:]) for row in values):
        raise DraftError("CP history requires known identities and nonnegative integer minutes/counts.")
    if len({row[0] for row in values}) != len(values):
        raise DraftError("CP history must not repeat a person.")
    return tuple(sorted(values))


def _excluded(draft):
    return set(draft.leaves) | {(item.person_id, item.duty_date) for item in draft.occupied}


def validate_cp_draft(draft):
    if not isinstance(draft, CpDraft) or not isinstance(draft.policy_ref, CpPolicyRevision):
        raise DraftError("A CP draft requires frozen activity settings.")
    if draft.schedule != compile_cp_operating(draft.policy_ref.policy, start=draft.start, end=draft.end,
            selected_dates=draft.schedule.dates, rooms_confirmed=True, exceptions=draft.exceptions,
            operational_events=draft.operational_events):
        raise DraftError("CP dates, rows or minutes differ from the frozen activity.")
    validate_calendar_versions(draft.schedule.dates, draft.operational_calendar_versions)
    if draft.custom is not None:
        scoped, closed_services = operational_closures(draft.policy_ref.policy, draft.custom.dates,
                                                       draft.operational_events, draft.exceptions)
        if (draft.start != draft.custom.start or draft.end != draft.custom.end or
                draft.schedule != compile_custom(draft.policy_ref.policy,draft.custom,
                    year_start=draft.policy_ref.year_start, exceptions=scoped, closed_services=closed_services)):
            raise DraftError("Custom CP dates differ from their explicit settings.")
    if _people(draft.people, weekly_rules=False) != draft.people:
        raise DraftError("CP requires canonical active personnel.")
    validate_custom_unavailability(draft)
    if (_pairs(draft.leaves, draft.people, draft.schedule.dates, "CP leave") != draft.leaves
            or _commitments(draft.occupied, draft.people, draft.schedule.dates) != draft.occupied
            or _history(draft.history, draft.people) != draft.history):
        raise DraftError("CP inputs require canonical actual-date constraints/history.")
    expected = tuple(seat for row in draft.schedule.rows for seat in row.seats)
    if draft.cp_generation is not None:
        keys = {seat.key for seat in expected}
        if type(draft.cp_generation) is not RankedGeneration or any(
                item.seat not in keys or item.activity_totals is None for item in draft.cp_generation.selections):
            raise DraftError("CP generation must describe duties in the activity and their allocation totals.")
    if type(draft.cells) is not tuple or len(draft.cells) != len(expected):
        raise DraftError("CP must retain every displayed date/seat.")
    validate_locks(draft)
    people = {person.id: person for person in draft.people}
    excluded = set(draft.leaves)
    retained = retained_assignments(draft)
    assignment_rules.validate(draft)
    for cell, seat in zip(draft.cells, expected, strict=True):
        if not isinstance(cell, DraftCell) or cell.key != seat.key:
            raise DraftError("CP cells must match ordered actual-date seats.")
        if seat.state is not SeatState.REQUIRED:
            if cell != DraftCell(seat.key, seat.state.value):
                raise DraftError("Closed CP seats must not contain people.")
        elif cell.state == "vacant":
            if cell.prefect_id is not None or cell.prefect_name is not None or cell.reason not in _VACANCY_REASONS:
                raise DraftError("CP vacancies require an explicit reason and no person.")
        elif cell.state == "assigned":
            person = people.get(cell.prefect_id)
            key = (cell.prefect_id, cell.key.duty_date)
            if (person is None or cell.prefect_name != person.name or cell.reason is not None
                    or not membership_allows_date(person, cell.key.duty_date, continuing=True)
                    or set(assignment_rules.violations(draft, cell, person, excluded,
                        retained_availability=(cell.key, person.id) in retained, continuing=True)) - assignment_rules.allowed(draft, cell)):
                raise DraftError("CP person is unavailable, duplicated or no longer active.")
        else:
            raise DraftError("An open CP seat must be assigned or explicitly vacant.")
    try:
        occupancy_rules.check_plan(draft)
    except ValueError as error:
        raise DraftError(str(error)) from error


def generate_cp_draft(reference, *, start, end, selected_dates, rooms_confirmed, people,
                      leaves=(), occupied=(), history=(), exceptions=ScheduleExceptions(), locked_cells=(), custom=None,
                      preserved_plan=None, operational_events=(), operational_calendar_versions=()):
    if not isinstance(reference, CpPolicyRevision):
        raise DraftError("Use reviewed CP settings.")
    schedule = compile_cp_operating(reference.policy, start=start, end=end, selected_dates=selected_dates,
        rooms_confirmed=rooms_confirmed, exceptions=exceptions, operational_events=operational_events)
    people = _people(people, weekly_rules=False)
    base = CpDraft(reference, start, end, schedule, people, exceptions,
                   custom_leaves(custom, people, _pairs(leaves, people, schedule.dates, "CP leave")), _commitments(occupied, people, schedule.dates),
                   _history(history, people), (), custom=custom, operational_events=operational_events,
                   operational_calendar_versions=operational_calendar_versions)
    locked_cells = tuple(locked_cells)
    fixed_cells, proofs, _ = _preserved_generation(preserved_plan, schedule, reference, (), locked_cells)
    locks, seed = lock_seed(schedule, people, fixed_cells)
    requested_locks = {cell.key for cell in locked_cells}
    user_locks = tuple(key for key in locks if key in requested_locks)
    base = replace(base, cells=seed, locks=locks, **proofs)
    if locks:
        try:
            validate_cp_draft(base)
        except DraftError as error:
            raise DraftLockError("Locked CP assignments conflict with leave or occupancy. Review them before regenerating.") from error
    totals = defaultdict(lambda: [0, 0])
    for identity, minutes, count in base.history:
        totals[identity] = [minutes, count]
    excluded, by_day, cells = _excluded(base), defaultdict(set), {}
    minutes = {(row.business, row.seat_index): row.service_minutes for row in schedule.rows}
    for cell in seed:
        if cell.key in locks:
            cells[cell.key] = cell
            by_day[cell.prefect_id].add(cell.key.duty_date)
            totals[cell.prefect_id][0] += minutes[cell.key.business, cell.key.seat_index]
            totals[cell.prefect_id][1] += 1
    # Rank the day once; external intervals can specialize service windows.
    # A free-first augmenting match preserves greedy choices unless a later
    # seat needs an earlier person moved to another eligible seat.
    generated = []
    complete = True
    for day_index, day in enumerate(schedule.dates):
        candidates = sorted((person for person in people if (person.id, day) not in excluded and day not in by_day[person.id]
            and available_on(person, day, rule_profile="cp")), key=lambda person: (
            *totals[person.id], (day - timedelta(days=1)) in by_day[person.id] if day > date.min else False, person.id,
        ))
        from .external_duties import conflicts
        keys = tuple(row.seats[day_index].key for row in schedule.rows
            if row.seats[day_index].state is SeatState.REQUIRED and row.seats[day_index].key not in locks)
        pools = {}
        for key in keys:
            if key.business not in pools:
                pools[key.business] = tuple(person for person in candidates
                    if available_for_seat(person, key, schedule, rule_profile="cp") and not conflicts(person, key, schedule))
        owners, matched = {}, {}
        def claim(key, seen):
            options = pools[key.business]
            for person in options:
                if person.id not in seen and person.id not in owners:
                    owners[person.id], matched[key] = key, person
                    return True
            for person in options:
                if person.id in seen:
                    continue
                seen.add(person.id)
                if claim(owners[person.id], seen):
                    owners[person.id], matched[key] = key, person
                    return True
            return False
        for key in keys:
            claim(key, set())
        for row in schedule.rows:
            seat = row.seats[day_index]
            if seat.key in locks:
                continue
            if seat.state is not SeatState.REQUIRED:
                cells[seat.key] = DraftCell(seat.key, seat.state.value)
            else:
                person = matched.get(seat.key)
                if person is None:
                    cells[seat.key] = DraftCell(seat.key, "vacant", reason="no_eligible_person")
                    complete = False
                    continue
                pool = pools[row.business]
                generated.append(GeneratedSelection(seat.key, person.id, person.name, pool.index(person) + 1,
                                                    len(pool), tuple(totals[person.id])))
                cells[seat.key] = DraftCell(seat.key, "assigned", person.id, person.name)
                totals[person.id][0] += minutes[row.business, row.seat_index]
                totals[person.id][1] += 1
                by_day[person.id].add(day)
    evidence = RankedGeneration(complete, tuple(sorted(generated, key=lambda item: item.seat.value))) if generated else None
    result = replace(base, cells=tuple(cells[seat.key] for row in schedule.rows for seat in row.seats),
                     locks=user_locks, cp_generation=evidence)
    validate_cp_draft(result)
    return result


def edit_cp_draft(draft, changes, *, people=None, leaves=None, occupied=None, locks=None, occupancy_exceptions=(), assignment_exceptions=()):
    validate_cp_draft(draft)
    keys = {cell.key for cell in draft.cells}
    if not isinstance(changes, Mapping) or any(key not in keys for key in changes):
        raise DraftError("Select an existing CP seat.")
    selected_locks = edit_locks(draft, changes, locks)
    people = draft.people if people is None else _people(people, weekly_rules=False)
    names = {person.id: person.name for person in people}
    people_by_id = {person.id: person for person in people}
    cells = []
    for cell in draft.cells:
        if cell.key in changes:
            identity = changes[cell.key]
            if identity is None:
                cell = DraftCell(cell.key, "vacant", reason="operator_vacancy")
            elif type(identity) is str and identity in names:
                from .effective_availability import questionnaire_blocks_new_assignment
                if (identity != cell.prefect_id and
                        questionnaire_blocks_new_assignment(people_by_id[identity], cell.key.duty_date)):
                    raise DraftError("A pending questionnaire cannot authorize a new CP assignment.")
                cell = DraftCell(cell.key, "assigned", identity, names[identity])
            else:
                raise DraftError("Select an active CP person or explicit vacancy.")
        elif cell.state == "assigned" and cell.prefect_id in names:
            cell = replace(cell, prefect_name=names[cell.prefect_id])
        cells.append(cell)
    result = replace(draft, people=people, cells=tuple(cells), locks=selected_locks,
                     occupancy_exceptions=occupancy_rules.retained(draft, cells, occupancy_exceptions),
                     assignment_exceptions=assignment_rules.retained(draft, cells, assignment_exceptions, people=people),
                     retained_weekdays=tuple(item for item in draft.retained_weekdays
                         if any(cell.key == item.seat and cell.prefect_id == item.person_id and cell.state == "assigned" for cell in cells)),
                     history=tuple(row for row in draft.history if row[0] in names),
                     leaves=draft.leaves if leaves is None else _pairs(leaves, people, draft.schedule.dates, "CP leave"),
                     occupied=draft.occupied if occupied is None else _commitments(occupied, people, draft.schedule.dates))
    validate_cp_draft(result)
    return result


def cp_candidates(draft, seat, *, people, leaves=(), occupied=()):
    from .candidate_review import review_candidates
    return review_candidates(draft, seat, people=people, leaves=leaves, occupied=occupied).eligible


def revise_cp_exceptions(draft, exceptions, *, people, leaves, occupied):
    """Change seat availability without reranking unrelated assignments."""
    validate_cp_draft(draft)
    schedule = compile_cp_operating(draft.policy_ref.policy, start=draft.start, end=draft.end,
        selected_dates=draft.schedule.dates, rooms_confirmed=True, exceptions=exceptions,
        operational_events=draft.operational_events)
    old = {cell.key: cell for cell in draft.cells}
    cells = []
    for row in schedule.rows:
        for seat in row.seats:
            previous = old[seat.key]
            cells.append(DraftCell(seat.key, seat.state.value) if seat.state is not SeatState.REQUIRED else
                         previous if previous.state in {"assigned", "vacant"} else
                         DraftCell(seat.key, "vacant", reason="operator_vacancy"))
    updated = replace(draft, exceptions=exceptions, schedule=schedule, cells=tuple(cells))
    return edit_cp_draft(updated, {}, people=people, leaves=leaves, occupied=occupied)


def _key(key):
    return [key.duty_date.isoformat(), key.business.value, key.seat_index]


def _payload(draft):
    from .external_duties import frozen_payload as external_payload
    return {
        **({"retainedWeekdays": [[_key(item.seat), item.person_id, item.schedule_id, item.source_version, item.decision_id]
                                for item in draft.retained_weekdays]} if draft.retained_weekdays else {}),
        **({"locks": [_key(key) for key in draft.locks]} if draft.locks else {}),
        "schemaVersion": 1, "mode": "custom" if draft.custom else "cp", "policyRef": [draft.policy_ref.year_start, draft.policy_ref.revision],
        **({"custom":custom_payload(draft.custom),"ruleProfile":"cp"} if draft.custom else {}),
        "policy": encode_cp_policy(draft.policy_ref.policy), "period": [draft.start.isoformat(), draft.end.isoformat()],
        "dates": [day.isoformat() for day in draft.schedule.dates],
        "people": [[p.id, p.name, p.form, p.class_name, p.role.value, [int(day) for day in sorted(p.available_days)],
                    p.history_weight, p.history_duties, p.needs_mentoring, p.fixed_general_duty, p.remarks] for p in draft.people],
        **({"availability": {p.id: frozen_payload(p) for p in draft.people if p.dated_availability is not None}}
            if any(p.dated_availability is not None for p in draft.people) else {}),
        **({"coordination": {p.id: external_payload(p) for p in draft.people if p.external_duties is not None}}
            if any(p.external_duties is not None for p in draft.people) else {}),
        "closed": [day.isoformat() for day in draft.exceptions.closed_dates],
        "unavailable": [[_key(item.seat), item.approval_reference] for item in draft.exceptions.unavailable],
        **({"reopened": [_key(seat) for seat in draft.exceptions.reopened]} if draft.exceptions.reopened else {}),
        "leaves": [[identity, day.isoformat()] for identity, day in draft.leaves],
        "occupied": [item.payload() for item in draft.occupied],
        **({"occupancyExceptions": [item.payload() for item in draft.occupancy_exceptions]} if draft.occupancy_exceptions else {}),
        **({"assignmentExceptions": [item.payload() for item in draft.assignment_exceptions]} if draft.assignment_exceptions else {}),
        "history": [list(row) for row in draft.history],
        **({"cpGeneration": draft.cp_generation.payload()} if draft.cp_generation is not None else {}),
        **({"operationalEvents": [item.payload() for item in draft.operational_events]} if draft.operational_events else {}),
        **({"operationalCalendarVersions": [list(pair) for pair in draft.operational_calendar_versions]}
           if draft.operational_calendar_versions else {}),
        "cells": [[_key(cell.key), cell.state, cell.prefect_id, cell.prefect_name, cell.reason] for cell in draft.cells],
    }


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def encode_cp_draft(draft):
    validate_cp_draft(draft)
    return _json(_payload(draft))


def decode_cp_draft(document):
    def key(value):
        if type(value) is not list or len(value) != 3:
            raise DraftError("Invalid CP seat key.")
        return SeatKey(date.fromisoformat(value[0]), parse_business_id(value[1]), value[2])
    try:
        if type(document) is not str:
            raise DraftError("A CP snapshot must be JSON text.")
        raw = json.loads(document, object_pairs_hook=_unique_object, parse_constant=_reject_nonfinite)
        reference = CpPolicyRevision(*raw["policyRef"], decode_cp_policy(raw["policy"]))
        start, end = (date.fromisoformat(day) for day in raw["period"])
        exceptions = ScheduleExceptions(tuple(date.fromisoformat(day) for day in raw["closed"]),
            tuple(ApprovedUnavailable(key(item[0]), item[1]) for item in raw["unavailable"]),
            tuple(key(seat) for seat in raw.get("reopened", ())))
        events = tuple(OperationalEvent.from_payload(value) for value in raw.get("operationalEvents", ()))
        schedule = compile_cp_operating(reference.policy, start=start, end=end,
            selected_dates=tuple(date.fromisoformat(day) for day in raw["dates"]),
            rooms_confirmed=True, exceptions=exceptions, operational_events=events)
        from .external_duties import frozen_fields as external_fields
        people = tuple(Prefect(*p[:4], PrefectRole(p[4]), frozenset(SchoolDay(day) for day in p[5]), *p[6:],
            **frozen_fields({"id": p[0], **raw.get("availability", {}).get(p[0], {})}),
            **external_fields(raw.get("coordination", {}).get(p[0], {}))) for p in raw["people"])
        result = CpDraft(reference, start, end, schedule, people, exceptions,
            tuple((identity, date.fromisoformat(day)) for identity, day in raw["leaves"]),
            tuple(DutyCommitment.decode(item) for item in raw["occupied"]),
            tuple(tuple(row) for row in raw["history"]), tuple(DraftCell(key(cell[0]), *cell[1:]) for cell in raw["cells"]),
            tuple(key(value) for value in raw.get("locks", [])), decode_custom(raw["custom"]) if "custom" in raw else None,
            tuple(RetainedWeekday(key(item[0]), *item[1:]) for item in raw.get("retainedWeekdays", [])),
            tuple(occupancy_rules.OccupancyException.decode(item) for item in raw.get("occupancyExceptions", [])),
            tuple(assignment_rules.AssignmentException.decode(item) for item in raw.get("assignmentExceptions", [])),
            RankedGeneration.from_payload(raw["cpGeneration"], key) if "cpGeneration" in raw else None,
            operational_events=events, operational_calendar_versions=tuple(tuple(pair) for pair in
                raw.get("operationalCalendarVersions", ())))
        validate_cp_draft(result)
        if _json(_payload(result)) != _json(raw):
            raise DraftError("Unknown or noncanonical CP snapshot fields.")
        return result
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, OverflowError) as error:
        raise DraftError("The saved CP draft is invalid; no default replacement is allowed.") from error
