"""Pure next-action selection for the Dashboard's selected roster week."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
import re


@dataclass(frozen=True)
class DashboardNextAction:
    status_key: str
    tone: str
    action_key: str
    destination: str
    icon: str


def resolve_dashboard_next_action(
    *,
    has_prefects: bool,
    week_start: date,
    selected_week: Mapping[str, object] | None,
    latest_week: Mapping[str, object] | None = None,
) -> DashboardNextAction:
    """Use the generation page's exact week, never an unrelated latest roster.

    The current dated projection includes explicit withdrawals and rebuilds.
    A legacy history fallback is accepted only for this same week and only
    when the caller has no selected-week record.
    """
    if week_start.weekday() != 0:
        raise ValueError("The Dashboard roster week must start on a Monday.")
    if not has_prefects:
        return DashboardNextAction(
            "flow_directory_ready", "attention", "open_prefects", "/prefects", "groups"
        )

    planner = f"/rosters?week={week_start.isoformat()}"
    record = selected_week
    if (record is None and latest_week is not None
            and str(latest_week.get("weekStart")) == week_start.isoformat()
            and latest_week.get("status") == "withdrawn"):
        record = latest_week
    if record is None or str(record.get("weekStart")) != week_start.isoformat():
        return DashboardNextAction(
            "dashboard_no_active_week", "action", "create_draft", planner, "edit_calendar"
        )
    status = record.get("status")
    if status == "withdrawn":
        return DashboardNextAction(
            "withdrawn", "attention", "create_draft", planner, "edit_calendar"
        )
    if status not in {"draft", "published"}:
        raise ValueError("Unknown Dashboard roster status.")
    roster_id = record.get("id")
    legacy = type(roster_id) is int and roster_id > 0
    dated = type(roster_id) is str and re.fullmatch(r"(?:DRAFT|ROSTER)-[0-9a-f]{32}", roster_id) is not None
    if not legacy and not dated:
        raise ValueError("The Dashboard requires a valid roster identifier.")
    if status == "draft":
        return DashboardNextAction(
            "flow_draft_ready", "action", "flow_open_draft", f"/rosters/{roster_id}", "fact_check"
        )
    return DashboardNextAction(
        "published", "stable", "flow_open_published", f"/rosters/{roster_id}", "description"
    )
