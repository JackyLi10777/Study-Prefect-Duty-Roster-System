"""Frozen cross-team input, separate from Study's same-day and adjacent-day rules."""
from dataclasses import dataclass
from datetime import date
import re
from .occupancy import AssignmentInterval, minute_of_day
from roster_policy.configurable import row_for_seat


def interval_payload(item):
    return [item.namespace, item.assignment_id, item.version, item.team_id, item.person_id,
            item.duty_date.isoformat(), item.start_minute, item.end_minute]


def decode_interval(row):
    return AssignmentInterval(*row[:5], date.fromisoformat(row[5]), *row[6:])


@dataclass(frozen=True)
class ExternalDuties:
    fingerprint: str
    hard: tuple[AssignmentInterval, ...] = ()
    soft: tuple[AssignmentInterval, ...] = ()

    def __post_init__(self):
        if type(self.fingerprint) is not str or re.fullmatch(r"[0-9a-f]{64}", self.fingerprint) is None:
            raise ValueError("External input needs a canonical source/mapping fingerprint.")
        for rows in (self.hard, self.soft):
            if (type(rows) is not tuple or any(not isinstance(item, AssignmentInterval) for item in rows)
                    or tuple(sorted(rows, key=lambda item: item.key)) != rows):
                raise ValueError("External duties need canonical immutable intervals.")
        if len({item.key for item in self.hard + self.soft}) != len(self.hard + self.soft):
            raise ValueError("A source assignment cannot be both hard and soft.")

    def payload(self):
        return {"fingerprint": self.fingerprint, "hard": [interval_payload(item) for item in self.hard],
                "soft": [interval_payload(item) for item in self.soft]}

    @classmethod
    def decode(cls, raw):
        def rows(key):
            return tuple(decode_interval(row) for row in raw[key])
        result = cls(raw["fingerprint"], rows("hard"), rows("soft"))
        if result.payload() != raw:
            raise ValueError("Noncanonical external duty evidence.")
        return result


def frozen_fields(raw):
    return {"external_duties": ExternalDuties.decode(raw["externalDuties"])} if "externalDuties" in raw else {}


def frozen_payload(person):
    evidence = person.external_duties
    if evidence is None:
        return {}
    if not isinstance(evidence, ExternalDuties) or any(item.person_id != person.id for item in evidence.hard + evidence.soft):
        raise ValueError("External evidence belongs to a different person.")
    return {"externalDuties": evidence.payload()}


def conflicts(person, key, schedule, *, soft=False):
    evidence = person.external_duties
    if evidence is None:
        return ()
    row = row_for_seat(schedule, key)
    start, end = minute_of_day(row.service.start), minute_of_day(row.service.end)
    return tuple(item for item in (evidence.soft if soft else evidence.hard) if item.person_id == person.id
        and item.duty_date == key.duty_date and start < item.end_minute and item.start_minute < end)


def validate_people(people):
    for person in people:
        frozen_payload(person)
