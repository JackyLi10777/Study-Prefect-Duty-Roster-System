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
    return _counted(effective_occupancy(publications), _nonservice(session))


def _counted(occupied, exclusions):
    return tuple(item for item in occupied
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
    current = tuple(item for item in publications if item.identity.value != exclude)
    exclusions = _nonservice(session)
    counted = _counted(effective_occupancy(current), exclusions)
    return _history(current, counted, _own_corrections(exclusions, exclude))


def _own_corrections(exclusions, exclude):
    # Revisions count proposed cells instead of old occupancy, with the same corrections.
    return tuple((person, cell) for series, person, cell in exclusions if series == exclude)


def _history(current, counted, own=()):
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

    return OrdinaryHistory(tuple(fact(item) for item in counted if item.mode is ScheduleMode.WEEKLY),
                           current_nonservice=own)


class PublishedDuties:
    """One read of occupancy and corrections for a single weekly roster operation."""

    def __init__(self, publications, session):
        self.occupied = effective_occupancy(publications)
        self.exclusions = _nonservice(session)
        self.counted = _counted(self.occupied, self.exclusions)
        self.history = _history(publications, self.counted)

    def excluding(self, publications, exclude):
        if exclude is None:
            return self.history
        key = getattr(exclude, "value", exclude)
        own = _own_corrections(self.exclusions, key)
        if any(item.identity.value == key and item.plan.occupancy_exceptions for item in publications):
            # Removing a grant requires verifying the remaining publications on their own.
            others = tuple(item for item in publications if item.identity.value != key)
            return _history(others, _counted(effective_occupancy(others), self.exclusions), own)
        return OrdinaryHistory(tuple(fact for fact in self.history.facts if fact.publication_id != key),
                               current_nonservice=own)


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


def ordinary_history_arguments(plan, publications, *, exclude=None, effective_policies=(), session=None, duties=None):
    """Recheck other published limits even if the local policy no longer sets one."""
    reference = getattr(plan, "policy_ref", plan)
    if not isinstance(reference.policy, WeeklyPolicy):
        return {}
    policies = (reference.policy, *(item.policy for _, item in
        (effective_policies or getattr(plan, "effective_policies", ()))))
    if not any(policy.uses_allocation for policy in policies) and not has_published_limits(publications):
        # Default ranking already has each person's past totals. Carry only this
        # roster's corrections, including an empty replacement after withdrawal.
        own = ()
        if exclude is not None:
            exclusions = duties.exclusions if duties is not None else _nonservice(session)
            own = _own_corrections(exclusions, getattr(exclude, "value", exclude))
        if not own and getattr(plan, "ordinary_history", None) is None:
            return {}
        return {"ordinary_history": OrdinaryHistory((), current_nonservice=own)}
    history = (duties.excluding(publications, exclude) if duties is not None
               else capture_ordinary_history(publications, exclude=exclude, session=session))
    return {"ordinary_history": history}


def ranking_history_arguments(plan, publications, *, seat=None, exclude=None, session=None, duties=None):
    """Keep generation evidence frozen and rank new choices against the current ledger."""
    args = ordinary_history_arguments(plan, publications, exclude=exclude, session=session, duties=duties)
    if seat is not None and (seat.business is not BusinessId.ASSIST_IN_CHARGE or seat.duty_date.weekday() != 4):
        return args
    rotation = plan_rotation(plan)
    if rotation is not None:
        # Friday counts earlier published days, including this roster's Monday
        # to Thursday. supervisor_history excludes Friday itself and later duties.
        counted = duties.counted if duties is not None else fairness_occupancy(publications, session=session)
        args["friday_history"] = supervisor_history(rotation, counted, plan.schedule.dates[-1])
    return args


def ordinary_publication_totals(publications, *, session=None):
    return ordinary_totals(capture_ordinary_history(publications, session=session))


def ordinary_totals(history):
    totals = defaultdict(lambda: [0.0, 0])
    for fact in history.facts:
        totals[fact.person_id][0] += fact.workload_weight
        totals[fact.person_id][1] += 1
    return totals


def fairness_contributions(publications, *, session=None):
    """Keep published sources inspectable while applying explicit nonservice corrections."""
    publications = tuple(publications)
    history = capture_ordinary_history(publications, session=session)
    retained = {(item.publication_id, item.person_id, item.seat) for item in history.facts}
    totals = ordinary_totals(history)
    return tuple(replace(item, points=totals[item.person_id][0], duty_count=totals[item.person_id][1],
        sources=tuple(source for source in item.sources
            if (source.schedule_id.value, source.person_id, source.seat) in retained))
        for item in ordinary_contributions(publications) if item.person_id in totals)
