"""Integer scheduled-service minutes derived from one current publication read.

These are assigned minutes, not attendance. No current policy, mutable personnel
counter or historical publication revision is queried while projecting a report.
Ordinary and CP contributions are separated by the immutable schedule mode.
Adapters must supply one effective revision per series for both modes.
"""
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date

from roster_policy.configurable import ScheduleMode, parse_business_id, row_for_seat
from .publication import OccupiedSeat, PublicationId, PublicationRevision, effective_occupancy

REPORT_MODES = ("all", "weekly", "cp")


@dataclass(frozen=True)
class ScheduledService:
    source: OccupiedSeat
    published_name: str
    minutes: int
    occupancy_exception: bool = False
    assignment_exception: bool = False
    business_name: str | None = None
    custom_display: bool = False


@dataclass(frozen=True)
class PersonServiceMinutes:
    person_id: str
    weekly_minutes: int
    cp_minutes: int
    entries: tuple[ScheduledService, ...]

    @property
    def total_minutes(self) -> int:
        return self.weekly_minutes + self.cp_minutes


@dataclass(frozen=True)
class ServiceMinutesReport:
    start: date
    end: date
    people: tuple[PersonServiceMinutes, ...]
    publication_versions: tuple[tuple[PublicationId, int], ...]
    mode: str = "all"
    service: str | None = None

    def __post_init__(self):
        if type(self.mode) is not str or self.mode not in REPORT_MODES:
            raise ValueError("Select all, weekly or cp report scope.")

        if self.service is not None:
            parse_business_id(self.service)

    @property
    def total_minutes(self) -> int:
        return sum(person.total_minutes for person in self.people)

    def for_service(self, service: str) -> "ServiceMinutesReport":
        """Project the same dated report onto one published service."""
        selected = parse_business_id(service)
        people = []
        for person in self.people:
            entries = tuple(entry for entry in person.entries if entry.source.seat.business == selected)
            if entries:
                people.append(_person_minutes(person.person_id, entries))
        included = {(entry.source.schedule_id, entry.source.version) for person in people for entry in person.entries}
        return replace(self, people=tuple(people),
                       publication_versions=tuple(item for item in self.publication_versions if item in included),
                       service=selected.value)


def _person_minutes(identity, entries):
    return PersonServiceMinutes(
        identity,
        sum(entry.minutes for entry in entries if entry.source.mode is ScheduleMode.WEEKLY),
        sum(entry.minutes for entry in entries if entry.source.mode is ScheduleMode.CP),
        entries,
    )


def scheduled_service_minutes(
    current_versions: tuple[PublicationRevision, ...], *, start: date, end: date, mode: str = "all",
) -> ServiceMinutesReport:
    """Inclusive actual-date range; callers supply exactly one current per series.

    Retain per-seat names and version provenance, including withdrawn source
    versions, so a zero total remains distinguishable from missing report input.
    People without effective assignments are omitted. Dates are deliberately not
    coerced from strings or datetimes at this domain boundary.
    """
    if type(start) is not date or type(end) is not date or start > end:
        raise ValueError("Select valid start and end dates in chronological order.")
    if type(mode) is not str or mode not in REPORT_MODES:
        raise ValueError("Select all, weekly or cp report scope.")
    current = tuple(current_versions)
    occupancy = effective_occupancy(current)
    # Validate the whole supplied current set before filtering; a selection must
    # not conceal duplicate sources or conflicting cross-mode occupancy.
    current = tuple(value for value in current if mode == "all" or value.plan.schedule.mode.value == mode)
    sources = {value.identity: value for value in current}
    names = {
        value.identity: {cell.key: cell.prefect_name for cell in value.plan.cells if cell.state == "assigned"}
        for value in current
    }
    by_person = defaultdict(list)
    for item in occupancy:
        if start <= item.duty_date <= end and item.schedule_id in sources:
            plan = sources[item.schedule_id].plan
            row = row_for_seat(plan.schedule, item.seat)
            by_person[item.person_id].append(ScheduledService(
                item, names[item.schedule_id][item.seat], row.service_minutes,
                any(grant.anchor.seat == item.seat for grant in plan.occupancy_exceptions),
                any(grant.anchor.seat == item.seat for grant in plan.assignment_exceptions),
                business_name=row.business_name, custom_display=row.custom_display,
            ))
    people = tuple(_person_minutes(identity, tuple(entries)) for identity, entries in sorted(by_person.items()))
    versions = tuple((identity, value.version) for identity, value in sorted(
        sources.items(), key=lambda item: item[0].value,
    ) if any(start <= day <= end for day in value.plan.schedule.dates))
    return ServiceMinutesReport(start, end, people, versions, mode)
