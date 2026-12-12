"""Strict, deterministic documents for prelaunch ordinary/CP settings.

Only settings are serialized. Identity, revision, commands, approvals, people
and published service totals belong to their owning modules, not this codec.
"""

from __future__ import annotations

import json
from dataclasses import asdict

from .configurable import (
    BusinessId, CustomBusinessId, parse_business_id, BusinessSettings, ConfigurationError, CpPolicy, DutyTimes, ManagedLocation, OrdinaryAllocation, OrdinaryEligibility, SupervisorRotation, TimeWindow, TrainingRecord, WeeklyPolicy,
    allocation_order_payload, FRIDAY_FAIR_ORDER,
)


def encode_weekly_policy(policy: WeeklyPolicy) -> str:
    """Encode validated settings with one stable representation for fingerprints."""
    if not isinstance(policy, WeeklyPolicy):
        raise ConfigurationError("Only a WeeklyPolicy can be encoded as weekly settings.")
    return _encode_policy(policy, "weekly")


def encode_cp_policy(policy: CpPolicy) -> str:
    if not isinstance(policy, CpPolicy):
        raise ConfigurationError("Only a CpPolicy can be encoded as CP settings.")
    return _encode_policy(policy, "cp")


def _encode_policy(policy, mode):
    document = {
        "schemaVersion": 1,
        "mode": mode,
        "businesses": [
            {
                "business": post.business.value,
                "room": post.room,
                **({"location_id": post.location_id} if post.location_id is not None else {}),
                **({"training_required": True} if post.training_required else {}),
                **({"training_records": [record.payload() for record in post.training_records]}
                   if post.training_records else {}),
                **({"allocation_orders": [[scope, allocation_order_payload(order)] for scope, order in post.allocation_orders]}
                   if post.allocation_orders else {}),
                "capacity": post.capacity,
                "enabled": post.enabled,
                **({"archived": True} if post.archived else {}),
                **({"public_visible": False} if not post.public_visible else {}),
                "open_weekdays": None if post.open_weekdays is None else list(post.open_weekdays),
                "opening": {"start": post.times.opening.start, "end": post.times.opening.end},
                "service": {"start": post.times.service.start, "end": post.times.service.end},
                "linked": post.times.linked,
                **({"assist_owners": [list(item) for item in post.assist_owners]} if post.assist_owners else {}),
                **({"display_name": post.display_name} if post.display_name else {}),
                **({"display_name_zh": post.display_name_zh} if post.display_name_zh else {}),
                **({"workload_weight": post.workload_weight} if post.workload_weight is not None else {}),
                **({"eligibility": {"roles": list(post.eligibility.roles),
                                    "included_ids": list(post.eligibility.included_ids),
                                    "excluded_ids": list(post.eligibility.excluded_ids)}} if post.eligibility is not None else {}),
                **({"seat_display": [list(item) for item in post.seat_display]} if post.seat_display else {}),
            }
            for post in policy.businesses
        ],
    }
    rotation = policy.supervisor_rotation if mode == "weekly" else None
    if rotation is not None:
        document["schemaVersion"] = 2
        document["supervisor_rotation"] = {
            "friday_order": list(rotation.friday_order),
            "preferred_substitute": rotation.preferred_substitute,
            **({"fallback_groups": [list(group) for group in rotation.fallback_groups]} if rotation.fallback_groups else {}),
        }
    if any(isinstance(post.business, CustomBusinessId) for post in policy.businesses):
        document["schemaVersion"] = 3
    if mode == "weekly" and policy.display_order:
        document["schemaVersion"] = 4
        document["display_order"] = [identity.value for identity in policy.display_order]
    if any(post.display_name_zh for post in policy.businesses):
        document["schemaVersion"] = 5
    if any(post.workload_weight is not None for post in policy.businesses):
        document["schemaVersion"] = 6
    if any(post.eligibility is not None for post in policy.businesses):
        document["schemaVersion"] = 7
    if mode == "weekly" and policy.allocation is not None:
        document["schemaVersion"] = 8
        document["allocation"] = asdict(policy.allocation)
    if any(post.archived for post in policy.businesses):
        document["schemaVersion"] = 9
    if any(not post.public_visible for post in policy.businesses):
        document["schemaVersion"] = 10
    if mode == "weekly" and policy.locations:
        document["schemaVersion"] = 11
        document["locations"] = [asdict(location) for location in policy.locations]
    if any(post.training_required or post.training_records for post in policy.businesses):
        document["schemaVersion"] = 12
    if any(post.allocation_orders for post in policy.businesses):
        document["schemaVersion"] = 13
    if rotation is not None and rotation.friday_priorities != FRIDAY_FAIR_ORDER:
        document["schemaVersion"] = 14
        document["supervisor_rotation"]["friday_priorities"] = list(rotation.friday_priorities)
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ConfigurationError("Policy documents must not contain duplicate fields.")
        result[key] = value
    return result


def _reject_nonfinite(value: str) -> object:
    raise ConfigurationError("Policy documents must use finite JSON values.")


def _fields(value: object, expected: set[str]) -> dict[str, object]:
    if type(value) is not dict or set(value) != expected:
        raise ConfigurationError("Policy documents require exactly the supported fields.")
    return value


def _window(value: object) -> TimeWindow:
    raw = _fields(value, {"start", "end"})
    return TimeWindow(raw["start"], raw["end"])


def decode_weekly_policy(document: str) -> WeeklyPolicy:
    """Validate every stored field, then reuse the canonical policy invariants.

    Unknown schemas/fields, malformed data and ambiguous duplicate keys fail
    explicitly. A failed read must never replace persisted settings with defaults.
    """
    return _decode_policy(document, "weekly", WeeklyPolicy)


def decode_cp_policy(document: str) -> CpPolicy:
    return _decode_policy(document, "cp", CpPolicy)


def _decode_policy(document, mode, policy_type):
    if not isinstance(document, str):
        raise ConfigurationError("A policy document must be JSON text.")
    try:
        raw = json.loads(document, object_pairs_hook=_unique_object, parse_constant=_reject_nonfinite)
    except (ValueError, RecursionError) as error:
        raise ConfigurationError("The policy document is not valid supported JSON.") from error
    fields = {"schemaVersion", "mode", "businesses"}
    version = raw.get("schemaVersion") if type(raw) is dict else None
    if type(version) is not int or (version not in (1, 5) and not (2 <= version <= 14 and mode == "weekly")):
        raise ConfigurationError("The policy document schema or mode is not supported.")
    has_rotation = mode == "weekly" and (version == 2 or version >= 3 and "supervisor_rotation" in raw)
    has_order = mode == "weekly" and (version == 4 or version >= 5 and "display_order" in raw)
    has_allocation = mode == "weekly" and (version == 8 or version >= 9 and "allocation" in raw)
    has_locations = version == 11 or version >= 12 and "locations" in raw
    raw = _fields(raw, fields | ({"supervisor_rotation"} if has_rotation else set())
                  | ({"display_order"} if has_order else set()) | ({"allocation"} if has_allocation else set())
                  | ({"locations"} if has_locations else set()))
    locations = ()
    if has_locations:
        if type(raw["locations"]) is not list or not raw["locations"]:
            raise ConfigurationError("A location directory requires at least one managed location.")
        locations = tuple(ManagedLocation(**_fields(location, {"id", "name", "archived"}))
                          for location in raw["locations"])
    allocation = None
    if has_allocation:
        settings = _fields(raw["allocation"], {"priorities", "history_window", "rolling_weeks",
                                               "max_duties_per_week", "max_duties_per_period"})
        if type(settings["priorities"]) is not list:
            raise ConfigurationError("Allocation priorities must be an ordered list.")
        allocation = OrdinaryAllocation(**settings)
    order = ()
    if has_order:
        if type(raw["display_order"]) is not list or not raw["display_order"]:
            raise ConfigurationError("Service display order requires an explicit nonempty list.")
        order = tuple(parse_business_id(identity) for identity in raw["display_order"])
    if raw["mode"] != mode:
        raise ConfigurationError("The policy document schema or mode is not supported.")
    if type(raw["businesses"]) is not list:
        raise ConfigurationError("Business settings must be an explicit list.")
    posts = []
    for value in raw["businesses"]:
        allowed = ({"assist_owners", "display_name", "seat_display"}
                   | ({"display_name_zh"} if version >= 5 else set())
                   | ({"workload_weight"} if version >= 6 else set())
                   | ({"eligibility"} if version >= 7 else set())
                   | ({"archived"} if version >= 9 else set())
                   | ({"public_visible"} if version >= 10 else set())
                   | ({"location_id"} if version >= 11 else set())
                   | ({"training_required", "training_records"} if version >= 12 else set())
                   | ({"allocation_orders"} if version >= 13 else set()))
        optional = allowed & set(value) if type(value) is dict else set()
        post = _fields(value, {
            "business", "room", "capacity", "enabled", "open_weekdays", "opening", "service", "linked",
        } | optional)
        seats = post.get("seat_display", [])
        if type(seats) is not list or any(type(item) is not list for item in seats):
            raise ConfigurationError("Seat display must contain explicit seat/name/location rows.")
        owners = post.get("assist_owners", [])
        if type(owners) is not list or any(type(item) is not list for item in owners):
            raise ConfigurationError("Assist owners require explicit weekday/seat/person rows.")
        eligibility = None
        training_records = post.get("training_records", [])
        if type(training_records) is not list:
            raise ConfigurationError("Training records require an explicit list.")
        orders = post.get("allocation_orders", [])
        if type(orders) is not list or any(type(row) is not list or len(row) != 2
                or (type(row[1]) not in (dict, list) and row[1] != "manual") for row in orders):
            raise ConfigurationError("Service allocation requires a scope and an assignment method.")
        if "eligibility" in post:
            raw_eligibility = _fields(post["eligibility"], {"roles", "included_ids", "excluded_ids"})
            if any(type(value) is not list for value in raw_eligibility.values()):
                raise ConfigurationError("Service eligibility requires explicit role and person lists.")
            eligibility = OrdinaryEligibility(**raw_eligibility)
        if (mode == "weekly" and type(post["open_weekdays"]) is not list) or (mode == "cp" and post["open_weekdays"] is not None):
            raise ConfigurationError("Ordinary weekdays require a list; CP must use actual dates instead.")
        try:
            business = parse_business_id(post["business"])
            if isinstance(business, CustomBusinessId) and version < 3:
                raise ConfigurationError("Additional ordinary services require policy schema 3 or later.")
        except (ValueError, TypeError) as error:
            raise ConfigurationError("The policy document has an unknown business identity.") from error
        posts.append(BusinessSettings(
            business=business,
            room=post["room"],
            capacity=post["capacity"],
            times=DutyTimes(_window(post["opening"]), _window(post["service"]), linked=post["linked"]),
            enabled=post["enabled"],
            archived=post.get("archived", False),
            public_visible=post.get("public_visible", True),
            location_id=post.get("location_id"),
            training_required=post.get("training_required", False),
            training_records=tuple(TrainingRecord.from_payload(record) for record in training_records),
            allocation_orders=tuple(tuple(row) for row in orders),
            open_weekdays=post["open_weekdays"],
            assist_owners=tuple(tuple(item) for item in owners),
            display_name=post.get("display_name"),
            display_name_zh=post.get("display_name_zh"),
            workload_weight=post.get("workload_weight"),
            eligibility=eligibility,
            seat_display=tuple(tuple(item) for item in seats),
        ))
    if version == 3 and not any(isinstance(post.business, CustomBusinessId) for post in posts):
        raise ConfigurationError("Policy schema 3 requires an additional ordinary service.")
    if version == 5 and not any(post.display_name_zh for post in posts):
        raise ConfigurationError("Policy schema 5 requires a Chinese service label.")
    if version == 6 and not any(post.workload_weight is not None for post in posts):
        raise ConfigurationError("Policy schema 6 requires an explicit ordinary workload weight.")
    if version == 7 and not any(post.eligibility is not None for post in posts):
        raise ConfigurationError("Policy schema 7 requires explicit ordinary service eligibility.")
    if version == 9 and not any(post.archived for post in posts):
        raise ConfigurationError("Policy schema 9 requires an archived ordinary service.")
    if version == 10 and not any(not post.public_visible for post in posts):
        raise ConfigurationError("Policy schema 10 requires an internal-only service.")
    if version == 12 and not any(post.training_required or post.training_records for post in posts):
        raise ConfigurationError("Policy schema 12 requires service training settings.")
    if version == 13 and not any(post.allocation_orders for post in posts):
        raise ConfigurationError("Policy schema 13 requires service allocation orders.")
    if version == 14 and not has_rotation:
        raise ConfigurationError("Policy schema 14 requires Friday rotation settings.")
    if has_rotation:
        optional = {"fallback_groups"} & set(raw["supervisor_rotation"]) if type(raw["supervisor_rotation"]) is dict else set()
        required = {"friday_order", "preferred_substitute"}
        if version >= 14:
            required.add("friday_priorities")
        rotation = _fields(raw["supervisor_rotation"], required | optional)
        if version == 14 and (type(rotation["friday_priorities"]) is not list
                              or tuple(rotation["friday_priorities"]) == FRIDAY_FAIR_ORDER):
            raise ConfigurationError("Policy schema 14 requires an alternative Friday allocation.")
        if type(rotation["friday_order"]) is not list:
            raise ConfigurationError("Friday rotation requires an explicit ordered list.")
        if "fallback_groups" in rotation and (type(rotation["fallback_groups"]) is not list
                or any(type(group) is not list for group in rotation["fallback_groups"])):
            raise ConfigurationError('Additional Supervisor groups require an ordered list of person lists.')
        return WeeklyPolicy(tuple(posts), SupervisorRotation(**rotation), order, allocation, locations)
    return (WeeklyPolicy(tuple(posts), display_order=order, allocation=allocation, locations=locations)
            if mode == "weekly" else policy_type(tuple(posts)))
