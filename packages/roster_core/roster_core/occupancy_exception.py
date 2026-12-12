"""Exact duty-pair exception facts, not a blanket eligibility override.

Storage must verify each grant against its committed global-authority command.
These values preserve assignment identity, mode and half-open service windows;
neither a name nor a person/date alone can stand in for the accepted conflict.
"""
from dataclasses import dataclass
from datetime import date
import re
from roster_policy.configurable import parse_business_id
from roster_policy.configurable import BusinessId, ScheduleMode, SeatKey, row_for_seat
from .assist_seats import plan_rotation, supervisor_thursday_friday
from .command_identity import normalize_command_id
from .occupancy import minute_of_day


@dataclass(frozen=True)
class OccupancyFact:
    schedule_id: str
    seat: SeatKey
    person_id: str
    mode: ScheduleMode
    start_minute: int
    end_minute: int

    def __post_init__(self):
        if (type(self.schedule_id) is not str or re.fullmatch(r"ROSTER-[0-9a-f]{32}", self.schedule_id) is None
                or not isinstance(self.seat, SeatKey) or not isinstance(self.mode, ScheduleMode)
                or type(self.person_id) is not str or not 1 <= len(self.person_id) <= 64
                or type(self.start_minute) is not int or type(self.end_minute) is not int
                or not 0 <= self.start_minute < self.end_minute <= 1440):
            raise ValueError("An occupancy fact requires an exact person, publication seat, mode and service interval.")

    @property
    def key(self):
        return self.schedule_id, self.seat.value

    def payload(self):
        return [self.schedule_id, [self.seat.duty_date.isoformat(), self.seat.business.value, self.seat.seat_index],
                self.person_id, self.mode.value, self.start_minute, self.end_minute]

    @classmethod
    def decode(cls, raw):
        return cls(raw[0], SeatKey(date.fromisoformat(raw[1][0]), parse_business_id(raw[1][1]), raw[1][2]),
                   raw[2], ScheduleMode(raw[3]), raw[4], raw[5])


@dataclass(frozen=True)
class OccupancyException:
    anchor: OccupancyFact
    other: OccupancyFact
    command_id: str
    source_version: int

    def __post_init__(self):
        if (not isinstance(self.anchor, OccupancyFact) or not isinstance(self.other, OccupancyFact)
                or self.anchor.key == self.other.key or self.anchor.person_id != self.other.person_id
                or not pair_rules(self.anchor, self.other)
                or normalize_command_id(self.command_id) != self.command_id
                or type(self.source_version) is not int or self.source_version < 0):
            raise ValueError("An occupancy exception must identify two distinct same-person assignments with an actual occupancy rule conflict.")

    @property
    def rules(self):
        return pair_rules(self.anchor, self.other)

    def payload(self):
        return [self.anchor.payload(), self.other.payload(), self.command_id, self.source_version]

    @classmethod
    def decode(cls, raw):
        return cls(OccupancyFact.decode(raw[0]), OccupancyFact.decode(raw[1]), raw[2], raw[3])


def pair_rules(left, right, *, plan=None):
    if left.person_id != right.person_id or left.key == right.key:
        return ()
    delta = abs((left.seat.duty_date - right.seat.duty_date).days)
    if delta == 0:
        overlap = left.start_minute < right.end_minute and right.start_minute < left.end_minute
        return ("same_day", "time_overlap") if overlap else ("same_day",)
    if delta == 1 and left.mode is ScheduleMode.WEEKLY and right.mode is ScheduleMode.WEEKLY:
        rotation = plan_rotation(plan) if plan is not None and left.schedule_id == right.schedule_id else None
        if not supervisor_thursday_friday(rotation, left.seat, right.seat, left.person_id):
            return ("consecutive_day",)
    return ()


def fact_for(plan, schedule_id, cell):
    row = row_for_seat(plan.schedule, cell.key)
    return OccupancyFact(schedule_id, cell.key, cell.prefect_id, plan.schedule.mode,
                         minute_of_day(row.service.start), minute_of_day(row.service.end))


def canonical(values):
    values = tuple(values)
    if any(not isinstance(item, OccupancyException) for item in values) or len(set(values)) != len(values):
        raise ValueError("Occupancy exceptions must be unique typed facts.")
    return tuple(sorted(values, key=lambda item: (item.anchor.key, item.other.key, item.command_id)))


def retained(plan, cells, additions=()):
    """Changing an anchor person drops its grant; a new duty needs new review."""
    assigned = {(cell.key, cell.prefect_id) for cell in cells if cell.state == "assigned"}
    return canonical(tuple(item for item in plan.occupancy_exceptions
                           if (item.anchor.seat, item.anchor.person_id) in assigned
                           and (item.other.schedule_id != item.anchor.schedule_id
                                or (item.other.seat, item.other.person_id) in assigned)) + tuple(additions))


def validate(plan):
    grants = plan.occupancy_exceptions
    if type(grants) is not tuple or canonical(grants) != grants:
        raise ValueError("Occupancy exceptions require canonical order.")
    cells = {cell.key: cell for cell in plan.cells if cell.state == "assigned"}
    schedules = {item.anchor.schedule_id for item in grants}
    if len(schedules) > 1:
        raise ValueError("Exception anchors must belong to this one publication.")
    for item in grants:
        cell = cells.get(item.anchor.seat)
        if cell is None or fact_for(plan, item.anchor.schedule_id, cell) != item.anchor:
            raise ValueError("An occupancy exception cannot authorize a changed or removed anchor.")
        if item.other.schedule_id == item.anchor.schedule_id:
            other = cells.get(item.other.seat)
            if other is None or fact_for(plan, item.other.schedule_id, other) != item.other:
                raise ValueError("Both locally exceptional assignments must remain exactly as reviewed.")


def accepts(grants, left, right):
    if left is None or right is None:
        return False
    return any((item.anchor == left and item.other == right) or (item.anchor == right and item.other == left)
               for item in grants)


def check_plan(plan):
    """Check internal and external occupancy separately from leave/qualification."""
    validate(plan)
    grants = plan.occupancy_exceptions
    rotation = plan_rotation(plan)
    schedule = grants[0].anchor.schedule_id if grants else None
    assigned = []
    from .external_duties import conflicts
    people = {person.id: person for person in plan.people}
    for cell in plan.cells:
        if cell.state != "assigned":
            continue
        person = people[cell.prefect_id]
        external = conflicts(person, cell.key, plan.schedule)
        if external:
            from .assignment_exception import accepts_external
            if not accepts_external(plan, cell, person, external):
                raise ValueError("The selected person has an overlapping external hard duty; review cross-team coordination.")
        own = fact_for(plan, schedule, cell) if schedule else None
        for other in plan.occupied:
            if other.person_id != cell.prefect_id:
                continue
            delta = abs((other.duty_date - cell.key.duty_date).days)
            conflict = delta == 0 or (delta == 1 and plan.schedule.mode is ScheduleMode.WEEKLY and other.mode is ScheduleMode.WEEKLY)
            if conflict and not accepts(grants, own, other.assignment):
                raise ValueError("The selected person is not eligible: this arrangement conflicts with an effective duty and needs an exact administrative exception.")
        for before in assigned:
            delta = abs((before.key.duty_date - cell.key.duty_date).days)
            conflict = delta == 0 or (delta == 1 and plan.schedule.mode is ScheduleMode.WEEKLY
                and not supervisor_thursday_friday(rotation, before.key, cell.key, cell.prefect_id))
            if before.prefect_id == cell.prefect_id and conflict:
                other = fact_for(plan, schedule, before) if schedule else None
                if not accepts(grants, own, other):
                    raise ValueError("A person cannot have duplicate or consecutive duties without the specific permitted exception.")
        assigned.append(cell)
