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

from .occupancy import minute_of_day


@dataclass(frozen=True)
class DutyRestriction:
    """An approved exception on a date. Only its own release cancels it."""
    request_id: str
    post: str | None = None
    start: str | None = None
    end: str | None = None

    def __post_init__(self):
        if (not self.request_id or (self.post is None and self.start is None)
                or (self.start is None) != (self.end is None)):
            raise ValueError("Select a post, a service interval, or both.")
        if self.post is not None:
            from roster_policy.configurable import parse_business_id
            parse_business_id(self.post)
        if self.start is not None and minute_of_day(self.start) >= minute_of_day(self.end):
            raise ValueError("End time must be later on the same day.")

    @classmethod
    def school_activity(cls, window):
        """One Head setting per person, rule profile, date and exact interval."""
        if type(window) is not dict or set(window) != {"start", "end"} or window["start"] is None:
            raise ValueError("Set the start and end of the school activity.")
        return cls(f"activity:{window['start']}-{window['end']}", **window)

    @property
    def is_school_activity(self):
        return self.request_id.startswith("activity:")

    def overlaps(self, post, start_minute, end_minute):
        return (self.post is None or self.post == post) and (self.start is None or
                (start_minute < minute_of_day(self.end) and minute_of_day(self.start) < end_minute))

    def payload(self):
        return [self.request_id, self.post, self.start, self.end]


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
    restriction: DutyRestriction | None = None

    def __post_init__(self):
        if (not self.person_id or type(self.weekday) is not int or not 0 <= self.weekday <= 6
                or type(self.allowed) is not bool or type(self.sequence) is not int or self.sequence < 1
                or not self.command_id or type(self.recurring) is not bool or (self.start is None) != (self.end is None)):
            raise ValueError("Invalid availability change contract.")
        if self.start is not None and (type(self.start) is not date or type(self.end) is not date or self.start > self.end):
            raise ValueError("Availability bounds must be inclusive ordered dates.")
        if self.restriction and (self.request_id != self.restriction.request_id or self.start is None or self.recurring):
            raise ValueError("A personal duty restriction needs its dated request.")

    def applies(self, day):
        return day.weekday() == self.weekday and (self.start is None or self.start <= day <= self.end)


# Either restriction prevents a new assignment. Only an exact duty on the
# current publication can carry forward, subject to its original availability.
_PAUSED = ("scheduling_paused", "scheduling_continuing")
_QUESTIONNAIRE = ("questionnaire_ineligible", "questionnaire_continuing")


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
    # Original frozen field for availability before the new-assignment restriction.
    questionnaire_allowed: bool | None = None
    restrictions: tuple[DutyRestriction, ...] = ()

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
                or self.blocker not in (None, "membership_not_effective") and not self.blocks_new_assignment
                or (self.blocker is not None and self.allowed)):
            raise ValueError("Invalid membership eligibility evidence.")
        if (self.questionnaire_allowed is not None and (type(self.questionnaire_allowed) is not bool
                or not self.blocks_new_assignment)
                or self.continuing and self.questionnaire_allowed is None):
            raise ValueError("Continuing duty evidence requires its underlying availability.")

    @property
    def scheduling_paused(self):
        return self.blocker in _PAUSED

    @property
    def blocks_new_assignment(self):
        return self.scheduling_paused or self.blocker in _QUESTIONNAIRE

    @property
    def continuing(self):
        return self.blocker in (_PAUSED[1], _QUESTIONNAIRE[1])

    def for_publication(self, retained):
        if not self.blocks_new_assignment:
            return self
        from dataclasses import replace
        blocked, continuing = _PAUSED if self.scheduling_paused else _QUESTIONNAIRE
        return replace(self, blocker=continuing if retained and self.questionnaire_allowed is not None else blocked)

    def permits(self, continuing):
        return self.allowed or bool(continuing and self.continuing and self.questionnaire_allowed)

    def payload(self):
        result = [self.person_id, self.duty_date.isoformat(), self.allowed, self.sequence,
                  self.command_id, self.request_id, self.preview]
        if self.membership_id is not None or self.blocker is not None or self.restrictions:
            result.extend((self.membership_id, self.membership_version, self.blocker))
        if self.questionnaire_allowed is not None or self.restrictions:
            result.append(self.questionnaire_allowed)
        if self.restrictions:
            result.append([rule.payload() for rule in self.restrictions])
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
    proposed = {}
    for item in preview_changes:
        if not isinstance(item, AvailabilityChange) or item.person_id not in by_person:
            raise ValueError("Preview changes require known people.")
        proposed.setdefault(item.person_id, []).append(item)
    from .questionnaire_availability import winning_change
    decisions = []
    for identity in people:
        baseline = frozenset(baselines[identity])
        for day in dates:
            candidates = [item for item in by_person[identity] if item.applies(day)]
            previews = [item for item in proposed.get(identity, ()) if item.applies(day)]
            winning = winning_change([item for item in candidates if not item.restriction],
                                     questionnaire_commands=questionnaire_commands)
            winning = max((item for item in previews if not item.restriction), key=lambda item: item.sequence,
                          default=winning)
            # Day edits affect the baseline only. Personal approvals and Head
            # activity intervals each have independent removal keys.
            latest = {}
            for change in (*candidates, *previews):
                if change.restriction:
                    prior = latest.get(change.request_id)
                    if prior is None or prior.sequence < change.sequence:
                        latest[change.request_id] = change
            restrictions = tuple(row.restriction for _, row in sorted(latest.items()) if not row.allowed)
            decisions.append(AvailabilityDecision(identity, day,
                winning.allowed if winning else rule_profile == "cp" or day.weekday() in baseline,
                winning.sequence if winning else 0, winning.command_id if winning else None,
                winning.request_id if winning else None, bool(previews), restrictions=restrictions))
    revision = max(seen, default=0)
    payload = [team_id, rule_profile, revision, [item.payload() for item in decisions]]
    fingerprint = hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()
    return AvailabilityResolution(team_id, rule_profile, tuple(decisions), revision, fingerprint)


def available_on(person, day, *, rule_profile="weekly", continuing=False):
    """Frozen projections fail closed outside their explicitly resolved horizon."""
    if person.dated_availability is not None:
        return any(item.duty_date == day and item.permits(continuing)
            for item in person.dated_availability)
    return rule_profile == "cp" or day.weekday() in person.available_days


def matching_restrictions(person, day, post, start, end):
    return tuple(rule for item in person.dated_availability or () if item.duty_date == day
                 for rule in item.restrictions if rule.overlaps(post, minute_of_day(start), minute_of_day(end)))


def available_for_duty(person, day, post, start, end, *, rule_profile="weekly", continuing=False):
    return (available_on(person, day, rule_profile=rule_profile, continuing=continuing)
            and not matching_restrictions(person, day, post, start, end))


def available_for_seat(person, key, schedule, *, rule_profile="weekly", continuing=False):
    if not person.dated_availability:
        return available_on(person, key.duty_date, rule_profile=rule_profile, continuing=continuing)
    for item in person.dated_availability:
        if item.duty_date == key.duty_date:
            if not item.permits(continuing):
                return False
            if not item.restrictions:
                return True
            from roster_policy.configurable import row_for_seat
            service = row_for_seat(schedule, key).service
            return not any(rule.overlaps(key.business.value, minute_of_day(service.start), minute_of_day(service.end))
                           for rule in item.restrictions)
    return False


def membership_allows_date(person, day, *, continuing=False):
    """Weekday consent/retention cannot manufacture membership eligibility."""
    return person.dated_availability is None or any(item.duty_date == day
        and (item.blocker is None or continuing and item.continuing)
        for item in person.dated_availability)


def blocks_new_assignment(person, day):
    return person.dated_availability is not None and any(item.duty_date == day
        and item.blocks_new_assignment
        for item in person.dated_availability)


def frozen_payload(person):
    if person.dated_availability is None:
        return {}
    return {"datedAvailability": [item.payload() for item in person.dated_availability],
            "availabilityFingerprint": person.availability_fingerprint}


def frozen_fields(raw):
    if "datedAvailability" not in raw:
        return {}
    def decode(item):
        fields = list(item[2:])
        if len(item) == 12:
            fields[-1] = tuple(DutyRestriction(*rule) for rule in fields[-1])
        return AvailabilityDecision(item[0], date.fromisoformat(item[1]), *fields)

    values = tuple(decode(item) for item in raw["datedAvailability"])
    if (not values or any(item.person_id != raw["id"] or type(item.allowed) is not bool
            or type(item.sequence) is not int or item.sequence < 0 or item.preview for item in values)
            or len({item.duty_date for item in values}) != len(values)):
        raise ValueError("Invalid frozen availability evidence.")
    fingerprint = raw["availabilityFingerprint"]
    if type(fingerprint) is not str or len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
        raise ValueError("Missing availability source fingerprint.")
    return {"dated_availability": values, "availability_fingerprint": fingerprint}
