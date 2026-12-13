"""Canonical planning input for existing dated command owners."""
import hashlib

from roster_core.command_identity import normalize_command_id
from roster_core.daily_assist import canonical_choices, choice_payload


def selection_intent(values, command_id):
    choices = canonical_choices(values)
    seed = hashlib.sha256(("daily-assist-v1\0" + normalize_command_id(command_id)).encode()).hexdigest() if choices else None
    return choices, seed


def selection_payload(values, seed):
    return {"assistChoices": choice_payload(values), "assistGeneration": seed}


class DailySelectionError(ValueError):
    """New selection intent is rejected before calculation or persistence."""


def validate_selection_update(values, schedule, previous=()):
    """New intent cannot manufacture removed or superseded planning history."""
    known = {seat.key for row in schedule.rows for seat in row.seats}
    retained = {value.seat: value for value in previous}
    for value in values:
        if retained.get(value.seat) == value:
            continue
        if value.status != "active" or value.seat not in known:
            raise DailySelectionError("New Assist selections must name an existing date/seat and be active.")


def selection_dates(values):
    from datetime import date
    if (type(values) is not tuple or not 1 <= len(values) <= 366
            or any(type(day) is not date for day in values) or tuple(sorted(set(values))) != values
            or len({day.year if day.month >= 9 else day.year - 1 for day in values}) != 1):
        raise DailySelectionError("Select ordered actual dates within one school year.")
    return values
