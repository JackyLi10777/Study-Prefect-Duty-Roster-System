"""Interval facts are distinct from assignment claims and soft reservations.

Intervals are half-open local service minutes on one actual date. This module
does not authorize an overlap or relax a mode's stricter same-day rules.
"""
from dataclasses import dataclass
from datetime import date


def minute_of_day(value):
    if type(value) is not str or len(value) != 5 or value[2] != ":":
        raise ValueError("Service time must use HH:MM.")
    hours, minutes = value[:2], value[3:]
    if not hours.isascii() or not minutes.isascii() or not hours.isdigit() or not minutes.isdigit():
        raise ValueError("Service time must use ASCII HH:MM.")
    hour, minute = int(hours), int(minutes)
    if not 0 <= hour < 24 or not 0 <= minute < 60:
        raise ValueError("Service time is outside one day.")
    return hour * 60 + minute


@dataclass(frozen=True)
class AssignmentInterval:
    namespace: str
    assignment_id: str
    version: int
    team_id: str
    person_id: str
    duty_date: date
    start_minute: int
    end_minute: int

    def __post_init__(self):
        if any(type(value) is not str or not value or value != value.strip() or len(value) > 512
               for value in (self.namespace, self.assignment_id, self.team_id, self.person_id)):
            raise ValueError("An interval needs explicit namespaced assignment, team and person IDs.")
        if type(self.version) is not int or self.version < 1 or type(self.duty_date) is not date:
            raise ValueError("An interval needs a positive version and actual date.")
        if (type(self.start_minute) is not int or type(self.end_minute) is not int
                or not 0 <= self.start_minute < self.end_minute <= 1440):
            raise ValueError("A service interval must be nonempty and contained in one day.")

    @property
    def key(self):
        return self.namespace, self.assignment_id

    def overlaps(self, other):
        return (self.person_id == other.person_id and self.duty_date == other.duty_date
                and self.start_minute < other.end_minute and other.start_minute < self.end_minute)


def replacement_conflicts(current, *, outgoing, incoming):
    """Evaluate a complete replacement set, never against its own outgoing seats."""
    rows = tuple(current)
    if any(not isinstance(item, AssignmentInterval) for item in rows):
        raise ValueError("Use immutable assignment intervals.")
    by_key = {item.key: item for item in rows}
    if len(by_key) != len(rows):
        raise ValueError("Read exactly one current version of each assignment.")
    outgoing = tuple(outgoing)
    if len(set(outgoing)) != len(outgoing) or set(outgoing) - by_key.keys():
        raise ValueError("Outgoing assignments must identify the exact current set.")
    final = {key: row for key, row in by_key.items() if key not in outgoing}
    for row in incoming:
        if not isinstance(row, AssignmentInterval) or row.key in final:
            raise ValueError("An incoming assignment duplicates an unreplaced assignment.")
        final[row.key] = row
    ordered = sorted(final.values(), key=lambda item: (item.person_id, item.duty_date, item.start_minute, item.key))
    conflicts = []
    active = []
    for row in ordered:
        active = [other for other in active if other.person_id == row.person_id and other.duty_date == row.duty_date
                  and other.end_minute > row.start_minute]
        conflicts.extend((other, row) for other in active if row.overlaps(other))
        active.append(row)
    return tuple(conflicts)
