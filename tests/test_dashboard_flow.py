from datetime import date

import pytest

from nicegui_app.ui.dashboard_flow import resolve_dashboard_next_action


WEEK = date(2026, 9, 7)


def week(status, *, start=WEEK, identifier=42):
    return {"id": identifier, "weekStart": start, "status": status, "version": 3}


@pytest.mark.parametrize("status,action,path,tone", [
    (None, "create_draft", "/rosters?week=2026-09-07", "action"),
    ("withdrawn", "create_draft", "/rosters?week=2026-09-07", "attention"),
    ("draft", "flow_open_draft", "/rosters/42", "action"),
    ("published", "flow_open_published", "/rosters/42", "stable"),
])
def test_next_action_follows_only_the_selected_week(status, action, path, tone):
    result = resolve_dashboard_next_action(
        has_prefects=True, week_start=WEEK,
        selected_week=week(status) if status else None,
    )
    assert (result.action_key, result.destination, result.tone) == (action, path, tone)
    assert "/adjustments" not in result.destination


@pytest.mark.parametrize("status", [None, "draft", "published", "withdrawn"])
def test_empty_directory_always_leads_to_people(status):
    result = resolve_dashboard_next_action(
        has_prefects=False, week_start=WEEK,
        selected_week=week(status) if status else None,
    )
    assert result.destination == "/prefects"
    assert result.status_key == "flow_directory_ready"


@pytest.mark.parametrize("start", [date(2026, 8, 31), date(2026, 9, 14)])
@pytest.mark.parametrize("status", ["draft", "published", "withdrawn"])
def test_previous_or_future_history_never_selects_the_primary_flow(start, status):
    result = resolve_dashboard_next_action(
        has_prefects=True, week_start=WEEK, selected_week=None,
        latest_week=week(status, start=start),
    )
    assert result.destination == "/rosters?week=2026-09-07"
    assert result.status_key == "dashboard_no_active_week"
    assert result.action_key == "create_draft"
