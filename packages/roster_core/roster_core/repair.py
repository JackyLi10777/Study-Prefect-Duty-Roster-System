"""Bounded, non-persisting minimum-change proposals for dated rosters.

Iterative change budgets prove the minimum changed-seat count before presenting
solutions. Fairness orders equal-cost candidates; it is not a global optimum
claim. No solution at a depleted budget is distinct from proven infeasibility.
"""
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
import hashlib

from roster_policy.configurable import BusinessId, SeatState, SeatKey, rows_by_seat
from . import assignment_exception, occupancy_exception
from .assist_seats import friday_ranks, plan_policy, plan_rotation, supervisor_thursday_friday, supervisor_substitute_rank
from .cp_draft import CpDraft, _history
from .dated_draft import (
    DraftCell, DraftError, DraftLockError, WeeklyDraft, _people, _pairs, _commitments,
    _excluded_dates, _eligible, lock_seed,
)
from .ordinary_fairness import ordinary_duty_weight
from .generator import _candidate_score
from .schedule_draft import encode_draft, validate_draft

WORK_LIMIT = 150_000
DEPTH_LIMIT = 400


@dataclass(frozen=True)
class RepairChange:
    key: SeatKey
    before: DraftCell
    after: DraftCell


@dataclass(frozen=True)
class RepairProposal:
    draft: WeeklyDraft | CpDraft
    changes: tuple[RepairChange, ...]


@dataclass(frozen=True)
class RepairResult:
    source_digest: str
    input_digest: str
    exclusions: tuple[tuple[str,date], ...]
    proposals: tuple[RepairProposal, ...]
    status: str  # complete | search_limit | infeasible
    minimum_changes: int | None
    work: int


def _retained_evidence(source, cells, people):
    """Match both the partial search and each proposal to the original approvals."""
    evidence = {}
    if source.assignment_exceptions:
        evidence["assignment_exceptions"] = assignment_exception.retained(source, cells, people=people)
    if source.occupancy_exceptions:
        evidence["occupancy_exceptions"] = occupancy_exception.retained(source, cells)
    if source.retained_weekdays or (isinstance(source, WeeklyDraft) and source.weekday_consents):
        assigned = {(c.key, c.prefect_id) for c in cells if c.state == "assigned"}
        evidence["retained_weekdays"] = tuple(item for item in source.retained_weekdays
                                               if (item.seat, item.person_id) in assigned)
        if isinstance(source, WeeklyDraft):
            evidence["weekday_consents"] = tuple(item for item in source.weekday_consents
                                                  if (item.seat, item.person_id) in assigned)
    return evidence


def repair_draft(draft, *, people=None, leaves=None, occupied=None, history=None, exclusions=(), editable_keys=None, work_limit=WORK_LIMIT, ordinary_history=None, friday_history=None):
    validate_draft(draft)
    if type(work_limit) is not int or not 0 <= work_limit <= WORK_LIMIT:
        raise DraftError("Use the bounded repair work budget.")
    cp = isinstance(draft, CpDraft)
    rotation_for_date = lambda day: plan_rotation(draft, day)
    directory = draft.people if people is None else _people(
        people, weekly_rules=not cp and not any(rotation_for_date(day) for day in draft.schedule.dates))
    actual_leaves = draft.leaves if leaves is None else _pairs(leaves, directory, draft.schedule.dates, "Leave")
    occupied = draft.occupied if occupied is None else _commitments(occupied, directory, draft.schedule.dates, adjacent=not cp and draft.custom is not None)
    exclusions = _pairs(exclusions, directory, draft.schedule.dates, "What-if exclusion")
    combined = tuple(sorted(set(actual_leaves) | set(exclusions)))
    required = [seat.key for row in draft.schedule.rows for seat in row.seats if seat.state is SeatState.REQUIRED]
    editable = set(required) if editable_keys is None else set(editable_keys)
    if not editable <= set(required):
        raise DraftError("Choose open duties from this draft for the repair scope.")
    ordered_keys = set()
    fixed_ranks = {}
    if not cp:
        editable = {key for key in editable if not plan_policy(draft, key.duty_date).requires_manual_assignment(
            key.business, key.duty_date.weekday())}
    fixed = tuple(cell for cell in draft.cells if cell.key in draft.locks
                  or (cell.state == "assigned" and cell.key not in editable))
    locks, cells = lock_seed(draft.schedule, directory, fixed)
    original = {cell.key: cell for cell in draft.cells}
    # Unselected vacancies keep their original reason and remain vacancies.
    cells = tuple(original[cell.key] if cell.key not in editable and cell.state != "assigned" else cell for cell in cells)
    seed = replace(draft, people=directory, leaves=combined, occupied=occupied, cells=cells, locks=locks,
                   **_retained_evidence(draft, cells, directory))
    from .ordinary_allocation import context_for_plan
    allocation = None if cp else context_for_plan(draft, ordinary_history)
    if not cp:
        seed = replace(seed, ordinary_history=allocation.history if allocation is not None else None)
    if friday_history is not None:
        seed = replace(seed, supervisor_history=friday_history)
    if cp:
        selected_history = tuple(row for row in draft.history if row[0] in {p.id for p in directory}) if history is None else _history(history,directory)
        seed = replace(seed, history=selected_history)
    try:
        validate_draft(seed, live_limits=True)
    except DraftError as error:
        raise DraftLockError("Locked or out-of-scope assignments conflict with current inputs or the simulation. Review locks or widen the repair scope.") from error
    digest = lambda value: hashlib.sha256(encode_draft(value).encode("utf-8")).hexdigest()
    source_digest, input_digest = digest(draft), digest(seed)
    excluded = set(combined) | {(item.person_id, item.duty_date) for item in occupied} if cp else _excluded_dates(combined, occupied, draft.schedule.dates)
    people_by_id = {p.id:p for p in directory}
    assigned = {cell.key:people_by_id[cell.prefect_id] for cell in cells if cell.key in locks}
    dates, load, counts = defaultdict(dict), defaultdict(float), defaultdict(int)
    cp_totals = {identity:(minutes,count) for identity,minutes,count in seed.history} if cp else {}
    minutes = {key:row.service_minutes for key,row in rows_by_seat(draft.schedule).items()}
    def weight(key, person):
        if cp:
            return minutes[key]
        if allocation is not None and not allocation.counts(key, person.id):
            return 0
        return ordinary_duty_weight(key.business, plan_policy(draft, key.duty_date))
    for key, person in assigned.items():
        dates[person.id][key.duty_date] = key
        load[person.id] += weight(key, person)
        counts[person.id] += 1
    pending = [key for key in required if key in editable and key not in locks]
    pools = {}
    friday_order = {day: friday_ranks(rule, seed.supervisor_history)
                    for day in draft.schedule.dates
                    if day.weekday() == 4 and (rule := rotation_for_date(day)) is not None}
    for key in pending:
        pool_key = (key.duty_date, None if cp else key.business)
        if pool_key not in pools:
            pools[pool_key] = tuple(p for p in directory if (p.id,key.duty_date) not in excluded) if cp else tuple(
                p for p in directory if _eligible(p,key,excluded,schedule=draft.schedule,rotation=rotation_for_date(key.duty_date), policy=plan_policy(draft,key.duty_date)))
    from .effective_availability import available_for_seat, membership_allows_date
    from .external_duties import conflicts
    def eligible(key, person):
        continuing = original[key].prefect_id == person.id
        return (not conflicts(person, key, seed.schedule) and (not cp or (
            membership_allows_date(person, key.duty_date, continuing=continuing)
            and available_for_seat(person, key, seed.schedule, rule_profile="cp", continuing=continuing))))
    candidates = {key:tuple(person for person in pools[key.duty_date, None if cp else key.business]
                           if eligible(key, person)) for key in pending}
    if not cp:
        fixed_choices = {item.seat: item.person_id for item in draft.assist_choices
                         if item.status == "active" and item.mode == "fixed"}
        fixed_ranks = {key: {identity: index for index, identity in enumerate(ordered)}
                       for key in pending if (ordered := plan_policy(draft, key.duty_date).fixed_candidates(key))}
        candidates = {key: tuple(p for p in pool if key not in fixed_choices or p.id == fixed_choices[key])
                      for key, pool in candidates.items()}
        for key, fixed_order in fixed_ranks.items():
            candidates[key] = tuple(candidate for candidate in candidates[key]
                                    if candidate.id in fixed_order or candidate.id == original[key].prefect_id)
        if allocation is not None:
            for key in pending:
                if (rotation := allocation.rotation(key)) is not None:
                    ordered_keys.add(key)
                    group = {*rotation[1], original[key].prefect_id}
                    candidates[key] = tuple(candidate for candidate in candidates[key] if candidate.id in group)
    work, proposals, seen = 0, [], set()
    class BudgetReached(Exception):
        pass
    def spend(amount):
        nonlocal work
        work += amount
        if work > work_limit:
            raise BudgetReached
    def available(key):
        spend(len(candidates[key]) + 1)
        return tuple(person for person in candidates[key] if not any(
            abs((day - key.duty_date).days) <= (0 if cp else 1)
            and not supervisor_thursday_friday(None, previous, key, person.id, rotation_for_date=rotation_for_date)
            for day, previous in dates[person.id].items())
            and (allocation is None or not allocation.adding_violations(key, person, assigned)))
    def rank(key,p):
        rotation = rotation_for_date(key.duty_date)
        if key in fixed_ranks:
            fixed_order = fixed_ranks[key]
            return p.id != original[key].prefect_id, fixed_order.get(p.id, len(fixed_order)), p.name, p.id
        if (allocation is not None and key.business is not BusinessId.ASSIST_IN_CHARGE
                and allocation.has_ranking(key)):
            return (p.id != original[key].prefect_id, *allocation.rank(key, p, assigned))
        fairness = (cp_totals.get(p.id,(0,0))[0] + load[p.id], cp_totals.get(p.id,(0,0))[1] + counts[p.id],
                    any((key.duty_date-day).days == 1 for day in dates[p.id]),p.id) if cp else (*_candidate_score(p,load,draft.history_multiplier),p.id)
        if rotation is not None and key.business is BusinessId.ASSIST_IN_CHARGE:
            if key.duty_date.weekday() == 4:
                return (p.id != original[key].prefect_id, *friday_order[key.duty_date][p.id])
            return (p.id != original[key].prefect_id, supervisor_substitute_rank(rotation, p), *fairness)
        return (p.id != original[key].prefect_id, *fairness)
    def search(remaining, changed, limit, depth=0):
        spend(1)
        if depth > DEPTH_LIMIT:
            raise BudgetReached
        if not remaining:
            final = tuple(DraftCell(cell.key,"assigned",assigned[cell.key].id,assigned[cell.key].name)
                          if cell.key in assigned else cell for cell in seed.cells)
            # Scope preservation is local to this comparison, not a new saved lock.
            value = replace(seed, cells=final, locks=draft.locks, **_retained_evidence(draft, final, directory))
            validate_draft(value, live_limits=True)
            signature = tuple(cell.prefect_id for cell in final)
            if signature in seen:
                return False
            seen.add(signature)
            changes = tuple(RepairChange(cell.key,original[cell.key],cell) for cell in final if cell != original[cell.key])
            proposals.append(RepairProposal(value,changes))
            return len(proposals) == 3
        options = {key:available(key) for key in remaining}
        if any(not choices for choices in options.values()):
            return False
        can_keep = {key for key, choices in options.items() if any(p.id == original[key].prefect_id for p in choices)}
        forced = len(options) - len(can_keep)
        if changed + forced > limit:
            return False
        # Fix forced vacancies/invalid occupants first, then the tightest pool.
        ready = remaining
        if ordered_keys:
            first = {}
            for key in sorted(remaining, key=lambda k: (k.duty_date, k.seat_index)):
                first.setdefault(key.business, key)
            ready = (key for key in remaining if key not in ordered_keys or first[key.business] == key)
        key = min(ready, key=lambda k: (k in can_keep, len(options[k]), k.value))
        # When all changes are already needed for gaps, the eligible partners
        # must stay. Place them first so the same-room preference can see them.
        if (allocation is not None and key not in can_keep and changed + forced == limit
                and key not in ordered_keys and key.business is not BusinessId.ASSIST_IN_CHARGE
                and (settings := allocation.settings(key)) is not None
                and "mentoring_support" in settings.priorities):
            key = min((peer for peer in can_keep if peer.business == key.business
                       and peer.duty_date == key.duty_date), key=lambda peer: peer.value, default=key)
        rest = tuple(k for k in remaining if k != key)
        for person in sorted(options[key],key=lambda p:rank(key,p)):
            cost = int(person.id != original[key].prefect_id)
            if changed + cost > limit:
                continue
            assigned[key] = person
            dates[person.id][key.duty_date] = key
            added = weight(key, person)
            load[person.id] += added
            counts[person.id] += 1
            try:
                if search(rest,changed+cost,limit,depth+1):
                    return True
            finally:
                del assigned[key]
                del dates[person.id][key.duty_date]
                load[person.id] -= added
                counts[person.id] -= 1
        return False
    minimum = None
    try:
        initial = {key:available(key) for key in pending}
        if any(not choices for choices in initial.values()):
            return RepairResult(source_digest,input_digest,exclusions,(),"infeasible",None,work)
        lower = sum(not any(p.id == original[key].prefect_id for p in choices) for key,choices in initial.items())
        for limit in range(lower,len(pending)+1):
            search(tuple(pending),0,limit)
            if proposals and minimum is None:
                minimum = limit
            if len(proposals) == 3:
                break
        status = "complete" if proposals else "infeasible"
    except BudgetReached:
        status = "search_limit"
        if proposals and minimum is None:
            # All lower budgets were exhausted before this iteration started.
            minimum = limit
    return RepairResult(source_digest,input_digest,exclusions,tuple(proposals),status,minimum,work)
