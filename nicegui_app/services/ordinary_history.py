"""Capture dated scheduled service once; never infer completed attendance."""
from collections import defaultdict
from dataclasses import replace
from roster_core.assist_seats import plan_policy
from roster_core.ordinary_allocation import OrdinaryAssignmentFact, OrdinaryHistory
from roster_core.ordinary_fairness import ordinary_duty_weight
from roster_core.publication import effective_occupancy, ordinary_contributions
from roster_policy.configurable import ScheduleMode


def fairness_occupancy(publications, *, session=None):
    """Use effective assignments for fairness, applying recorded non-service."""
    occupied = effective_occupancy(publications)
    if session is None:
        return occupied
    from nicegui_app.services.nonservice_corrections import current_exclusions
    exclusions = current_exclusions(session)
    return tuple(item for item in occupied
        if (item.schedule_id.value, item.person_id, item.seat.value) not in exclusions)


def capture_ordinary_history(publications, *, exclude=None, session=None):
    exclude = getattr(exclude, "value", exclude)
    current = tuple(item for item in publications if item.identity.value != exclude)
    plans = {item.identity: item.plan for item in current}
    return OrdinaryHistory(tuple(OrdinaryAssignmentFact(
        item.schedule_id.value, item.version, item.person_id, item.seat,
        ordinary_duty_weight(item.seat.business, plan_policy(plans[item.schedule_id], item.duty_date)))
        for item in fairness_occupancy(current, session=session) if item.mode is ScheduleMode.WEEKLY))


def ordinary_history_arguments(plan, publications, *, exclude=None, effective_policies=(), session=None):
    """Retain legacy inputs unless this document/date explicitly adopts allocation."""
    reference = getattr(plan, "policy_ref", plan)
    policies = (reference.policy, *(item.policy for _, item in
        (effective_policies or getattr(plan, "effective_policies", ()))))
    if not any(getattr(policy, "uses_allocation", False) for policy in policies):
        return {}
    return {"ordinary_history": capture_ordinary_history(publications, exclude=exclude, session=session)}


def ordinary_publication_totals(publications, *, session=None):
    totals = defaultdict(lambda: [0.0, 0])
    for fact in capture_ordinary_history(publications, session=session).facts:
        totals[fact.person_id][0] += fact.workload_weight
        totals[fact.person_id][1] += 1
    return totals


def fairness_contributions(publications, *, session=None):
    """Keep published sources inspectable while applying explicit nonservice corrections."""
    publications = tuple(publications)
    facts = capture_ordinary_history(publications, session=session).facts
    retained = {(item.publication_id, item.person_id, item.seat) for item in facts}
    totals = defaultdict(lambda: [0.0, 0])
    for item in facts:
        totals[item.person_id][0] += item.workload_weight
        totals[item.person_id][1] += 1
    return tuple(replace(item, points=totals[item.person_id][0], duty_count=totals[item.person_id][1],
        sources=tuple(source for source in item.sources
            if (source.schedule_id.value, source.person_id, source.seat) in retained))
        for item in ordinary_contributions(publications) if item.person_id in totals)
