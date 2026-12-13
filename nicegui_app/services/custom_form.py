"""Explicit Custom form choices; no qualification or fairness logic in the UI."""
from dataclasses import replace
from datetime import date
import re
import json

from roster_core.cp_draft import CpPolicyRevision
from roster_core.policy_settings import PolicyRevision
from roster_policy.configurable import BusinessId, CpPolicy, WeeklyPolicy, DutyTimes, TimeWindow, ScheduleExceptions, allocation_order_payload, default_cp_policy, parse_business_id
from roster_policy.custom import CustomSchedule, compile_custom
from nicegui_app.services.creation_field_error import CreationFieldError, form_date


def custom_rule_defaults(baseline):
    """Flat browser fields; absent lazy controls retain the reviewed policy."""
    businesses = baseline.businesses if baseline else (None, None, None)
    individual = baseline is not None and any(
        item.times != baseline.businesses[0].times or not item.times.linked for item in baseline.businesses)
    result = {"rule_individual_hours": str(individual).lower()}
    if isinstance(baseline, WeeklyPolicy):
        from nicegui_app.services.policy_form import allocation_native_values
        result.update(allocation_native_values(baseline.allocation))
        result["rule_assist_owners"] = json.dumps(baseline.businesses[0].assist_owners)
        result["rule_display_order"] = json.dumps([identity.value for identity in baseline.display_order])
    for i, item in enumerate(businesses, 1):
        result[f"rule_name_{i}"] = (item.display_name or "") if item else ""
        result[f"rule_name_zh_{i}"] = (item.display_name_zh or "") if item else ""
        result[f"rule_seats_{i}"] = json.dumps(item.seat_display) if item else "[]"
        result[f"rule_enabled_{i}"] = str(item.enabled if item else True).lower()
        result[f"rule_linked_{i}"] = str(item.times.linked if item else True).lower()
        for kind in ("opening", "service"):
            window = getattr(item.times, kind) if item else TimeWindow("08:55", "12:00")
            result[f"rule_{kind}_start_{i}"] = window.start
            result[f"rule_{kind}_end_{i}"] = window.end
        if isinstance(baseline, WeeklyPolicy):
            result[f"rule_archived_{i}"] = str(item.archived).lower()
            result[f"rule_workload_weight_{i}"] = str(item.workload_weight) if item.workload_weight is not None else ""
            if item.business is not BusinessId.ASSIST_IN_CHARGE:
                result[f"rule_allocation_orders_{i}"] = json.dumps([
                    (scope, allocation_order_payload(order)) for scope, order in item.allocation_orders])
                result[f"rule_training_required_{i}"] = str(item.training_required).lower()
                from nicegui_app.services.policy_form import eligibility_form_values
                for field, value in eligibility_form_values(item.eligibility).items():
                    result[f"rule_{field}_{i}"] = json.dumps(value)
            for day in range(5):
                result[f"rule_day_{i}_{day}"] = str(day in item.open_weekdays).lower()
    return result


def custom_creation_exceptions(dates, closed_dates, *, previous=None):
    selected = {form_date(day, "dates") for day in dates}
    closed = tuple(form_date(day, "dates") for day in closed_dates)
    if not set(closed) <= selected:
        raise CreationFieldError("dates", "closures", "Closed dates must remain in the selected roster dates.")
    return ScheduleExceptions(closed, previous.unavailable if previous else ())


def validate_post_rules(baseline, rules):
    expected = custom_rule_defaults(baseline)
    optional = {key for key in expected if key.startswith(("rule_name_", "rule_seats_", "rule_workload_weight_", "rule_archived_", "rule_training_required_",
                "rule_eligibility_enabled_", "rule_eligible_roles_", "rule_eligible_members_", "rule_excluded_members_", "rule_allocation_")) or key == "rule_display_order"}
    if (type(rules) is not dict or not expected.keys() - optional <= rules.keys() <= expected.keys()
            or any(type(value) is not str for value in rules.values())):
        raise CreationFieldError("posts", "business", "The post settings are incomplete.")
    if any((key not in optional or key.startswith(("rule_archived_", "rule_training_required_"))) and expected[key] in {"true", "false"} and value not in {"true", "false"}
           for key, value in rules.items()):
        raise CreationFieldError("posts", "business", "Post switches require explicit boolean choices.")


def configured_post(item, index, window, *, room, capacity, rules, previous_hours):
    times = item.times if window == previous_hours else DutyTimes(window, window)
    enabled, weekdays, owners, archived = item.enabled, item.open_weekdays, item.assist_owners, item.archived
    if rules is not None:
        enabled = rules[f"rule_enabled_{index}"] == "true"
        archived = rules.get(f"rule_archived_{index}", str(archived).lower()) == "true"
        if weekdays is not None:
            weekdays = tuple(day for day in range(5) if rules[f"rule_day_{index}_{day}"] == "true")
        try:
            if rules["rule_individual_hours"] == "true":
                linked = rules[f"rule_linked_{index}"] == "true"
                service = TimeWindow(rules[f"rule_service_start_{index}"], rules[f"rule_service_end_{index}"])
                opening = service if linked else TimeWindow(
                    rules[f"rule_opening_start_{index}"], rules[f"rule_opening_end_{index}"])
                times = DutyTimes(opening, service, linked)
            else:
                times = DutyTimes(window, window)
        except ValueError as error:
            raise CreationFieldError(f"rule_service_end_{index}", "hours", str(error)) from error
        if item.business is BusinessId.ASSIST_IN_CHARGE:
            from nicegui_app.services.policy_form import owner_rows
            owners = owner_rows(rules["rule_assist_owners"])
    from nicegui_app.services.policy_form import (
        seat_display_rows, parse_workload_weight, eligibility_from_form, ELIGIBILITY_FIELDS, allocation_orders_from_form,
    )
    name, name_zh, seats = item.display_name, item.display_name_zh, item.seat_display
    weight = item.workload_weight
    eligibility = item.eligibility
    allocation_orders = item.allocation_orders
    if rules is not None:
        name = rules.get(f"rule_name_{index}", name)
        name_zh = rules.get(f"rule_name_zh_{index}", name_zh)
        if f"rule_seats_{index}" in rules:
            seats = seat_display_rows(rules[f"rule_seats_{index}"])
        order_field = f"rule_allocation_orders_{index}"
        if order_field in rules:
            try:
                allocation_orders = allocation_orders_from_form(json.loads(rules[order_field]))
            except ValueError as error:
                raise CreationFieldError(order_field, "allocation", str(error)) from error
        if f"rule_workload_weight_{index}" in rules:
            try:
                weight = parse_workload_weight(rules[f"rule_workload_weight_{index}"])
            except ValueError as error:
                raise CreationFieldError(f"rule_workload_weight_{index}", "workload_weight", str(error)) from error
        eligibility_fields = {field:rules[f'rule_{field}_{index}'] for field in ELIGIBILITY_FIELDS
                              if f'rule_{field}_{index}' in rules}
        if eligibility_fields:
            try:
                eligibility = eligibility_from_form({field:json.loads(value) for field,value in eligibility_fields.items()})
            except ValueError as error:
                raise CreationFieldError(f'rule_eligibility_enabled_{index}', 'eligibility', str(error)) from error
    return replace(item, room=room or None, capacity=capacity, times=times,
                   location_id=item.location_id if room == (item.room or "") else None,
                   training_required=item.training_required or (rules or {}).get(f"rule_training_required_{index}") == "true",
                   enabled=enabled, archived=archived, open_weekdays=weekdays, assist_owners=owners,
                   display_name=name, display_name_zh=name_zh, seat_display=seats, workload_weight=weight,
                   eligibility=eligibility, allocation_orders=allocation_orders)


def custom_creation_values(values, dates, leaves, *, confirmed, baseline, rules=None):
    if baseline is not None and not isinstance(baseline, (WeeklyPolicy, CpPolicy)):
        raise ValueError("Select regular or CP rules for the custom form.")
    count = len(baseline.businesses) if baseline else 3
    expected = {"title", "start", "end", "date", "service_start", "service_end", "leave_date",
                *(f"room_{i}" for i in range(1, count + 1)), *(f"capacity_{i}" for i in range(1, count + 1))}
    if type(values) is not dict or set(values) != expected or any(type(value) is not str for value in values.values()):
        raise CreationFieldError("form", "snapshot", "The custom form snapshot is incomplete.")
    for i in range(1, count + 1):
        business = baseline.businesses[i - 1] if baseline is not None else None
        room, capacity = values[f"room_{i}"].strip(), values[f"capacity_{i}"]
        if len(room) > 80 or (not room and (business is None or business.business is not BusinessId.ASSIST_IN_CHARGE)):
            raise CreationFieldError(f"room_{i}", "room", "Complete this room (maximum eighty characters).")
        if re.fullmatch(r"(?:[1-9]|1[0-9]|20)", capacity) is None:
            raise CreationFieldError(f"capacity_{i}", "capacity", "Enter an integer seat count (at most twenty).")
    if baseline is None:
        baseline = default_cp_policy(**{f"f{i}_room": values[f"room_{i}"].strip() for i in range(1, 4)})
    if rules is not None:
        validate_post_rules(baseline, rules)
    start, end = form_date(values["start"], "start"), form_date(values["end"], "end")
    selected = tuple(sorted(form_date(value, "dates") for value in dates))
    if start > end:
        raise CreationFieldError("end", "period", "The end must not precede the start.")
    if not selected or any(not start <= value <= end for value in selected):
        raise CreationFieldError("dates", "selected_dates", "Choose actual duty dates inside the period.")
    unavailable = tuple(sorted((person, form_date(day, "leave_date")) for person, day in leaves))
    if any(day not in selected for _, day in unavailable):
        raise CreationFieldError("leave_date", "unavailability", "Unavailability must use selected duty dates.")
    try:
        custom = CustomSchedule(values["title"], start, end, selected, unavailable)
    except ValueError as error:
        # Keep CustomSchedule authoritative; only identify its existing title
        # failure for the UI instead of duplicating its character/length rules.
        title_error = str(error).startswith("A custom roster requires a single-line title")
        raise CreationFieldError("title" if title_error else "form",
            "title" if title_error else "business", str(error)) from error
    try:
        window = TimeWindow(values["service_start"], values["service_end"])
    except ValueError as error:
        raise CreationFieldError("service_end", "hours", "Complete valid start and end times.") from error
    businesses = tuple(configured_post(item, i, window, room=values[f"room_{i}"].strip(),
        capacity=int(values[f"capacity_{i}"]), rules=rules, previous_hours=baseline.businesses[0].times.service)
        for i, item in enumerate(baseline.businesses, 1))
    if isinstance(baseline, WeeklyPolicy):
        order = baseline.display_order
        if rules is not None and "rule_display_order" in rules:
            encoded_order = json.loads(rules["rule_display_order"])
            if type(encoded_order) is not list:
                raise CreationFieldError("posts", "business", "Choose an ordered list of services.")
            order = tuple(parse_business_id(identity) for identity in encoded_order)
        from nicegui_app.services.policy_form import allocation_from_native
        try:
            allocation = allocation_from_native(rules or {}, previous=baseline.allocation)
        except ValueError as error:
            raise CreationFieldError('rule_allocation_enabled', 'allocation', str(error)) from error
        policy = WeeklyPolicy(businesses, display_order=order, allocation=allocation, locations=baseline.locations)
    else:
        policy = CpPolicy(businesses)
    year = start.year if start.month >= 9 else start.year - 1
    reference = (CpPolicyRevision if isinstance(policy, CpPolicy) else PolicyRevision)(year, 1, policy)
    compile_custom(policy, custom, year_start=year)
    if confirmed is not True:
        raise CreationFieldError("confirmed", "confirmation", "Confirm the selected rules and rooms.")
    return reference, start, end, selected, unavailable, custom
