"""Explicit partial attribution of manual baselines, never published service.

The identity-correction transaction owns authorization, version-bound review,
audit, notifications and recovery. No ledger entry or historical roster changes.
"""
from decimal import Decimal, InvalidOperation
from nicegui_app.persistence.models import TeamMembershipRecord
from nicegui_app.services.workflow_types import WorkflowConflictError

FIELDS = ("history_weight_anchor", "history_duties_anchor", "history_weight", "history_duties")


def preview(before, target, values):
    required = {"targetId", "teamId", "yearStart", "weight", "duties"}
    if (set(values) != required or type(values["teamId"]) is not str or not values["teamId"]
            or type(values["yearStart"]) is not int or not 1 <= values["yearStart"] <= 9998
            or type(values["weight"]) not in {int, float, str} or type(values["duties"]) is not int
            or not 0 <= values["duties"] <= 2**63-1):
        raise ValueError("Select an explicit team/year and non-negative baseline amounts.")
    try:
        weight = Decimal(str(values["weight"]))
    except InvalidOperation as error:
        raise ValueError("Supply a finite baseline weight with at most four decimal places.") from error
    if not weight.is_finite() or weight < 0 or weight.as_tuple().exponent < -4:
        raise ValueError("Supply a finite baseline weight with at most four decimal places.")
    if not weight and not values["duties"]:
        raise ValueError("Select a non-zero baseline amount to attribute.")
    rows = []
    for side in (before, target):
        matches = [row for row in side["memberships"] if row["team_id"] == values["teamId"] and row["year_start"] == values["yearStart"]]
        if len(matches) != 1:
            return {"blockers": ["matching_fairness_memberships_required"], "effects": []}
        rows.append(matches[0])
    if weight > Decimal(str(rows[0]["history_weight_anchor"])) or values["duties"] > rows[0]["history_duties_anchor"]:
        return {"blockers": ["manual_baseline_amount_exceeded"], "effects": []}
    effects = []
    for row, sign in zip(rows, (-1, 1), strict=True):
        after = {key: (float(Decimal(str(row[key])) + sign*weight) if "weight" in key
                      else row[key] + sign*values["duties"]) for key in FIELDS}
        if (any(not Decimal(str(amount)).is_finite() or amount < 0 for amount in after.values())
                or after["history_duties"] > 2**63-1 or after["history_duties_anchor"] > 2**63-1):
            return {"blockers": ["manual_baseline_balance_invalid"], "effects": []}
        effects.append({"membershipId": row["membership_id"], "personId": row["person_id"],
            "membershipVersion": row["membership_version"], "before": {key: row[key] for key in FIELDS}, "after": after})
    return {"blockers": [], "effects": effects, "teamId": values["teamId"], "yearStart": values["yearStart"],
        "weight": float(weight), "duties": values["duties"], "publishedServiceUnchanged": True,
        "ledgerEntriesUnchanged": True, "accountsAndQualificationsUnchanged": True}


def store(workflow, session, review):
    if review["blockers"] or len(review["effects"]) != 2:
        raise WorkflowConflictError("Review both baseline memberships before attribution.")
    workflow._assert_fairness_reconciled(session)
    for effect in review["effects"]:
        row = session.get(TeamMembershipRecord, effect["membershipId"])
        if (row is None or row.person_id != effect["personId"] or row.team_id != review["teamId"]
                or row.year_start != review["yearStart"] or row.membership_version != effect["membershipVersion"]
                or any(getattr(row, key) != effect["before"][key] for key in FIELDS)):
            raise WorkflowConflictError("The reviewed manual baseline changed. Nothing was attributed.")
        for key, value in effect["after"].items():
            setattr(row, key, value)
        row.membership_version += 1
    session.flush()
    workflow._assert_fairness_reconciled(session)
