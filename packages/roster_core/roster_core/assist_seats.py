"""Explicit dated Assist seats; no inference from the legacy single-seat map."""
from dataclasses import replace
from datetime import date, timedelta

from roster_policy import AssistAssignmentMode, PrefectRole, SchoolDay
from roster_policy.configurable import BusinessId, ScheduleMode, FRIDAY_FAIR_ORDER, FRIDAY_LIST_ORDER


class AssistOwnershipError(ValueError):
    """Safe, person-free details for a configuration recovery prompt."""
    def __init__(self, seats, *, missing=True):
        self.seats = tuple(seats)
        self.missing = missing
        fields = ", ".join(f"{day + 1}/{seat}" for day, seat in self.seats)
        super().__init__(f"Configure Assist weekday/seat owners before generating: {fields}." if missing else
                         f"Review active, qualified Assist weekday/seat owners: {fields}.")


def assist_settings_for(policy, custom):
    settings = policy.businesses[0]
    if custom is not None and policy.supervisor_rotation is not None:
        # Custom schedules retain the legacy choices for their selected dates.
        return replace(settings, assist_owners=())
    return settings


def plan_policy(plan, duty_date):
    """The frozen policy for an actual day; legacy drafts retain their one policy."""
    references = getattr(plan, 'effective_policies', ())
    if not references:
        return plan.policy_ref.policy
    for day, reference in references:
        if day == duty_date:
            return reference.policy
    raise ValueError('The duty date has no frozen effective policy.')


def plan_rotation(plan, duty_date=None):
    """Resolve a day; the whole-week default is its Friday adjacency rule.

    Ordinary rosters have at most one Friday. A caller spanning several Fridays
    must name the relevant day instead of silently choosing an earlier rule.
    """
    if plan.schedule.mode is not ScheduleMode.WEEKLY or plan.custom is not None:
        return None
    if not getattr(plan, 'effective_policies', ()):
        return plan.policy_ref.policy.supervisor_rotation
    if duty_date is None:
        fridays = [day for day in plan.schedule.dates if day.weekday() == 4]
        if len(fridays) > 1:
            raise ValueError('Choose the actual Friday when resolving several rotation periods.')
        duty_date = fridays[0] if fridays else plan.schedule.dates[-1]
    return plan_policy(plan, duty_date).supervisor_rotation


def supervisor_thursday_friday(rotation, earlier, later, person_id, *, rotation_for_date=None):
    """A listed Friday candidate may also hold this same roster's Thursday Supervisor seat."""
    if earlier.business is not BusinessId.ASSIST_IN_CHARGE or later.business is not BusinessId.ASSIST_IN_CHARGE:
        return False
    first, second = sorted((earlier.duty_date, later.duty_date))
    if first.weekday() != 3 or (second - first).days != 1:
        return False
    if rotation_for_date is not None:
        rotation = rotation_for_date(second)
    return rotation is not None and person_id in rotation.friday_order


def service_training_allows(settings, person_id, day):
    return (settings is None or not settings.training_required or any(
        record.person_id == person_id and record.completed <= day
        and (record.expires is None or day <= record.expires) for record in settings.training_records))


def seat_qualification_failure(person, key, rotation, policy=None):
    if key.business is not BusinessId.ASSIST_IN_CHARGE:
        settings = next((post for post in policy.businesses if post.business == key.business), None) if policy is not None else None
        if not service_training_allows(settings, person.id, key.duty_date):
            return "training"
        eligibility = settings.eligibility if settings is not None else None
        if eligibility is not None:
            allowed = (person.id not in eligibility.excluded_ids
                       and (person.role.value in eligibility.roles or person.id in eligibility.included_ids))
        else:
            allowed = person.role is PrefectRole.STUDY_PREFECT
    elif rotation is not None and key.duty_date.weekday() == 4:
        allowed = person.id in rotation.friday_order
    else:
        allowed = (person.role is PrefectRole.ASSISTANT_HEAD
                   or rotation is not None and key.duty_date.weekday() in range(4)
                   and any(person.id in group for group in rotation.fallback_groups))
    return None if allowed else "role"


def seat_role_allowed(person, key, rotation, policy=None):
    return seat_qualification_failure(person, key, rotation, policy) is None


def supervisor_substitute_rank(rotation, person):
    """Named extra groups follow the existing Assistant Head qualification tier."""
    if person.role is PrefectRole.ASSISTANT_HEAD:
        return 0 if person.id == rotation.preferred_substitute else 1
    return next((index + 2 for index, group in enumerate(rotation.fallback_groups) if person.id in group),
                len(rotation.fallback_groups) + 2)


def supervisor_history(rotation, occupied, friday):
    """Count prior effective allocations of the same stable business."""
    if rotation is None:
        return ()
    pool = set(rotation.friday_order)
    counts = {}
    for item in occupied:
        if item.person_id not in pool or item.seat.business is not BusinessId.ASSIST_IN_CHARGE or item.duty_date >= friday:
            continue
        friday_count, total_count, last = counts.get(item.person_id, (0, 0, None))
        if item.duty_date.weekday() == 4:
            friday_count += 1
            last = max(last or item.duty_date, item.duty_date)
        counts[item.person_id] = (friday_count, total_count + 1, last)
    return tuple((identity, *counts[identity]) for identity in sorted(counts))


def validate_supervisor_history(rotation, history, friday):
    pool = set(rotation.friday_order) if rotation is not None else set()
    if type(history) is not tuple or any(
        type(row) is not tuple or len(row) != 4 or type(row[0]) is not str or row[0] not in pool
        or type(row[1]) is not int or type(row[2]) is not int or not 0 <= row[1] <= row[2] or row[2] == 0
        or (row[3] is not None if row[1] == 0 else
            type(row[3]) is not date or row[3].weekday() != 4 or row[3] >= friday)
        for row in history
    ) or tuple(row[0] for row in history) != tuple(sorted({row[0] for row in history})):
        raise ValueError("Supervisor history requires unique prior counts and Friday dates for the configured pool.")


def friday_ranks(rotation, history):
    counts = {identity: (fridays, total, last.toordinal() if last is not None else 0)
              for identity, fridays, total, last in history}
    pool = rotation.friday_order
    if rotation.friday_priorities == FRIDAY_LIST_ORDER:
        # Continue after the last published Friday still represented in this pool.
        # When an earlier roster had several supervisors, use the last in list order.
        last = max(((counts[person][2], index) for index, person in enumerate(pool)
                    if person in counts and counts[person][2]), default=(0, -1))[1]
        return {person: ((index - last - 1) % len(pool),) for index, person in enumerate(pool)}
    fields = tuple(FRIDAY_FAIR_ORDER.index(key) for key in rotation.friday_priorities)
    result = {}
    for index, person in enumerate(pool):
        values = counts.get(person, (0, 0, 0))
        result[person] = tuple(values[field] for field in fields) + (index,)
    return result


def solve_supervisor_rotation(settings, rotation, history, keys, people, excluded, multiplier,
                              locks, solve, eligible, *, selected_ranks=None):
    owners = {day: identity for day, _, identity in settings.assist_owners}
    directory = {person.id: person for person in people}
    ranks = friday_ranks(rotation, history)
    protected = dict(locks)
    for key in keys:
        person = directory.get(owners.get(key.duty_date.weekday()))
        if key not in protected and person is not None and eligible(person, key, excluded) and all(
            other.id != person.id or abs((other_key.duty_date - key.duty_date).days) > 1
            or supervisor_thursday_friday(rotation, other_key, key, person.id)
            for other_key, other in protected.items()
        ):
            protected[key] = person

    def preference(key, person, load):
        if key.duty_date.weekday() == 4:
            return ranks[person.id]
        return (supervisor_substitute_rank(rotation, person),)

    selected, reasons = solve(keys, people, excluded, multiplier, locked=protected, preference=preference,
                              rotation=rotation, selected_ranks=selected_ranks)
    return {key: person for key, person in selected.items() if key in keys}, reasons


def missing_assist_seats(settings, required):
    """Open weekday/seat pairs that cannot inherit a fixed owner."""
    if settings.capacity <= 1 and not settings.assist_owners:
        return ()
    known = {(day, seat) for day, seat, _ in settings.assist_owners}
    return tuple(sorted({(key.duty_date.weekday(), key.seat_index) for key in required} - known))


def configured_owners(settings, required):
    missing = missing_assist_seats(settings, required)
    if missing:
        raise AssistOwnershipError(missing)
    owners = {(day, seat): identity for day, seat, identity in settings.assist_owners}
    return {key: owners[(key.duty_date.weekday(), key.seat_index)] for key in required} if owners else {}


def solve_assist_seats(settings, keys, people, excluded, multiplier, mode, locks, solve, eligible, *,
                       choices=None, generation_seed=None, selected_ranks=None):
    choices = choices or {}
    owners = configured_owners(settings, [key for key in keys if key not in choices])
    directory = {person.id: person for person in people}
    for key, identity in owners.items():
        person = directory.get(identity)
        from .effective_availability import available_on
        if person is None or person.role is not PrefectRole.ASSISTANT_HEAD or not available_on(person, key.duty_date):
            raise AssistOwnershipError(((key.duty_date.weekday(), key.seat_index),), missing=False)
    fixed_mode = mode is AssistAssignmentMode.LEGACY_FIXED_WEEKDAY
    def preference(key, person, load):
        # Keep fixed owners first; otherwise prefer a different available AHP
        # before giving another non-consecutive duty to someone already used.
        return (int(fixed_mode and key in owners and person.id != owners[key]), int(load[person.id] > 0))
    protected = dict(locks)
    if fixed_mode:
        for key, identity in owners.items():
            person = directory[identity]
            if key not in locks and eligible(person, key, excluded) and all(
                    other.id != identity or abs((other_key.duty_date - key.duty_date).days) > 1
                    for other_key, other in protected.items()):
                protected[key] = person
    def tie_break(key, person):
        from .generator import _rotation_rank
        choice = choices.get(key)
        return (_rotation_rank(f"{generation_seed}:{key.value}", SchoolDay(key.duty_date.weekday()), person.id)
                if choice is not None and choice.mode == "random" else 0)
    extra = {"tie_break": tie_break} if choices else {}
    selected, reasons = solve(keys, people, excluded, multiplier, locked=protected, preference=preference,
                              selected_ranks=selected_ranks, **extra)
    if reasons and protected != locks:
        # Leave substitution may need another owner to move; explicit locks
        # remain hard. Both searches retain the existing finite work budget.
        revised_ranks = {}
        revised, revised_reasons = solve(keys, people, excluded, multiplier, locked=locks, preference=preference,
                                         selected_ranks=revised_ranks, **extra)
        if len(revised) > len(selected):
            if selected_ranks is not None:
                selected_ranks.clear()
                selected_ranks.update(revised_ranks)
            return revised, revised_reasons
    return selected, reasons


def solve_effective_assist(policy_for_date, history_for_date, keys, people, excluded, multiplier,
                           mode, locks, solve, eligible, *, choices=None, generation_seed=None,
                           previous_assist=None, selected_ranks=None):
    """One whole-week Assist decision with per-date owners and Friday candidates.

    Unchanged Assist configurations use their existing whole-week algorithm.
    Mixed configurations share one search and load counter; no policy segment
    can forget an assignment made before its effective date.
    """
    from collections import defaultdict
    from .generator import (_assist_schedule, _find_unique_weekday_matching,
                            _find_nonconsecutive_weekday_schedule, _rotation_rank, RosterGenerationError)
    from .effective_availability import available_on

    keys = sorted(keys, key=lambda key: key.value)
    if not keys:
        return {}, {}
    choices = choices or {}
    previous_assist = dict(previous_assist or {})
    policies = {key.duty_date: policy_for_date(key.duty_date) for key in keys}
    settings = {key: policies[key.duty_date].businesses[0] for key in keys}
    rotations = {day: policy.supervisor_rotation for day, policy in policies.items()}
    rotation_for_date = lambda day: policy_for_date(day).supervisor_rotation
    for key, choice in choices.items():
        if key in settings and choice.mode == 'random' and rotations[key.duty_date] is not None:
            raise ValueError('Random Assist choices cannot replace the effective Supervisor rotation.')

    first = settings[keys[0]]
    common_settings = all((item.capacity, item.assist_owners) == (first.capacity, first.assist_owners)
                          for item in settings.values())
    common_rotation = all(value == rotations[keys[0].duty_date] for value in rotations.values())
    rotation = rotations[keys[0].duty_date]
    friday = next((key.duty_date for key in keys if key.duty_date.weekday() == 4), None)
    weeks = {key.duty_date-timedelta(days=key.duty_date.weekday()) for key in keys}
    if common_settings and common_rotation and len(weeks) == 1:
        if rotation is not None:
            return solve_supervisor_rotation(first, rotation, history_for_date(friday) if friday else (),
                keys, people, excluded, multiplier, locks, solve, eligible, selected_ranks=selected_ranks)
        if first.capacity > 1 or first.assist_owners:
            return solve_assist_seats(first, keys, people, excluded, multiplier, mode, locks, solve, eligible,
                                     choices=choices, generation_seed=generation_seed, selected_ranks=selected_ranks)
        leave_days = defaultdict(set)
        for person in people:
            for key in keys:
                if not eligible(person, key, excluded):
                    leave_days[person.id].add(SchoolDay(key.duty_date.weekday()))
        fixed_week = {SchoolDay(key.duty_date.weekday()): locks[key] for key in keys if key in locks}
        try:
            selected = _assist_schedule(list(people), mode=mode, leave_days=leave_days,
                history_priority_multiplier=multiplier, rotation_key=next(iter(weeks)).isoformat(),
                previous_assist_assignments=previous_assist,
                scheduled_days=tuple(SchoolDay(key.duty_date.weekday()) for key in keys), locked=fixed_week,
                allow_unstaffed=not any(choice.mode == 'fixed' for choice in choices.values()),
                candidate_prefects=[replace(person, available_days=frozenset(
                    SchoolDay(key.duty_date.weekday()) for key in keys if eligible(person, key, excluded))) for person in people],
                override_days=frozenset(SchoolDay(key.duty_date.weekday()) for key in keys if key in choices),
                choice_seed=generation_seed)
        except RosterGenerationError:
            if any(choice.mode == 'fixed' for choice in choices.values()):
                raise ValueError('Fixed Assist choices cannot form a feasible complete schedule.')
            selected = fixed_week
        assigned = {key: selected[SchoolDay(key.duty_date.weekday())] for key in keys
                    if SchoolDay(key.duty_date.weekday()) in selected}
        reasons = {key: ('assist_constraints_require_review' if any(eligible(person,key,excluded) for person in people)
                         else 'no_eligible_person') for key in keys if key not in assigned}
        return assigned, reasons

    directory = {person.id: person for person in people}
    fixed_mode = mode is AssistAssignmentMode.LEGACY_FIXED_WEEKDAY
    owners, legacy_keys = {}, []
    ranks = {day: friday_ranks(value, history_for_date(day)) for day,value in rotations.items()
             if day.weekday() == 4 and value is not None}
    for key in keys:
        if key in choices:
            continue
        item, rotation = settings[key], rotations[key.duty_date]
        if rotation is not None:
            if key.duty_date.weekday() != 4:
                owners.update(configured_owners(item, [key]))
        elif item.capacity > 1 or item.assist_owners:
            selected = configured_owners(item, [key])
            for owned_key, identity in selected.items():
                person = directory.get(identity)
                if person is None or person.role is not PrefectRole.ASSISTANT_HEAD or not available_on(person, owned_key.duty_date):
                    raise AssistOwnershipError(((owned_key.duty_date.weekday(), owned_key.seat_index),), missing=False)
            owners.update(selected)
        elif fixed_mode:
            legacy_keys.append(key)
    if legacy_keys:
        # Derive owners only for dates still governed by the legacy rule. A
        # newly rotated Friday must not require a legacy Friday assistant.
        weekdays = {SchoolDay(key.duty_date.weekday()) for key in legacy_keys}
        assistants = [person for person in people if person.role is PrefectRole.ASSISTANT_HEAD]
        explicit = {}
        for person in assistants:
            code = str(person.fixed_general_duty or 'NONE').strip().upper()
            if code == 'NONE':
                continue
            if code not in SchoolDay.__members__:
                raise ValueError('Invalid fixed Assist weekday.')
            day = SchoolDay[code]
            if day not in weekdays:
                continue
            if day in explicit or day not in person.available_days:
                raise ValueError('Review the fixed Assist owners for the effective legacy dates.')
            explicit[day] = person
        explicit_ids = {person.id for person in explicit.values()}
        candidates = {day: [explicit[day]] if day in explicit else sorted(
            (person for person in assistants if day in person.available_days),
            key=lambda person: (person.id in explicit_ids, person.id, person.name)) for day in weekdays}
        canonical = _find_unique_weekday_matching(candidates)
        if canonical is None:
            canonical = _find_nonconsecutive_weekday_schedule(candidates, canonical=None,
                history_priority_multiplier=0.0, rotation_key='legacy-canonical', previous_assist_assignments={})
        canonical = canonical or explicit
        owners.update({key: canonical[SchoolDay(key.duty_date.weekday())].id for key in legacy_keys
                       if SchoolDay(key.duty_date.weekday()) in canonical})

    protected = dict(locks)
    for key, identity in owners.items():
        person = directory.get(identity)
        if ((fixed_mode or rotations[key.duty_date] is not None) and key not in protected
                and person is not None and eligible(person, key, excluded) and all(
                    other.id != identity or abs((other_key.duty_date-key.duty_date).days) > 1
                    or supervisor_thursday_friday(None, other_key, key, identity, rotation_for_date=rotation_for_date)
                    for other_key, other in protected.items())):
            protected[key] = person

    def preference(key, person, load):
        rotation = rotations[key.duty_date]
        if rotation is not None:
            return ranks[key.duty_date][person.id] if key.duty_date.weekday() == 4 else (supervisor_substitute_rank(rotation, person),)
        if fixed_mode:
            return (int(key in owners and person.id != owners[key]), int(load[person.id] > 0))
        day = SchoolDay(key.duty_date.weekday())
        choice = choices.get(key)
        rotation_key = (f'{generation_seed}:{key.value}' if choice is not None and choice.mode == 'random'
                        else (key.duty_date - timedelta(days=key.duty_date.weekday())).isoformat())
        # Keep legacy flexible priorities after distinct-person coverage:
        # history, avoiding last week's same weekday, then stable rotation.
        return (int(load[person.id] > 0), multiplier * person.history_weight,
                int(previous_assist.get(day) == person.id), _rotation_rank(rotation_key, day, person.id))

    def tie_break(key, person):
        choice = choices.get(key)
        return (_rotation_rank(f'{generation_seed}:{key.value}', SchoolDay(key.duty_date.weekday()), person.id)
                if choice is not None and choice.mode == 'random' else 0)

    options = dict(preference=preference, rotation_for_date=rotation_for_date)
    if choices:
        options['tie_break'] = tie_break
    chosen, reasons = solve(keys, people, excluded, multiplier, locked=protected, selected_ranks=selected_ranks, **options)
    if reasons and protected != locks:
        revised_ranks = {}
        alternative, missing = solve(keys, people, excluded, multiplier, locked=locks, selected_ranks=revised_ranks, **options)
        if len(alternative) > len(chosen):
            if selected_ranks is not None:
                selected_ranks.clear()
                selected_ranks.update(revised_ranks)
            chosen, reasons = alternative, missing
    return {key: person for key,person in chosen.items() if key in settings}, reasons
