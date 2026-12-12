"""Small CP creation form contract; calculations and eligibility stay in the core."""
from datetime import date
import re

from roster_core.cp_draft import CpPolicyRevision
from roster_policy.configurable import CpPolicy, TimeWindow, default_cp_policy
from nicegui_app.services.custom_form import configured_post, validate_post_rules
from nicegui_app.services.creation_field_error import CreationFieldError, form_date


FIELDS = frozenset({"start", "end", "date", "service_start", "service_end", "leave_date",
                    *(f"room_{i}" for i in range(1, 4)), *(f"capacity_{i}" for i in range(1, 4))})


def cp_creation_values(values, dates, leaves, *, confirmed, baseline=None, rules=None):
    if type(values) is not dict or set(values) != FIELDS or any(type(v) is not str for v in values.values()):
        raise CreationFieldError("form", "snapshot", "The CP form snapshot is incomplete.")
    start, end = form_date(values["start"], "start"), form_date(values["end"], "end")
    selected = tuple(sorted(form_date(value, "dates") for value in dates))
    if start > end:
        raise CreationFieldError("end", "period", "The end must not precede the start.")
    if not selected or any(not start <= value <= end for value in selected):
        raise CreationFieldError("dates", "selected_dates", "Choose actual activity dates inside the period.")
    if baseline is not None and not isinstance(baseline, CpPolicy):
        raise ValueError("CP settings require a CP policy baseline.")
    for i in range(1, 4):
        if not values[f"room_{i}"].strip() or len(values[f"room_{i}"].strip()) > 80:
            raise CreationFieldError(f"room_{i}", "room", "Complete this room (maximum eighty characters).")
        if re.fullmatch(r"[1-9][0-9]?", values[f"capacity_{i}"]) is None:
            raise CreationFieldError(f"capacity_{i}", "capacity", "Enter a positive integer seat count.")
    base = baseline or default_cp_policy(**{f"f{i}_room": values[f"room_{i}"].strip() for i in range(1, 4)})
    try:
        window = TimeWindow(values["service_start"], values["service_end"])
    except ValueError as error:
        raise CreationFieldError("service_end", "hours", "Complete valid start and end times.") from error
    if rules is not None:
        validate_post_rules(base, rules)
    businesses = tuple(configured_post(item, i, window, room=values[f"room_{i}"].strip(),
        capacity=int(values[f"capacity_{i}"]), rules=rules, previous_hours=base.businesses[0].times.service)
        for i, item in enumerate(base.businesses, 1))
    reference = CpPolicyRevision(start.year if start.month >= 9 else start.year - 1, 1, CpPolicy(businesses))
    unavailable = tuple(sorted((person, form_date(day, "leave_date")) for person, day in leaves))
    if any(day not in selected for _, day in unavailable):
        raise CreationFieldError("leave_date", "unavailability", "Unavailability must use selected activity dates.")
    if type(confirmed) is not bool or not confirmed:
        raise CreationFieldError("confirmed", "confirmation", "Confirm this activity's rooms before generating.")
    return reference, start, end, selected, unavailable
