"""Read-only candidate decisions; the write validator remains authoritative."""
from dataclasses import dataclass
from collections import defaultdict
from roster_policy.configurable import BusinessId, ScheduleMode
from .assist_seats import friday_ranks, plan_policy, plan_rotation, seat_qualification_failure, supervisor_thursday_friday, supervisor_substitute_rank
from .models import Prefect
from .effective_availability import available_for_seat, membership_allows_date


@dataclass(frozen=True)
class ExcludedCandidate:
    person: Prefect
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class CandidateReview:
    eligible: tuple[Prefect, ...]
    excluded: tuple[ExcludedCandidate, ...]
    ranking_evidence: tuple[tuple[str, tuple[tuple[str, int | float | None], ...]], ...] = ()


def review_candidates(draft, seat, *, people=None, leaves=None, occupied=None, ordinary_history=None, friday_history=None,
                      published=False):
    from .dated_draft import _people, _pairs, _commitments, validate_draft, DraftError
    from .cp_draft import CpDraft, validate_cp_draft
    cp = isinstance(draft, CpDraft)
    (validate_cp_draft if cp else validate_draft)(draft)
    if not any(cell.key == seat and cell.state in {"assigned", "vacant"} for cell in draft.cells):
        raise DraftError("Choose an open date and seat.")
    rotation = plan_rotation(draft, seat.duty_date)
    has_rotation = any(plan_rotation(draft, day) is not None for day in draft.schedule.dates)
    directory = _people(draft.people if people is None else people, weekly_rules=not cp and not has_rotation)
    leaves = set(_pairs(draft.leaves if leaves is None else leaves, directory, draft.schedule.dates, "Leave"))
    occupied = _commitments(draft.occupied if occupied is None else occupied, directory, draft.schedule.dates,
                            adjacent=not cp and draft.custom is not None)
    commitments, assigned = defaultdict(list), defaultdict(list)
    from .ordinary_allocation import context_for_plan
    allocation = None if cp else context_for_plan(draft, ordinary_history)
    by_id = {person.id: person for person in directory}
    assignments = {cell.key: by_id[cell.prefect_id] for cell in draft.cells
                   if cell.key != seat and cell.state == "assigned" and cell.prefect_id in by_id}
    for item in occupied:
        commitments[item.person_id].append(item)
    for cell in draft.cells:
        if cell.key != seat and cell.state == "assigned":
            assigned[cell.prefect_id].append(cell.key)
    allowed, excluded = [], []
    policy = None if cp else plan_policy(draft, seat.duty_date)
    for person in directory:
        reasons = []
        if not cp:
            qualification = seat_qualification_failure(person, seat, rotation, policy)
            if qualification:
                reasons.append(qualification)
        if any(item.duty_date == seat.duty_date and item.scheduling_paused for item in person.dated_availability or ()):
            reasons.append("scheduling_paused")
        elif not membership_allows_date(person, seat.duty_date):
            reasons.append("membership")
        elif not available_for_seat(person, seat, draft.schedule, rule_profile="cp" if cp else "weekly"):
            reasons.append("weekday")
        if (person.id, seat.duty_date) in leaves:
            reasons.append("leave")
        from .external_duties import conflicts
        if conflicts(person, seat, draft.schedule):
            reasons.append("external_overlap")
        if any(item.duty_date == seat.duty_date for item in commitments[person.id]):
            reasons.append("occupied")
        if not cp and any(item.mode is ScheduleMode.WEEKLY and abs((item.duty_date - seat.duty_date).days) == 1
                          for item in commitments[person.id]):
            reasons.append("adjacent_occupied")
        if any(seat.duty_date == key.duty_date for key in assigned[person.id]):
            reasons.append("same_day")
        if not cp and any(abs((key.duty_date - seat.duty_date).days) == 1
                          and not supervisor_thursday_friday(rotation, key, seat, person.id,
                              rotation_for_date=lambda day: plan_rotation(draft, day)) for key in assigned[person.id]):
            reasons.append("adjacent_day")
        if allocation is not None:
            reasons.extend(allocation.adding_violations(seat, person, assignments))
        if reasons:
            excluded.append(ExcludedCandidate(person, tuple(reasons)))
        else:
            allowed.append(person)
    active = {person.id for person in directory}
    excluded.extend(ExcludedCandidate(person, ("inactive",)) for person in draft.people if person.id not in active)
    ranks = (friday_ranks(rotation, draft.supervisor_history if friday_history is None else friday_history) if rotation is not None
             and seat.business is BusinessId.ASSIST_IN_CHARGE and seat.duty_date.weekday() == 4 else {})
    fixed = {person: index for index, person in enumerate(policy.fixed_candidates(seat))} if policy is not None else {}
    evidence = {}
    ordered = allocation.rotation(seat) if allocation is not None else None
    settings = allocation.settings(seat) if allocation is not None else None
    def rank(person):
        preference = (fixed.get(person.id, len(fixed)),) if fixed else ()
        facts = []
        if person.id in fixed:
            facts.append(("fixed_priority", fixed[person.id]))
        if seat.business is not BusinessId.ASSIST_IN_CHARGE and (ordered is not None or settings is not None):
            score = allocation.rank(seat, person, assignments, published=published)
            if ordered is not None:
                facts.append(("rotation_priority", score[0] + 1 if person.id in ordered[1] else None))
            elif not facts:
                for criterion, value in zip(settings.priorities, score):
                    if criterion in {"workload", "duties"}:
                        facts.append((criterion, value))
                    elif criterion == "same_service_experience":
                        facts.append((criterion, -value))
                    elif criterion == "mentoring_support" and value == 0:
                        facts.append((criterion, 1))
            evidence[person.id] = tuple(facts)
            return (*preference, *score)
        if ranks:
            score = ranks[person.id]
            evidence[person.id] = tuple((criterion, value + 1 if criterion == "rotation_priority" else value)
                                        for criterion, value in zip(rotation.friday_priorities, score))
            return score
        fairness = person.history_weight, person.history_duties, person.id
        if not facts and not cp:
            facts.extend((("past_points", person.history_weight), ("past_duties", person.history_duties)))
        evidence[person.id] = tuple(facts)
        if rotation is not None and seat.business is BusinessId.ASSIST_IN_CHARGE:
            return (supervisor_substitute_rank(rotation, person), *fairness)
        return (*preference, *fairness)

    ordered_people = tuple(sorted(allowed, key=rank))
    return CandidateReview(ordered_people, tuple(sorted(excluded, key=lambda item: (item.person.name, item.person.id))),
                           tuple((person.id, evidence[person.id]) for person in ordered_people if evidence[person.id]))
