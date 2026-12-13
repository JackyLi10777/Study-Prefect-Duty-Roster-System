"""Pure policy and dated-seat compiler used by the prelaunch application.

No people, eligibility, fairness, persistence or earned service totals live here.
``service_minutes`` is the duration of one future assignment, including on a
closed display row; only effective published assignments may later earn it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import Enum
import re
import math
from typing import Literal

from .rules import RosterPolicyError


class ConfigurationError(RosterPolicyError):
    """An explicit policy or exception decision is invalid."""


class ScheduleDateError(ConfigurationError):
    """A date selection cannot describe the requested ordinary/CP schedule."""


class TimeWindowError(ConfigurationError):
    """A service/opening window is not an increasing minute-precision period."""


class BusinessId(str, Enum):
    ASSIST_IN_CHARGE = "assist_in_charge"
    STUDY_ROOM = "study_room"
    HOMEWORK_COMPLETION = "homework_completion"
    FORM_1_STUDY_GROUP = "form_1_study_group"
    CP_FORM_1 = "cp_form_1"
    CP_FORM_2 = "cp_form_2"
    CP_FORM_3 = "cp_form_3"


class CustomBusinessId(str):
    """Stable ordinary-service identity; names and locations remain policy data."""
    __slots__ = ()

    def __new__(cls, value):
        if not isinstance(value, str) or re.fullmatch(r"custom_[0-9a-f]{32}", value) is None:
            raise ConfigurationError("A custom service needs its stable custom identity.")
        return str.__new__(cls, value)

    @property
    def value(self):
        return str(self)

    @property
    def name(self):
        return str(self).upper()


def is_business_id(value):
    return isinstance(value, (BusinessId, CustomBusinessId))


def parse_business_id(value):
    if is_business_id(value):
        return value
    if type(value) is not str:
        raise ConfigurationError("A service identity must be text.")
    try:
        return BusinessId(value)
    except ValueError:
        return CustomBusinessId(value)


class ScheduleMode(str, Enum):
    WEEKLY = "weekly"
    CP = "cp"


class SeatState(str, Enum):
    REQUIRED = "required"
    DAY_CLOSED = "day_closed"
    BUSINESS_CLOSED = "business_closed"
    UNAVAILABLE = "unavailable"


_WEEKLY_BUSINESSES = (
    BusinessId.ASSIST_IN_CHARGE, BusinessId.STUDY_ROOM,
    BusinessId.HOMEWORK_COMPLETION, BusinessId.FORM_1_STUDY_GROUP,
)
_CP_BUSINESSES = (BusinessId.CP_FORM_1, BusinessId.CP_FORM_2, BusinessId.CP_FORM_3)
_BUSINESS_NAMES = {
    BusinessId.ASSIST_IN_CHARGE: "Assist. in charge",
    BusinessId.STUDY_ROOM: "Study Room",
    BusinessId.HOMEWORK_COMPLETION: "Homework Completion",
    BusinessId.FORM_1_STUDY_GROUP: "Form 1 Study Group",
    BusinessId.CP_FORM_1: "CP Test Revision - Form 1",
    BusinessId.CP_FORM_2: "CP Test Revision - Form 2",
    BusinessId.CP_FORM_3: "CP Test Revision - Form 3",
}


def _minute_of_day(value: str) -> int:
    if not isinstance(value, str) or re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) is None:
        raise TimeWindowError("Time must use HH:MM with no seconds or timezone.")
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


@dataclass(frozen=True)
class TimeWindow:
    start: str
    end: str
    minutes: int = field(init=False)

    def __post_init__(self) -> None:
        minutes = _minute_of_day(self.end) - _minute_of_day(self.start)
        if minutes <= 0:
            raise TimeWindowError("Start time must be before end time on the same date.")
        object.__setattr__(self, "minutes", minutes)


@dataclass(frozen=True)
class DutyTimes:
    opening: TimeWindow
    service: TimeWindow
    linked: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.opening, TimeWindow) or not isinstance(self.service, TimeWindow):
            raise TimeWindowError("Opening and service require explicit TimeWindow values.")
        if type(self.linked) is not bool:
            raise TimeWindowError("Time linkage must be an explicit boolean decision.")
        if self.linked and self.opening != self.service:
            raise TimeWindowError("Linked opening and service times must match; explicitly unlink to differ.")


def _items(values: object, label: str) -> tuple:
    if isinstance(values, (str, bytes)):
        raise ConfigurationError(f"{label} requires a collection, not text.")
    try:
        return tuple(values)
    except TypeError as error:
        raise ConfigurationError(f"{label} requires a collection.") from error


def _positive_integer(value: int, label: str) -> None:
    if type(value) is not int or value < 1:
        raise ConfigurationError(f"{label} must be a positive integer, not a boolean or decimal.")


def _display_text(value):
    if value is None:
        return None
    if (type(value) is not str or len(value) > 80
            or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF or char in "\u0085\u2028\u2029" for char in value)):
        raise ConfigurationError("Post names and locations require a single line of at most 80 characters.")
    return value.strip() or None


def normalize_workload_weight(value):
    """An explicit ordinary-duty point setting; None retains the historic default."""
    if value is None:
        return None
    if (type(value) not in (int, float) or not math.isfinite(value)
            or not .25 <= value <= 4 or value * 4 != int(value * 4)):
        raise ConfigurationError("Ordinary workload weight must be 0.25 to 4 in quarter-point steps.")
    return float(value)


@dataclass(frozen=True)
class OrdinaryEligibility:
    """Operational qualification for one ordinary service, independent of access."""

    roles: tuple[str, ...] = ()
    included_ids: tuple[str, ...] = ()
    excluded_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field_name in ("roles", "included_ids", "excluded_ids"):
            values = _items(getattr(self, field_name), "Ordinary service eligibility")
            if any(type(value) is not str or not value.strip() or value != value.strip()
                   or len(value) > 128 or any(ord(char) < 32 for char in value) for value in values):
                raise ConfigurationError("Service eligibility requires explicit role or person identities.")
            if len(set(values)) != len(values):
                raise ConfigurationError("Service eligibility entries must not repeat.")
            object.__setattr__(self, field_name, tuple(sorted(values)))
        if set(self.roles) - {"assistant_head", "study_prefect"}:
            raise ConfigurationError("Choose supported ordinary service roles.")
        if set(self.included_ids) & set(self.excluded_ids):
            raise ConfigurationError("A person cannot be both included and excluded from the same service.")


def validate_allocation_priorities(priorities):
    values = _items(priorities, "Allocation priorities")
    supported = {"workload", "duties", "grade_ascending", "grade_descending", "longest_wait",
                 "same_service_experience", "mentoring_support"}
    if (not values or any(type(value) is not str or value not in supported for value in values)
            or len(set(values)) != len(values)
            or {"grade_ascending", "grade_descending"} <= set(values)):
        raise ConfigurationError("Choose unique allocation priorities and one grade direction.")
    return values


def _allocation_person_id(value):
    return (type(value) is str and 0 < len(value) <= 128 and value.strip() == value
            and all(ord(char) >= 32 for char in value))


@dataclass(frozen=True)
class FixedAllocation:
    owners: tuple[tuple[int, str], ...]
    backups: tuple[str, ...] = ()

    def __post_init__(self):
        rows = _items(self.owners, "Fixed people")
        if not rows or any(type(row) not in (tuple, list) or len(row) != 2
                or type(row[0]) is not int or not 1 <= row[0] <= 20
                or not _allocation_person_id(row[1])
                for row in rows):
            raise ConfigurationError("Choose a person and a duty position for every fixed assignment.")
        if len({seat for seat, _ in rows}) != len(rows) or len({person for _, person in rows}) != len(rows):
            raise ConfigurationError("Choose a different person for each fixed duty position.")
        backups = _items(self.backups, "Backup members")
        if any(not _allocation_person_id(person) for person in backups) or len(set(backups)) != len(backups):
            raise ConfigurationError("Choose different people in the backup order.")
        object.__setattr__(self, "owners", tuple(sorted(tuple(row) for row in rows)))
        object.__setattr__(self, "backups", backups)

    def payload(self):
        result = {"fixed": [list(row) for row in self.owners]}
        if self.backups:
            result["backups"] = list(self.backups)
        return result


@dataclass(frozen=True)
class OrderedAllocation:
    members: tuple[str, ...]

    def __post_init__(self):
        members = _items(self.members, "Rotation group")
        if (len(members) < 2 or any(not _allocation_person_id(person) for person in members)
                or len(set(members)) != len(members)):
            raise ConfigurationError("Choose at least two different members for the ordered rotation.")
        object.__setattr__(self, "members", members)

    def payload(self):
        return {"rotation": list(self.members)}


def allocation_people(order):
    if isinstance(order, OrderedAllocation):
        return order.members
    return (*tuple(person for _, person in order.owners), *order.backups) if isinstance(order, FixedAllocation) else ()


def allocation_order_payload(order):
    if isinstance(order, (FixedAllocation, OrderedAllocation)):
        return order.payload()
    return order if order == "manual" else list(order)


def _normalize_allocation_order(order):
    if order == "manual":
        return order
    if type(order) is dict:
        if set(order) in ({"fixed"}, {"fixed", "backups"}):
            return FixedAllocation(order["fixed"], order.get("backups", ()))
        if set(order) == {"rotation"}:
            return OrderedAllocation(order["rotation"])
        raise ConfigurationError("Choose a supported named assignment method.")
    if type(order) in (FixedAllocation, OrderedAllocation):
        return order
    return validate_allocation_priorities(order)


@dataclass(frozen=True)
class TrainingRecord:
    person_id: str
    completed: date
    expires: date | None = None

    def __post_init__(self):
        if (type(self.person_id) is not str or not self.person_id or len(self.person_id) > 128
                or self.person_id.strip() != self.person_id or any(ord(char) < 32 for char in self.person_id)):
            raise ConfigurationError("Training records require a member identity.")
        if type(self.completed) is not date or (self.expires is not None and
                (type(self.expires) is not date or self.expires < self.completed)):
            raise ConfigurationError("The training expiry cannot precede the completion date.")

    def payload(self):
        return [self.person_id, self.completed.isoformat(), self.expires.isoformat() if self.expires else None]

    @classmethod
    def from_payload(cls, row):
        if type(row) is not list or len(row) != 3:
            raise ConfigurationError("A training record needs one person, completion date and optional expiry.")
        person, completed, expires = row
        try:
            record = cls(person, date.fromisoformat(completed),
                         date.fromisoformat(expires) if expires is not None else None)
        except (TypeError, ValueError) as error:
            raise ConfigurationError("Review the training completion date and optional expiry.") from error
        if record.payload() != row:
            raise ConfigurationError("Training record dates must use YYYY-MM-DD.")
        return record


@dataclass(frozen=True)
class BusinessSettings:
    business: BusinessId | CustomBusinessId
    room: str | None
    capacity: int
    times: DutyTimes
    enabled: bool = True
    open_weekdays: tuple[int, ...] | None = None
    assist_owners: tuple[tuple[int, int, str], ...] = ()
    display_name: str | None = None
    seat_display: tuple[tuple[int, str | None, str | None], ...] = ()
    display_name_zh: str | None = None
    workload_weight: float | None = None
    eligibility: OrdinaryEligibility | None = None
    archived: bool = False
    public_visible: bool = True
    location_id: str | None = None
    training_required: bool = False
    training_records: tuple[TrainingRecord, ...] = ()
    allocation_orders: tuple[tuple[int, tuple[str, ...] | Literal["manual"] | FixedAllocation | OrderedAllocation], ...] = ()

    def __post_init__(self) -> None:
        if not is_business_id(self.business):
            raise ConfigurationError("Business identity must be a BusinessId, never a room number.")
        records = _items(self.training_records, "Training records")
        if type(self.training_required) is not bool or any(not isinstance(record, TrainingRecord) for record in records):
            raise ConfigurationError("Service training requires validated dates and an explicit requirement.")
        if self.training_required or records:
            if (self.business is BusinessId.ASSIST_IN_CHARGE
                    or self.business not in _WEEKLY_BUSINESSES and not isinstance(self.business, CustomBusinessId)):
                raise ConfigurationError("Training requirements apply to ordinary services.")
            records = tuple(sorted(records, key=lambda record: (record.person_id, record.completed)))
            for earlier, later in zip(records, records[1:]):
                if earlier.person_id == later.person_id and (earlier.expires is None or earlier.expires >= later.completed):
                    raise ConfigurationError("A member's training periods for one service cannot overlap.")
        object.__setattr__(self, "training_records", records)
        orders = _items(self.allocation_orders, "Service allocation orders")
        if orders and (self.business is BusinessId.ASSIST_IN_CHARGE
                or self.business not in _WEEKLY_BUSINESSES and not isinstance(self.business, CustomBusinessId)):
            raise ConfigurationError("Service allocation orders apply to ordinary services.")
        if any(type(row) is not tuple or len(row) != 2 or type(row[0]) is not int
               or row[0] not in range(-1, 7) for row in orders):
            raise ConfigurationError("An order must apply to the service or one weekday.")
        if len({scope for scope, _ in orders}) != len(orders):
            raise ConfigurationError("Set only one allocation order for each scope.")
        object.__setattr__(self, "allocation_orders", tuple(sorted(
            (scope, _normalize_allocation_order(order))
            for scope, order in orders)))
        if self.eligibility is not None:
            if not isinstance(self.eligibility, OrdinaryEligibility):
                raise ConfigurationError("Service eligibility requires validated settings.")
            if (self.business is BusinessId.ASSIST_IN_CHARGE
                    or self.business not in _WEEKLY_BUSINESSES and not isinstance(self.business, CustomBusinessId)):
                raise ConfigurationError("Ordinary service eligibility does not replace Supervisor or CP rules.")
        object.__setattr__(self, "workload_weight", normalize_workload_weight(self.workload_weight))
        if (self.workload_weight is not None and self.business not in _WEEKLY_BUSINESSES
                and not isinstance(self.business, CustomBusinessId)):
            raise ConfigurationError("CP workload uses minutes, not ordinary duty-point weights.")
        _positive_integer(self.capacity, "Capacity")
        if self.capacity > 20:
            raise ConfigurationError("One service can retain at most 20 display rows.")
        if any(seat > self.capacity for _, order in self.allocation_orders if isinstance(order, FixedAllocation)
               for seat, _ in order.owners):
            raise ConfigurationError("A fixed duty position must be within this service's staffing count.")
        if type(self.archived) is not bool or self.archived and self.enabled:
            raise ConfigurationError("Archived must be a boolean; archived services must be disabled.")
        if self.archived and self.business not in _WEEKLY_BUSINESSES and not isinstance(self.business, CustomBusinessId):
            raise ConfigurationError("Archival applies to ordinary services, not CP groups.")
        if type(self.public_visible) is not bool:
            raise ConfigurationError("Public visibility must be a boolean.")
        if not self.public_visible and self.business not in _WEEKLY_BUSINESSES and not isinstance(self.business, CustomBusinessId):
            raise ConfigurationError("Only ordinary services use public roster visibility.")
        if self.location_id is not None:
            _validate_location_id(self.location_id)
            if self.business not in _WEEKLY_BUSINESSES and not isinstance(self.business, CustomBusinessId):
                raise ConfigurationError("Managed default locations apply to ordinary services.")
        object.__setattr__(self, "display_name", _display_text(self.display_name))
        object.__setattr__(self, "display_name_zh", _display_text(self.display_name_zh))
        if isinstance(self.business, CustomBusinessId) and (
            not self.display_name or not re.search(r"[A-Za-z]", self.display_name)
            or any("\u3400" <= char <= "\u9fff" for char in self.display_name)
        ):
            raise ConfigurationError("An additional ordinary service requires an English display name.")
        overrides = _items(self.seat_display, "Seat display")
        if (len(overrides) > 20 or any(type(row) is not tuple or len(row) != 3
                or type(row[0]) is not int or not 1 <= row[0] <= self.capacity for row in overrides)):
            raise ConfigurationError("Seat display settings require existing seat numbers (up to twenty).")
        normalized = [(index, _display_text(name), _display_text(location)) for index, name, location in overrides]
        if len({index for index, _, _ in normalized}) != len(normalized):
            raise ConfigurationError("Each seat can have only one display setting.")
        object.__setattr__(self, "seat_display", tuple(sorted(row for row in normalized if row[1] or row[2])))
        owners = _items(self.assist_owners, "Assist weekday/seat owners")
        if owners and self.business is not BusinessId.ASSIST_IN_CHARGE:
            raise ConfigurationError("Only Assist can have weekday/seat owners.")
        if any(type(item) is not tuple or len(item) != 3 or type(item[0]) is not int
               or item[0] not in range(5) or type(item[1]) is not int or not 1 <= item[1] <= self.capacity
               or type(item[2]) is not str or not item[2].strip() or len(item[2]) > 128 for item in owners):
            raise ConfigurationError("Assist owners require weekday, seat and an explicit person ID.")
        if len({item[:2] for item in owners}) != len(owners):
            raise ConfigurationError("Each Assist weekday/seat has exactly one owner.")
        if any(identity == other and abs(day - next_day) <= 1 for index, (day, _, identity) in enumerate(owners)
               for next_day, _, other in owners[index + 1:]):
            raise ConfigurationError("An Assist owner cannot cover duplicate or consecutive weekdays.")
        object.__setattr__(self, "assist_owners", tuple(sorted(owners)))
        if not isinstance(self.times, DutyTimes):
            raise TimeWindowError("Business hours require explicit DutyTimes.")
        if type(self.enabled) is not bool:
            raise ConfigurationError("Enabled must be an explicit boolean decision.")
        if self.room is None:
            if self.business is not BusinessId.ASSIST_IN_CHARGE and self.location_id is None:
                raise ConfigurationError("A room is required for this business, including CP groups.")
        elif not isinstance(self.room, str) or not self.room.strip() or any(
            ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF or char in "\u0085\u2028\u2029"
            for char in self.room
        ):
            raise ConfigurationError("Room must be nonempty single-line Unicode text.")
        else:
            object.__setattr__(self, "room", self.room.strip())
        if self.business in _WEEKLY_BUSINESSES or isinstance(self.business, CustomBusinessId):
            days = _items(self.open_weekdays, "Ordinary open weekdays")
            if any(type(day) is not int or day not in range(5) for day in days):
                raise ConfigurationError("Ordinary open weekdays must be integers 0 through 4.")
            if len(set(days)) != len(days):
                raise ConfigurationError("Ordinary open weekdays must not repeat.")
            object.__setattr__(self, "open_weekdays", tuple(sorted(days)))
        elif self.open_weekdays is not None:
            raise ConfigurationError("CP uses selected actual dates, never ordinary weekday restrictions.")


def _policy_businesses(values: object, expected: tuple[BusinessId, ...]) -> tuple[BusinessSettings, ...]:
    posts = _items(values, "Business settings")
    if not all(isinstance(post, BusinessSettings) for post in posts):
        raise ConfigurationError("Every business requires BusinessSettings.")
    extras = tuple(post for post in posts if isinstance(post.business, CustomBusinessId))
    if (len({post.business for post in posts}) != len(posts)
            or {post.business for post in posts if not isinstance(post.business, CustomBusinessId)} != set(expected)
            or (extras and expected != _WEEKLY_BUSINESSES)):
        raise ConfigurationError("Each business of this schedule mode must appear exactly once.")
    if sum(post.capacity for post in posts if not post.archived) > 20:
        raise ConfigurationError("At most 20 display rows are allowed, including disabled but not archived services.")
    by_business = {post.business: post for post in posts}
    return tuple(by_business[business] for business in expected) + extras


FRIDAY_FAIR_ORDER = ("friday_duties", "supervisor_duties", "last_friday")
FRIDAY_LIST_ORDER = ("rotation_priority",)


@dataclass(frozen=True)
class SupervisorRotation:
    """One regular Supervisor seat with fixed weekdays and an ordered Friday pool."""
    friday_order: tuple[str, ...]
    preferred_substitute: str | None = None
    fallback_groups: tuple[tuple[str, ...], ...] = ()
    friday_priorities: tuple[str, ...] = FRIDAY_FAIR_ORDER

    def __post_init__(self) -> None:
        if type(self.friday_priorities) not in (tuple, list):
            raise ConfigurationError("Friday priorities require an ordered list.")
        priorities = tuple(self.friday_priorities)
        if priorities != FRIDAY_LIST_ORDER and (
                len(priorities) != len(FRIDAY_FAIR_ORDER) or any(key not in priorities for key in FRIDAY_FAIR_ORDER)):
            raise ConfigurationError("Choose list rotation or order all three Friday criteria once.")
        object.__setattr__(self, "friday_priorities", priorities)
        if type(self.friday_order) not in (list, tuple):
            raise ConfigurationError("Friday rotation requires an ordered person list.")
        order = tuple(self.friday_order)
        if (type(self.fallback_groups) not in (list, tuple) or len(self.fallback_groups) > 8
                or any(type(group) not in (list, tuple) or not group for group in self.fallback_groups)):
            raise ConfigurationError('Choose up to eight nonempty additional Supervisor groups.')
        groups = tuple(tuple(group) for group in self.fallback_groups)
        fallback = tuple(identity for group in groups for identity in group)
        if len(fallback) > 1000:
            raise ConfigurationError('Additional Supervisor groups support up to 1,000 named people.')
        people = order + fallback + (() if self.preferred_substitute is None else (self.preferred_substitute,))
        if any(type(identity) is not str or not 1 <= len(identity) <= 64 or identity != identity.strip()
               for identity in people):
            raise ConfigurationError("Supervisor settings require explicit person identities.")
        if not order or len(set(order)) != len(order):
            raise ConfigurationError("Choose at least one Friday candidate, with each person listed once.")
        if len(set(fallback)) != len(fallback):
            raise ConfigurationError('Each person may appear in only one additional Supervisor group.')
        object.__setattr__(self, "friday_order", order)
        object.__setattr__(self, "fallback_groups", groups)


@dataclass(frozen=True)
class OrdinaryAllocation:
    """Opt-in ordering and limits for ordinary assignments, not attendance."""
    priorities: tuple[str, ...] = ("workload", "duties", "grade_ascending")
    history_window: str = "school_year"
    rolling_weeks: int | None = None
    max_duties_per_week: int | None = None
    max_duties_per_period: int | None = None

    def __post_init__(self):
        object.__setattr__(self, "priorities", validate_allocation_priorities(self.priorities))
        if self.history_window not in ("school_year", "rolling_weeks"):
            raise ConfigurationError("Choose a school year or rolling calendar weeks.")
        if self.history_window == "rolling_weeks":
            if type(self.rolling_weeks) is not int or not 1 <= self.rolling_weeks <= 52:
                raise ConfigurationError("Choose 1 to 52 rolling calendar weeks.")
        elif self.rolling_weeks is not None:
            raise ConfigurationError("A school-year window does not take a rolling week count.")
        for value in (self.max_duties_per_week, self.max_duties_per_period):
            if value is not None and (type(value) is not int or not 1 <= value <= 2**31-1):
                raise ConfigurationError("Assignment limits must be positive whole numbers or unset.")


def _validate_location_id(value):
    if type(value) is not str or re.fullmatch(r"location_[0-9a-f]{32}", value) is None:
        raise ConfigurationError("A managed location needs its stable identity.")


@dataclass(frozen=True)
class ManagedLocation:
    id: str
    name: str
    archived: bool = False

    def __post_init__(self):
        _validate_location_id(self.id)
        name = _display_text(self.name)
        if not name or type(self.archived) is not bool:
            raise ConfigurationError("A managed location requires a name and an archive status.")
        object.__setattr__(self, "name", name)


@dataclass(frozen=True)
class WeeklyPolicy:
    businesses: tuple[BusinessSettings, ...]
    supervisor_rotation: SupervisorRotation | None = None
    display_order: tuple[BusinessId | CustomBusinessId, ...] = ()
    allocation: OrdinaryAllocation | None = None
    locations: tuple[ManagedLocation, ...] = ()

    def __post_init__(self) -> None:
        posts = _policy_businesses(self.businesses, _WEEKLY_BUSINESSES)
        locations = _items(self.locations, "Managed locations")
        if any(not isinstance(location, ManagedLocation) for location in locations):
            raise ConfigurationError("Managed locations require typed settings.")
        by_id = {location.id: location for location in locations}
        active_names = [location.name.casefold() for location in locations if not location.archived]
        if len(by_id) != len(locations) or len(set(active_names)) != len(active_names):
            raise ConfigurationError("Managed location identities and active names must be distinct.")
        if any(post.location_id is not None and post.location_id not in by_id for post in posts):
            raise ConfigurationError("Each selected location must exist in the school-year directory.")
        if locations:
            posts = tuple(replace(post, room=by_id[post.location_id].name)
                          if post.location_id is not None else post for post in posts)
        object.__setattr__(self, "locations", locations)
        if self.allocation is not None and not isinstance(self.allocation, OrdinaryAllocation):
            raise ConfigurationError("Ordinary allocation requires validated settings.")
        object.__setattr__(self, "businesses", posts)
        order = _items(self.display_order, "Service display order")
        if order and (any(not is_business_id(identity) for identity in order)
                      or len(order) != len(posts)
                      or len(set(order)) != len(order)
                      or set(order) != {post.business for post in posts}):
            raise ConfigurationError("Display order must list every service exactly once.")
        object.__setattr__(self, "display_order", order)
        if self.supervisor_rotation is not None:
            assist = posts[0]
            if not isinstance(self.supervisor_rotation, SupervisorRotation) or assist.capacity != 1:
                raise ConfigurationError("Mixed Supervisor scheduling requires one Supervisor seat.")
            owners = {day for day, _, identity in assist.assist_owners}
            if 4 in owners or (assist.enabled and set(assist.open_weekdays) - {4} - owners):
                raise ConfigurationError("Choose a fixed Supervisor for each open Monday to Thursday. Friday uses the rotation.")

    @property
    def uses_allocation(self) -> bool:
        return self.allocation is not None or any(
            isinstance(order, (tuple, OrderedAllocation))
            for post in self.businesses if not post.archived for _, order in post.allocation_orders)

    def scoped_assignment(self, business, weekday):
        post = next((post for post in self.businesses if post.business == business), None)
        if post is None or not post.allocation_orders:
            return -1, None
        orders = dict(post.allocation_orders)
        scope = weekday if weekday in orders else -1
        return scope, orders.get(scope)

    def requires_manual_assignment(self, business, weekday):
        return self.scoped_assignment(business, weekday)[1] == "manual"

    def fixed_candidates(self, key):
        _, order = self.scoped_assignment(key.business, key.duty_date.weekday())
        if isinstance(order, FixedAllocation):
            for seat, person in order.owners:
                if seat == key.seat_index:
                    return (person, *(backup for backup in order.backups if backup != person))
        return ()

    def ordered_allocation(self, key):
        scope, order = self.scoped_assignment(key.business, key.duty_date.weekday())
        return (scope, order.members) if isinstance(order, OrderedAllocation) else None

    def allocation_for(self, business, weekday):
        _, priorities = self.scoped_assignment(business, weekday)
        if not isinstance(priorities, tuple):
            return self.allocation
        return replace(self.allocation or OrdinaryAllocation(), priorities=priorities)

    @property
    def display_businesses(self) -> tuple[BusinessSettings, ...]:
        """Presentation order only; scheduling keeps the canonical business order."""
        if not self.display_order:
            return self.businesses
        posts = {post.business: post for post in self.businesses}
        return tuple(posts[identity] for identity in self.display_order)


@dataclass(frozen=True)
class CpPolicy:
    businesses: tuple[BusinessSettings, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "businesses", _policy_businesses(self.businesses, _CP_BUSINESSES))


def default_weekly_policy() -> WeeklyPolicy:
    window = TimeWindow("15:40", "17:00")
    times = DutyTimes(window, window)
    # Room 407 opens after prefect reporting; retain the full service window.
    study_times = DutyTimes(TimeWindow("15:45", "17:00"), window, linked=False)
    return WeeklyPolicy((
        BusinessSettings(BusinessId.ASSIST_IN_CHARGE, None, 1, times, open_weekdays=(0, 1, 2, 3, 4)),
        BusinessSettings(BusinessId.STUDY_ROOM, "407", 1, study_times, open_weekdays=(0, 1, 2, 3, 4)),
        BusinessSettings(BusinessId.HOMEWORK_COMPLETION, "406", 2, times, open_weekdays=(0, 1, 2, 3, 4)),
        BusinessSettings(BusinessId.FORM_1_STUDY_GROUP, "202", 2, times, enabled=False, open_weekdays=(0, 2, 3)),
    ))


def default_cp_policy(
    *, f1_room: str | None = None, f2_room: str | None = None, f3_room: str | None = None,
) -> CpPolicy:
    """Supply this activity's rooms; no previous year's rooms are inferred."""
    window = TimeWindow("08:55", "12:00")
    times = DutyTimes(window, window)
    return CpPolicy(tuple(
        BusinessSettings(business, room, 2, times)
        for business, room in zip(_CP_BUSINESSES, (f1_room, f2_room, f3_room), strict=True)
    ))


def _actual_date(value: date) -> None:
    if type(value) is not date:
        raise ScheduleDateError("An actual date is required, not a datetime, weekday or text.")


def _dates(values: object) -> tuple[date, ...]:
    dates = _items(values, "Actual dates")
    for value in dates:
        _actual_date(value)
    if len(set(dates)) != len(dates):
        raise ScheduleDateError("Actual dates must not repeat.")
    return tuple(sorted(dates))


@dataclass(frozen=True)
class SeatKey:
    duty_date: date
    business: BusinessId | CustomBusinessId
    seat_index: int

    def __post_init__(self) -> None:
        _actual_date(self.duty_date)
        if not is_business_id(self.business):
            raise ConfigurationError("Seat key requires a stable business identity.")
        _positive_integer(self.seat_index, "Seat index")

    @property
    def value(self) -> str:
        return f"{self.duty_date.isoformat()}:{self.business.value}:{self.seat_index}"


@dataclass(frozen=True)
class ApprovedUnavailable:
    seat: SeatKey
    approval_reference: str

    def __post_init__(self) -> None:
        if not isinstance(self.seat, SeatKey):
            raise ConfigurationError("An approved unavailable exception requires a SeatKey.")
        if not isinstance(self.approval_reference, str) or not self.approval_reference.strip():
            raise ConfigurationError("An unavailable seat requires an explicit approval reference.")


@dataclass(frozen=True)
class ScheduleExceptions:
    closed_dates: tuple[date, ...] = ()
    unavailable: tuple[ApprovedUnavailable, ...] = ()
    reopened: tuple[SeatKey, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "closed_dates", _dates(self.closed_dates))
        entries = _items(self.unavailable, "Approved unavailable seats")
        if not all(isinstance(entry, ApprovedUnavailable) for entry in entries):
            raise ConfigurationError("Unavailable seats require explicit approved exceptions.")
        if len({entry.seat for entry in entries}) != len(entries):
            raise ConfigurationError("Approved unavailable seats must not repeat.")
        object.__setattr__(self, "unavailable", entries)
        reopened = _items(self.reopened, "Reopened seats")
        if not all(isinstance(seat, SeatKey) for seat in reopened) or len(set(reopened)) != len(reopened):
            raise ConfigurationError("Reopened seats must have unique actual-date identities.")
        object.__setattr__(self, "reopened", tuple(sorted(reopened, key=lambda seat: seat.value)))


@dataclass(frozen=True)
class CompiledSeat:
    key: SeatKey
    state: SeatState
    context: CompiledRow | None = None


@dataclass(frozen=True)
class CompiledRow:
    business: BusinessId | CustomBusinessId
    business_name: str
    room: str | None
    seat_index: int
    opening: TimeWindow
    service: TimeWindow
    service_minutes: int
    seats: tuple[CompiledSeat, ...]
    custom_display: bool = False
    base_room: str | None = None


@dataclass(frozen=True)
class CompiledSchedule:
    mode: ScheduleMode
    policy: WeeklyPolicy | CpPolicy
    dates: tuple[date, ...]
    rows: tuple[CompiledRow, ...]


def rows_by_seat(schedule: CompiledSchedule) -> dict[SeatKey, CompiledRow]:
    """Index frozen context by actual duty identity, including its date."""
    return {seat.key: seat.context or row for row in schedule.rows for seat in row.seats}


def row_for_seat(schedule: CompiledSchedule, key: SeatKey) -> CompiledRow:
    """Resolve a single duty without borrowing another date's room or hours."""
    return next(seat.context or row for row in schedule.rows
                if (row.business, row.seat_index) == (key.business, key.seat_index)
                for seat in row.seats if seat.key == key)


def compile_weekly(
    policy: WeeklyPolicy, monday: date, *, exceptions: ScheduleExceptions = ScheduleExceptions(),
    closed_services: frozenset[tuple[date, BusinessId | CustomBusinessId]] = frozenset(),
) -> CompiledSchedule:
    if not isinstance(policy, WeeklyPolicy):
        raise ConfigurationError("Ordinary compilation requires WeeklyPolicy.")
    _actual_date(monday)
    if monday.weekday() != 0:
        raise ScheduleDateError("An ordinary schedule must start on Monday.")
    if monday > date.max - timedelta(days=4):
        raise ScheduleDateError("The five ordinary dates exceed the supported calendar.")
    return _compile(policy, tuple(monday + timedelta(days=offset) for offset in range(5)), exceptions,
                    closed_services=closed_services)


def compile_weekly_date(
    policy: WeeklyPolicy, duty_date: date, *, exceptions: ScheduleExceptions = ScheduleExceptions(),
    closed_services: frozenset[tuple[date, BusinessId | CustomBusinessId]] = frozenset(),
) -> CompiledSchedule:
    """Compile one actual day using the ordinary policy and exception rules."""
    if not isinstance(policy, WeeklyPolicy):
        raise ConfigurationError("Ordinary compilation requires WeeklyPolicy.")
    _actual_date(duty_date)
    return _compile(policy, (duty_date,), exceptions, closed_services=closed_services)


def compile_cp(
    policy: CpPolicy, *, start: date, end: date, selected_dates: tuple[date, ...],
    rooms_confirmed: bool = False, exceptions: ScheduleExceptions = ScheduleExceptions(),
    closed_services: frozenset[tuple[date, BusinessId | CustomBusinessId]] = frozenset(),
) -> CompiledSchedule:
    if not isinstance(policy, CpPolicy):
        raise ConfigurationError("CP compilation requires CpPolicy.")
    if rooms_confirmed is not True:
        raise ConfigurationError("Explicitly confirm this CP activity's actual rooms.")
    _actual_date(start)
    _actual_date(end)
    if start > end:
        raise ScheduleDateError("CP start date must not be after its end date.")
    dates = _dates(selected_dates)
    if not dates:
        raise ScheduleDateError("Explicitly select at least one CP actual date.")
    if any(day < start or day > end for day in dates):
        raise ScheduleDateError("Every selected CP date must be inside the activity range.")
    return _compile(policy, dates, exceptions, closed_services=closed_services)


def _compile(
    policy: WeeklyPolicy | CpPolicy, dates: tuple[date, ...], exceptions: ScheduleExceptions,
    *, closed_services: frozenset[tuple[date, BusinessId | CustomBusinessId]] = frozenset(),
) -> CompiledSchedule:
    if not isinstance(exceptions, ScheduleExceptions):
        raise ConfigurationError("Schedule exceptions require explicit ScheduleExceptions.")
    selected_dates = frozenset(dates)
    if not set(exceptions.closed_dates).issubset(selected_dates):
        raise ScheduleDateError("A closed date must be one of the selected actual dates.")
    unavailable = {entry.seat for entry in exceptions.unavailable}
    reopened = frozenset(exceptions.reopened)
    capacities = {post.business: post.capacity for post in policy.businesses if not post.archived}
    # Validate the few exceptions directly instead of materializing a second
    # complete date/seat matrix solely to test membership.
    if any(
        key.duty_date not in selected_dates
        or key.seat_index > capacities.get(key.business, 0)
        for key in unavailable | reopened
    ):
        raise ConfigurationError("A seat exception must identify an existing date and seat.")
    closed_dates = frozenset(exceptions.closed_dates)
    rows = []
    for post in policy.businesses:
        if post.archived:
            continue
        overrides = {index: (name, location) for index, name, location in post.seat_display}
        for index in range(1, post.capacity + 1):
            seats = []
            for day in dates:
                key = SeatKey(day, post.business, index)
                # Whole-day closure takes presentation precedence; the policy
                # still retains the business's own enabled/weekday decisions.
                if day in closed_dates:
                    state = SeatState.DAY_CLOSED
                elif ((day, post.business) in closed_services or not post.enabled
                      or (post.open_weekdays is not None and day.weekday() not in post.open_weekdays)):
                    state = SeatState.BUSINESS_CLOSED
                else:
                    state = SeatState.REQUIRED
                if key in unavailable:
                    if state is not SeatState.REQUIRED:
                        raise ConfigurationError("An already closed seat cannot also be approved unavailable.")
                    state = SeatState.UNAVAILABLE
                if key in reopened:
                    if state not in (SeatState.BUSINESS_CLOSED, SeatState.UNAVAILABLE):
                        raise ConfigurationError("Only a closed individual seat can be reopened.")
                    _, seat_room = overrides.get(index, (None, None))
                    if post.business is not BusinessId.ASSIST_IN_CHARGE and not (seat_room or post.room):
                        raise ConfigurationError("A reopened seat requires a designated room.")
                    state = SeatState.REQUIRED
                seats.append(CompiledSeat(key, state))
            name, location = overrides.get(index, (None, None))
            custom_display = bool(name or post.display_name or location)
            rows.append(CompiledRow(
                post.business, name or post.display_name or _BUSINESS_NAMES[post.business], location or post.room, index,
                post.times.opening, post.times.service, post.times.service.minutes, tuple(seats),
                custom_display=custom_display, base_room=post.room if custom_display else None,
            ))
    return CompiledSchedule(
        ScheduleMode.WEEKLY if isinstance(policy, WeeklyPolicy) else ScheduleMode.CP,
        policy, dates, tuple(rows),
    )
