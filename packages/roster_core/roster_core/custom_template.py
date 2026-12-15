"""Portable Custom settings, deliberately without directory or assignment data."""
from dataclasses import dataclass, replace
from datetime import date
import json
import math

from roster_policy import AssistAssignmentMode
from roster_policy.configurable import WeeklyPolicy, CpPolicy, ScheduleExceptions, allocation_people
from roster_policy.custom import CustomSchedule, compile_custom, custom_payload, decode_custom
from roster_policy.policy_codec import encode_weekly_policy, encode_cp_policy, decode_weekly_policy, decode_cp_policy


@dataclass(frozen=True)
class CustomTemplate:
    name: str
    policy: WeeklyPolicy | CpPolicy
    custom: CustomSchedule
    closed_dates: tuple[date, ...] = ()
    assist_mode: AssistAssignmentMode = AssistAssignmentMode.LEGACY_FIXED_WEEKDAY
    history_multiplier: float = 1.0

    def __post_init__(self):
        if not isinstance(self.policy, (WeeklyPolicy, CpPolicy)) or not isinstance(self.custom, CustomSchedule):
            raise ValueError("Select explicit Custom settings and a supported rule profile.")
        # Reuse the same single-line title boundary instead of another text rule.
        normalized = replace(self.custom, title=self.name)
        object.__setattr__(self, "name", normalized.title)
        if (self.custom.unavailability or any(item.assist_owners or item.training_records for item in self.policy.businesses)
                or any(item.eligibility is not None and (item.eligibility.included_ids or item.eligibility.excluded_ids)
                       for item in self.policy.businesses)
                or not isinstance(self.assist_mode, AssistAssignmentMode)
                or type(self.history_multiplier) not in {int, float}
                or not math.isfinite(self.history_multiplier) or not .8 <= self.history_multiplier <= 2):
            raise ValueError("Templates contain reviewed settings, never people or individual unavailability.")
        exceptions = ScheduleExceptions(closed_dates=self.closed_dates)
        object.__setattr__(self, "closed_dates", exceptions.closed_dates)
        compile_custom(self.policy, self.custom, year_start=self.year_start, exceptions=exceptions)

    @property
    def year_start(self):
        return self.custom.start.year - (self.custom.start.month < 9)


def portable_custom_policy(policy):
    return replace(policy, businesses=tuple(replace(item, assist_owners=(), training_records=(),
        eligibility=replace(item.eligibility, included_ids=(), excluded_ids=()) if item.eligibility is not None else None,
        allocation_orders=tuple((scope, order) for scope, order in item.allocation_orders if not allocation_people(order)))
        for item in policy.businesses), **({"supervisor_rotation": None} if isinstance(policy, WeeklyPolicy) else {}))


def capture_template(draft, name):
    if draft.custom is None:
        raise ValueError("Save a Custom roster's reviewed settings as a template.")
    policy = portable_custom_policy(draft.policy_ref.policy)
    return CustomTemplate(name, policy, replace(draft.custom, unavailability=()), draft.exceptions.closed_dates,
        getattr(draft, "assist_mode", AssistAssignmentMode.LEGACY_FIXED_WEEKDAY), getattr(draft, "history_multiplier", 1.0))


def encode_template(value):
    if not isinstance(value, CustomTemplate):
        raise ValueError("Use a validated Custom template.")
    cp = isinstance(value.policy, CpPolicy)
    return json.dumps({"schema": 1, "name": value.name, "profile": "cp" if cp else "weekly",
        "policy": (encode_cp_policy if cp else encode_weekly_policy)(value.policy),
        "custom": custom_payload(value.custom), "closed": [day.isoformat() for day in value.closed_dates],
        "assistMode": value.assist_mode.value, "multiplier": value.history_multiplier},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def decode_template(document):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate template field.")
            result[key] = value
        return result
    try:
        if type(document) is not str or len(document) > 65536:
            raise ValueError()
        raw = json.loads(document, object_pairs_hook=unique)
        if (type(raw) is not dict or set(raw) != {"schema", "name", "profile", "policy", "custom", "closed", "assistMode", "multiplier"}
                or type(raw["schema"]) is not int or raw["schema"] != 1 or raw["profile"] not in {"cp", "weekly"}
                or type(raw["closed"]) is not list):
            raise ValueError()
        value = CustomTemplate(raw["name"], (decode_cp_policy if raw["profile"] == "cp" else decode_weekly_policy)(raw["policy"]),
            decode_custom(raw["custom"]), tuple(date.fromisoformat(day) for day in raw["closed"]),
            AssistAssignmentMode(raw["assistMode"]), raw["multiplier"])
        if encode_template(value) != document:
            raise ValueError()
        # Verify the original bytes before removing bindings from older templates.
        if isinstance(value.policy, WeeklyPolicy) and (value.policy.supervisor_rotation is not None or
                any(allocation_people(order) for post in value.policy.businesses for _, order in post.allocation_orders)):
            return replace(value, policy=portable_custom_policy(value.policy))
        return value
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise ValueError("Invalid Custom template settings.") from error
