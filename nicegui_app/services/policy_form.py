"""Strict field conversion for the small school-year form, not a second policy."""
from roster_policy.configurable import parse_business_id, FRIDAY_FAIR_ORDER
import re
import json

from roster_policy.configurable import BusinessId, BusinessSettings, DutyTimes, OrdinaryAllocation, OrdinaryEligibility, SupervisorRotation, TimeWindow, TrainingRecord, WeeklyPolicy, allocation_order_payload, normalize_workload_weight


FIELDS = frozenset({"room", "capacity", "enabled", "linked", "opening_start", "opening_end",
                    "service_start", "service_end", "weekdays", "assist_owners"})
_ROTATION_FIELDS = frozenset({"rotation_enabled", "friday_order", "preferred_substitute"})
ELIGIBILITY_FIELDS = frozenset({"eligibility_enabled", "eligible_roles", "eligible_members", "excluded_members"})
ALLOCATION_FIELDS = frozenset({'allocation_enabled', 'allocation_priorities', 'allocation_history_window',
    'allocation_rolling_weeks', 'allocation_max_duties_per_week', 'allocation_max_duties_per_period'})


def allocation_form_values(allocation):
    value = allocation or OrdinaryAllocation()
    return dict(allocation_enabled=allocation is not None, allocation_priorities=list(value.priorities),
        allocation_history_window=value.history_window,
        allocation_rolling_weeks='' if value.rolling_weeks is None else str(value.rolling_weeks),
        allocation_max_duties_per_week='' if value.max_duties_per_week is None else str(value.max_duties_per_week),
        allocation_max_duties_per_period='' if value.max_duties_per_period is None else str(value.max_duties_per_period))


def allocation_from_form(row):
    fields = ALLOCATION_FIELDS & row.keys()
    if not fields:
        return None
    if fields != ALLOCATION_FIELDS or type(row['allocation_enabled']) is not bool:
        raise ValueError('Choose explicit ordinary allocation settings.')
    if not row['allocation_enabled']:
        return None
    if type(row['allocation_priorities']) is not list:
        raise ValueError('Choose an ordered list of allocation priorities.')
    def optional_integer(name):
        value = row[name]
        if type(value) is not str:
            raise ValueError('Enter whole-number limits or leave them blank.')
        value = value.strip()
        if not value:
            return None
        if re.fullmatch(r'[1-9][0-9]{0,9}', value) is None:
            raise ValueError('Enter positive whole-number limits or leave them blank.')
        return int(value)
    return OrdinaryAllocation(priorities=tuple(row['allocation_priorities']),
        history_window=row['allocation_history_window'], rolling_weeks=optional_integer('allocation_rolling_weeks'),
        max_duties_per_week=optional_integer('allocation_max_duties_per_week'),
        max_duties_per_period=optional_integer('allocation_max_duties_per_period'))


def eligibility_form_values(eligibility):
    return dict(eligibility_enabled=eligibility is not None,
                eligible_roles=list(eligibility.roles) if eligibility is not None else ['study_prefect'],
                eligible_members=list(eligibility.included_ids) if eligibility is not None else [],
                excluded_members=list(eligibility.excluded_ids) if eligibility is not None else [])


def allocation_native_values(allocation):
    return {'rule_' + key:value if type(value) is str else json.dumps(value)
            for key,value in allocation_form_values(allocation).items()}


def allocation_from_native(values, *, previous=None):
    fields = {key: values['rule_' + key] for key in ALLOCATION_FIELDS if 'rule_' + key in values}
    if not fields:
        return previous
    for key in ('allocation_enabled', 'allocation_priorities'):
        if key in fields:
            fields[key] = json.loads(fields[key])
    return allocation_from_form(fields)


def eligibility_from_form(row):
    fields = ELIGIBILITY_FIELDS & row.keys()
    if not fields:
        return None
    if (fields != ELIGIBILITY_FIELDS or type(row['eligibility_enabled']) is not bool
            or any(type(row[key]) is not list for key in ELIGIBILITY_FIELDS - {'eligibility_enabled'})):
        raise ValueError('Choose explicit duty eligibility and member lists.')
    value = OrdinaryEligibility(tuple(row['eligible_roles']), tuple(row['eligible_members']), tuple(row['excluded_members']))
    return value if row['eligibility_enabled'] else None


def eligibility_document(eligibility):
    values = eligibility_form_values(eligibility)
    return json.dumps(dict(enabled=values['eligibility_enabled'], roles=values['eligible_roles'],
                           included_ids=values['eligible_members'], excluded_ids=values['excluded_members']))


def eligibility_from_document(document, *, allow_members=True):
    if type(document) is not str or len(document) > 100_000:
        raise ValueError('Use bounded eligibility settings.')
    raw = json.loads(document)
    if type(raw) is not dict or set(raw) != {'enabled', 'roles', 'included_ids', 'excluded_ids'}:
        raise ValueError('Use explicit eligibility settings.')
    if not allow_members and (raw['included_ids'] or raw['excluded_ids']):
        raise ValueError('Reusable settings cannot include named eligibility members.')
    return eligibility_from_form(dict(eligibility_enabled=raw['enabled'], eligible_roles=raw['roles'],
        eligible_members=raw['included_ids'], excluded_members=raw['excluded_ids']))


def parse_workload_weight(value):
    """Optional browser number; the policy owns the permitted range and increments."""
    if type(value) is str:
        value = value.strip()
        if not value:
            return None
        try:
            value = float(value)
        except ValueError as error:
            raise ValueError("Enter a workload weight from 0.25 to 4 in steps of 0.25, or leave it blank.") from error
    return normalize_workload_weight(value)


def owner_rows(value):
    if type(value) is not str or len(value) > 20000:
        raise ValueError("Assist owners require a bounded form snapshot.")
    raw = json.loads(value)
    if type(raw) is not list or any(type(row) is not list for row in raw):
        raise ValueError("Assist owners require weekday/seat/person rows.")
    return tuple(tuple(row) for row in raw)


def seat_display_rows(value):
    if type(value) is not str or len(value) > 12000:
        raise ValueError("Seat display needs a bounded form snapshot.")
    raw = json.loads(value)
    if type(raw) is not list or len(raw) > 20 or any(type(row) is not list or len(row) != 3 for row in raw):
        raise ValueError("Choose up to twenty numbered seat display entries.")
    return tuple(tuple(row) for row in raw)


def policy_form_values(policy: WeeklyPolicy) -> dict:
    values = {item.business.value: {
        "room": item.room or "", "capacity": str(item.capacity), "enabled": item.enabled,
        **({"location_id": item.location_id} if item.location_id else {}),
        **({"archived": True} if item.archived else {}),
        **({"public_visible": False} if not item.public_visible else {}),
        **({"training_required": True} if item.training_required else {}),
        **({"training_records": [record.payload() for record in item.training_records]} if item.training_records else {}),
        **({"allocation_orders": [[day, allocation_order_payload(order)] for day, order in item.allocation_orders]}
           if item.business is not BusinessId.ASSIST_IN_CHARGE else {}),
        "linked": item.times.linked, "opening_start": item.times.opening.start,
        "opening_end": item.times.opening.end, "service_start": item.times.service.start,
        "service_end": item.times.service.end, "weekdays": list(item.open_weekdays),
        "assist_owners": json.dumps(item.assist_owners),
        "display_name": item.display_name or "", "seat_display": json.dumps(item.seat_display),
        **({"display_name_zh": item.display_name_zh} if item.display_name_zh else {}),
        **({"workload_weight": str(item.workload_weight)} if item.workload_weight is not None else {}),
        **(eligibility_form_values(item.eligibility) if item.eligibility is not None else {}),
    } for item in policy.businesses}
    rotation = policy.supervisor_rotation
    if policy.allocation is not None:
        values[BusinessId.ASSIST_IN_CHARGE.value].update(allocation_form_values(policy.allocation))
    values[BusinessId.ASSIST_IN_CHARGE.value].update(
        rotation_enabled=rotation is not None,
        friday_order=list(rotation.friday_order) if rotation is not None else [],
        friday_priorities=list(rotation.friday_priorities if rotation is not None else FRIDAY_FAIR_ORDER),
        preferred_substitute=rotation.preferred_substitute if rotation is not None else None,
        fallback_groups=[list(group) for group in rotation.fallback_groups] if rotation is not None else [],
    )
    if policy.display_order:
        for position, identity in enumerate(policy.display_order, 1):
            values[identity.value]["display_position"] = position
    return values


def policy_from_form(values: dict, *, locations=()) -> WeeklyPolicy:
    if type(values) is not dict:
        raise ValueError("Expected the school-year fields.")
    businesses = []
    rotation = None
    allocation = None
    positions = {}
    for identity, row in values.items():
        business = parse_business_id(identity)
        optional = {"display_name", "display_name_zh", "seat_display", "display_position",
                    "workload_weight", "archived", "public_visible", "location_id",
                    "training_required", "training_records", "allocation_orders"} | ELIGIBILITY_FIELDS
        if business is BusinessId.ASSIST_IN_CHARGE:
            optional |= _ROTATION_FIELDS | {"fallback_groups", "friday_priorities"} | ALLOCATION_FIELDS
        if type(row) is not dict or set(row) - optional != FIELDS:
            raise ValueError("Unexpected or missing school-year fields.")
        training = row.get("training_records", [])
        if type(training) is not list:
            raise ValueError("Training records require explicit rows.")
        if "display_position" in row:
            position = row["display_position"]
            if type(position) is not int or position in positions:
                raise ValueError("Service display positions must be distinct whole numbers.")
            positions[position] = business
        if ALLOCATION_FIELDS & row.keys():
            allocation = allocation_from_form(row)
        if (_ROTATION_FIELDS | {"fallback_groups", "friday_priorities"}) & row.keys():
            if not _ROTATION_FIELDS <= row.keys() or type(row["rotation_enabled"]) is not bool:
                raise ValueError("Choose explicit Supervisor rotation settings.")
            if row["rotation_enabled"]:
                rotation = SupervisorRotation(row["friday_order"], row["preferred_substitute"],
                                              row.get("fallback_groups", ()), row.get("friday_priorities", FRIDAY_FAIR_ORDER))
        capacity = row["capacity"]
        if type(capacity) is not str or re.fullmatch(r"(?:[1-9]|1[0-9]|20)", capacity) is None:
            raise ValueError("Each seat count must be a whole number from 1 to 20.")
        if type(row["room"]) is not str or len(row["room"]) > 80:
            raise ValueError("Room must contain at most 80 characters.")
        if type(row["linked"]) is not bool or type(row["enabled"]) is not bool:
            raise ValueError("Choose explicit enabled and linked states.")
        opening = TimeWindow(row["opening_start"], row["opening_end"])
        # Validate even the temporarily disabled fields; never accept extra data.
        service = TimeWindow(row["service_start"], row["service_end"])
        businesses.append(BusinessSettings(business,
            row["room"].strip() or None,
            int(capacity), DutyTimes(opening, opening if row["linked"] else service, row["linked"]),
            enabled=row["enabled"], open_weekdays=row["weekdays"], assist_owners=owner_rows(row["assist_owners"]),
            archived=row.get("archived", False),
            public_visible=row.get("public_visible", True),
            location_id=None if row.get("location_id") == "" else row.get("location_id"),
            training_required=row.get("training_required", False),
            training_records=tuple(TrainingRecord.from_payload(record) for record in training),
            allocation_orders=allocation_orders_from_form(row.get("allocation_orders", [])),
            display_name=row.get("display_name"), display_name_zh=row.get("display_name_zh"),
            workload_weight=parse_workload_weight(row.get("workload_weight")),
            eligibility=eligibility_from_form(row),
            seat_display=seat_display_rows(row.get("seat_display", "[]"))))
    if positions and set(positions) != set(range(1, len(businesses) + 1)):
        raise ValueError("Give every service one consecutive display position.")
    order = tuple(positions[index] for index in sorted(positions))
    return WeeklyPolicy(tuple(businesses), rotation, order, allocation=allocation, locations=locations)


def allocation_orders_from_form(rows):
    if type(rows) is not list or any(type(row) is not list or len(row) != 2 for row in rows):
        raise ValueError("Service allocation orders require explicit scope and priority rows.")
    return tuple(tuple(row) for row in rows)
