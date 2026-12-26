"""Capture dated scheduled service once; never infer completed attendance."""
from collections import defaultdict
from dataclasses import replace
from roster_core.assist_seats import plan_policy, plan_rotation, supervisor_history
from roster_core.ordinary_allocation import OrdinaryAssignmentFact, OrdinaryHistory
from roster_core.ordinary_fairness import ordinary_duty_weight
from roster_core.publication import effective_occupancy, ordinary_contributions
from roster_policy.configurable import BusinessId, ScheduleMode, WeeklyPolicy


def fairness_occupancy(publications, *, session=None):
    """Use effective assignments for fairness, applying recorded non-service."""
    exclusions = _nonservice(session)
    return tuple(item for item in effective_occupancy(publications)
        if (item.schedule_id.value, item.person_id, item.seat.value) not in exclusions)


def _nonservice(session):
    if session is None:
        return frozenset()
    from nicegui_app.services.nonservice_corrections import current_exclusions
    return current_exclusions(session)


def series_for_source(publications, source_id):
    """Match the exact draft or publication, including a withdrawn series under rebuild."""
    return next((item.identity.value for item in publications
                 if source_id == item.source.identity or source_id == item.identity.value), None)


def capture_ordinary_history(publications, *, exclude=None, session=None):
    exclude = getattr(exclude, "value", exclude)
    # The plan being revised is counted from its proposed cells, not its old
    # occupancy. Carry its own corrections across this boundary as well.
    exclusions = _nonservice(session)
    own = tuple((person, cell) for series, person, cell in exclusions if series == exclude)
    current = tuple(item for item in publications if item.identity.value != exclude)
    plans = {item.identity: item.plan for item in current}
    def fact(item):
        policy = plan_policy(plans[item.schedule_id], item.duty_date)
        rule = policy.allocation
        cap = None
        if (item.seat.business is not BusinessId.ASSIST_IN_CHARGE and rule is not None
                and rule.history_window == "rolling_weeks" and rule.max_duties_per_period is not None):
            cap = (rule.rolling_weeks, rule.max_duties_per_period)
        return OrdinaryAssignmentFact(item.schedule_id.value, item.version, item.person_id, item.seat,
                                      ordinary_duty_weight(item.seat.business, policy), cap)

    return OrdinaryHistory(tuple(fact(item) for item in effective_occupancy(current) if item.mode is ScheduleMode.WEEKLY
        and (item.schedule_id.value, item.person_id, item.seat.value) not in exclusions), current_nonservice=own)


def has_published_limits(publications):
    for item in publications:
        if item.status != "published":
            continue
        plan = item.plan
        for ref in (plan.policy_ref, *(ref for _, ref in getattr(plan, "effective_policies", ()))):
            if isinstance(ref.policy, WeeklyPolicy) and (rule := ref.policy.allocation) is not None:
                if rule.history_window == "rolling_weeks" and rule.max_duties_per_period is not None:
                    return True
    return False


def ordinary_history_arguments(plan, publications, *, exclude=None, effective_policies=(), session=None):
    """Recheck other published limits even if the local policy no longer sets one."""
    reference = getattr(plan, "policy_ref", plan)
    if not isinstance(reference.policy, WeeklyPolicy):
        return {}
    policies = (reference.policy, *(item.policy for _, item in
        (effective_policies or getattr(plan, "effective_policies", ()))))
    if (not any(policy.uses_allocation for policy in policies)
            and getattr(plan, "ordinary_history", None) is None and not has_published_limits(publications)):
        return {}
    return {"ordinary_history": capture_ordinary_history(publications, exclude=exclude, session=session)}


def ranking_history_arguments(plan, publications, *, seat=None, exclude=None, session=None):
    """Keep generation evidence frozen and rank new choices against the current ledger."""
    args = ordinary_history_arguments(plan, publications, exclude=exclude, session=session)
    if seat is not None and (seat.business is not BusinessId.ASSIST_IN_CHARGE or seat.duty_date.weekday() != 4):
        return args
    rotation = plan_rotation(plan)
    if rotation is not None:
        # Friday counts earlier published days, including this roster's Monday
        # to Thursday. supervisor_history excludes Friday itself and later duties.
        args["friday_history"] = supervisor_history(
            rotation, fairness_occupancy(publications, session=session), plan.schedule.dates[-1])
    return args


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
