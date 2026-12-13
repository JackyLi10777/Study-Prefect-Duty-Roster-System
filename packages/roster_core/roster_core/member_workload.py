"""Version-bound private before/after context, never a fairness write/ceiling."""
from collections import defaultdict
from datetime import date

from roster_policy.configurable import parse_business_id
from roster_policy.configurable import BusinessId, TimeWindow
from .ordinary_fairness import ORDINARY_WEIGHT_RULE, ordinary_duty_weight
from .assist_seats import plan_policy


def assignment_weight(plan, item):
    """Resolve a proposal assignment against its exact frozen, actual-date policy."""
    return ordinary_duty_weight(parse_business_id(item['post']),
        plan_policy(plan, date.fromisoformat(item['date'])))


def affected_workload(before, after, *, mode: str, basis: str = "publication_proposal", weight_for_assignment=None):
    """Only the listed assignments: not yearly totals, attendance or eligibility.

    Services supply their validated, exact proposal assignments. Capture the
    current ordinary weighting rule in new proposal evidence; consumers must
    not recompute historical context with later weights or global times.
    """
    if mode != "weekly" or basis not in {"publication_proposal", "draft_intent"}:
        raise ValueError("Workload context requires an explicit supported scope.")
    if not isinstance(before, (list, tuple)) or not isinstance(after, (list, tuple)) or len(before) != len(after):
        raise ValueError("Compare complete before/after assignments, not one half of an exchange.")
    names, dates, totals, keys = {}, set(), [], []
    policy_weighted = False
    for assignments in (before, after):
        by_person = defaultdict(lambda: {"duties": 0, "minutes": 0, "ordinaryPoints": 0.0})
        occupied = set()
        for item in assignments:
            if type(item) is not dict or type(item.get("personId")) is not str or not item["personId"] or not item.get("name"):
                raise ValueError("Workload context requires assigned people and published names.")
            key = (item.get("scheduleId", ""), date.fromisoformat(item["date"]), parse_business_id(item["post"]), item["seatIndex"])
            if type(item["seatIndex"]) is not int or item["seatIndex"] < 1 or key in occupied:
                raise ValueError("Workload context contains an invalid or duplicate assignment.")
            occupied.add(key)
            dates.add(item["date"])
            names[item["personId"]] = item["name"]
            row = by_person[item["personId"]]
            row["duties"] += 1
            row["minutes"] += TimeWindow(item["serviceStart"], item["serviceEnd"]).minutes
            default = ordinary_duty_weight(key[2])
            weight = default if weight_for_assignment is None else weight_for_assignment(item)
            policy_weighted |= weight != default
            row["ordinaryPoints"] += weight
        totals.append(by_person)
        keys.append(occupied)
    if keys[0] != keys[1]:
        raise ValueError("Workload comparison cannot add a phantom duty or hide a removed seat.")
    people = []
    for identity in sorted(names):
        old, new = totals[0][identity], totals[1][identity]
        people.append({"personId": identity, "name": names[identity], "before": dict(old), "after": dict(new),
            "delta": {field: new[field]-old[field] for field in old}})
    return {"contractVersion": 1, "scope": "affected_assignments_only", "basis": basis, "mode": mode,
        "ordinaryWeightRule": "ordinary-post-policy-weights-v2" if policy_weighted else ORDINARY_WEIGHT_RULE,
        "dates": sorted(dates), "people": people,
        "changesWorkload": any(any(person["delta"].values()) for person in people)}


def with_workload(proposal, *, weight_for_assignment=None):
    """Enrich a newly validated regular proposal before its fingerprint/consent."""
    return {**proposal, "workload": affected_workload(proposal["before"], proposal["after"], mode="weekly",
                                                     weight_for_assignment=weight_for_assignment)}
