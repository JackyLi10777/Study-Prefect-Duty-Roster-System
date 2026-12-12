"""Pure, date-specific eligibility. Persistence owns ordering, never wall clocks.

The permanent weekday baseline is not a materialized view of today's temporary
changes. Matching committed changes win by sequence; expiry simply stops a
change matching. Preview changes are explicitly marked and cannot be persisted
as scheduling evidence.
"""
from dataclasses import dataclass
from datetime import date
import hashlib
import json


@dataclass(frozen=True)
class AvailabilityChange:
    person_id: str
    weekday: int
    allowed: bool
    sequence: int
    command_id: str
    request_id: str | None = None
    start: date | None = None
    end: date | None = None
    recurring: bool = False

    def __post_init__(self):
        if (not self.person_id or type(self.weekday) is not int or not 0 <= self.weekday <= 6
                or type(self.allowed) is not bool or type(self.sequence) is not int or self.sequence < 1
                or not self.command_id or type(self.recurring) is not bool or (self.start is None) != (self.end is None)):
            raise ValueError("Invalid availability change contract.")
        if self.start is not None and (type(self.start) is not date or type(self.end) is not date or self.start > self.end):
            raise ValueError("Availability bounds must be inclusive ordered dates.")

    def applies(self, day):
        return day.weekday() == self.weekday and (self.start is None or self.start <= day <= self.end)


@dataclass(frozen=True)
class AvailabilityDecision:
    person_id: str
    duty_date: date
    allowed: bool
    sequence: int = 0
    command_id: str | None = None
    request_id: str | None = None
    preview: bool = False
    membership_id: str | None = None
    membership_version: int = 0
    blocker: str | None = None
    questionnaire_allowed: bool | None = None

    def __post_init__(self):
        if (type(self.person_id) is not str or not self.person_id or type(self.duty_date) is not date
                or type(self.allowed) is not bool or type(self.sequence) is not int or self.sequence < 0
                or type(self.preview) is not bool
                or (self.sequence == 0 and (self.command_id is not None or self.request_id is not None))
                or (self.sequence > 0 and (type(self.command_id) is not str or not self.command_id))
                or (self.request_id is not None and type(self.request_id) is not str)):
            raise ValueError("Invalid dated availability decision evidence.")
        if (type(self.membership_version) is not int or self.membership_version < 0
                or (self.membership_id is None) != (self.membership_version == 0)
                or self.blocker not in {None, "membership_not_effective", "questionnaire_ineligible", "questionnaire_continuing"}
                or (self.blocker is not None and self.allowed)):
            raise ValueError("Invalid membership eligibility evidence.")
        if (self.questionnaire_allowed is not None and (type(self.questionnaire_allowed) is not bool
                or self.blocker not in {"questionnaire_ineligible", "questionnaire_continuing"})
                or self.blocker == "questionnaire_continuing" and self.questionnaire_allowed is None):
            raise ValueError("Continuing questionnaire evidence requires its underlying availability.")

    def payload(self):
        result = [self.person_id, self.duty_date.isoformat(), self.allowed, self.sequence,
                  self.command_id, self.request_id, self.preview]
        if self.membership_id is not None or self.blocker is not None:
            result.extend((self.membership_id, self.membership_version, self.blocker))
        if self.questionnaire_allowed is not None:
            result.append(self.questionnaire_allowed)
        return result


@dataclass(frozen=True)
class AvailabilityResolution:
    team_id: str
    rule_profile: str
    decisions: tuple[AvailabilityDecision, ...]
    revision: int
    fingerprint: str

    def for_person(self, identity):
        return tuple(item for item in self.decisions if item.person_id == identity)


def resolve_availability(*, team_id, rule_profile, baselines, dates, changes=(), preview_changes=(), questionnaire_commands=()):
    """Resolve one explicit team/profile; baselines map stable IDs to weekdays.

    CP's baseline is all selected actual dates, independently of Regular days.
    Caller supplies only changes belonging to this team/profile. Each temporary
    item retains its own scope; multiple Wednesdays are never folded together.
    """
    if not team_id or rule_profile not in {"weekly", "cp"}:
        raise ValueError("An explicit team and supported rule profile are required.")
    dates = tuple(sorted(set(dates)))
    if not dates or len(dates) > 366 or any(type(day) is not date for day in dates):
        raise ValueError("Resolve 1–366 explicit actual dates.")
    people = tuple(sorted(baselines))
    if len(people) > 10000:
        raise ValueError("Availability input exceeds the bounded directory size.")
    changes, preview_changes = tuple(changes), tuple(preview_changes)
    by_person = {identity: [] for identity in people}
    seen = set()
    for item in changes:
        if not isinstance(item, AvailabilityChange) or item.person_id not in by_person or item.sequence in seen:
            raise ValueError("Changes require unique committed sequences and known people.")
        seen.add(item.sequence)
        by_person[item.person_id].append(item)
    for item in preview_changes:
        if not isinstance(item, AvailabilityChange) or item.person_id not in by_person:
            raise ValueError("Preview changes require known people.")
    decisions = []
    for identity in people:
        baseline = frozenset(baselines[identity])
        for day in dates:
            candidates = [item for item in by_person[identity] if item.applies(day)]
            from .questionnaire_availability import winning_change
            winning = winning_change(candidates, questionnaire_commands=questionnaire_commands)
            previews = [item for item in preview_changes if item.person_id == identity and item.applies(day)]
            if previews:
                winning = max(previews, key=lambda item: item.sequence)
            decisions.append(AvailabilityDecision(identity, day,
                winning.allowed if winning else rule_profile == "cp" or day.weekday() in baseline,
                winning.sequence if winning else 0, winning.command_id if winning else None,
                winning.request_id if winning else None, bool(previews)))
    revision = max(seen, default=0)
    payload = [team_id, rule_profile, revision, [item.payload() for item in decisions]]
    fingerprint = hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()
    return AvailabilityResolution(team_id, rule_profile, tuple(decisions), revision, fingerprint)


def available_on(person, day, *, rule_profile="weekly", continuing=False):
    """Frozen projections fail closed outside their explicitly resolved horizon."""
    if person.dated_availability is not None:
        return any(item.duty_date == day and (item.allowed or continuing
            and item.blocker == "questionnaire_continuing" and item.questionnaire_allowed)
            for item in person.dated_availability)
    return rule_profile == "cp" or day.weekday() in person.available_days


def membership_allows_date(person, day, *, continuing=False):
    """Weekday consent/retention cannot manufacture membership eligibility."""
    return person.dated_availability is None or any(item.duty_date == day
        and (item.blocker is None or continuing and item.blocker == "questionnaire_continuing")
        for item in person.dated_availability)


def questionnaire_blocks_new_assignment(person, day):
    return person.dated_availability is not None and any(item.duty_date == day
        and item.blocker in {"questionnaire_ineligible", "questionnaire_continuing"}
        for item in person.dated_availability)


def frozen_payload(person):
    if person.dated_availability is None:
        return {}
    return {"datedAvailability": [item.payload() for item in person.dated_availability],
            "availabilityFingerprint": person.availability_fingerprint}


def frozen_fields(raw):
    if "datedAvailability" not in raw:
        return {}
    values = tuple(AvailabilityDecision(item[0], date.fromisoformat(item[1]), *item[2:])
                   for item in raw["datedAvailability"])
    if (not values or any(item.person_id != raw["id"] or type(item.allowed) is not bool
            or type(item.sequence) is not int or item.sequence < 0 or item.preview for item in values)
            or len({item.duty_date for item in values}) != len(values)):
        raise ValueError("Invalid frozen availability evidence.")
    fingerprint = raw["availabilityFingerprint"]
    if type(fingerprint) is not str or len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
        raise ValueError("Missing availability source fingerprint.")
    return {"dated_availability": values, "availability_fingerprint": fingerprint}
