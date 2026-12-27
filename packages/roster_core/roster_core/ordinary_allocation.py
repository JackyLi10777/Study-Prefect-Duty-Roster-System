"""Dated published assignment evidence and opt-in ordinary allocation rules.

Facts describe arrangements, never attendance. Undated legacy totals are not
converted into dates or treated as evidence that someone has never served.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import math

from roster_policy.configurable import BusinessId, CustomBusinessId, SeatKey, parse_business_id
from .ordinary_fairness import ordinary_duty_weight
from .generator import _form_rank, _normalized_history_priority_multiplier


@dataclass(frozen=True)
class OrdinaryAssignmentFact:
    publication_id: str
    publication_version: int
    person_id: str
    seat: SeatKey
    workload_weight: float
    # The later assignment's own rule governs a window reaching into an earlier roster.
    rolling_cap: tuple[int, int] | None = None

    def __post_init__(self):
        if any(type(value) is not str or not value or len(value) > 128
               for value in (self.publication_id, self.person_id)):
            raise ValueError("Assignment evidence requires publication and person identities.")
        if type(self.publication_version) is not int or self.publication_version < 1:
            raise ValueError("Assignment evidence requires a positive publication version.")
        if not isinstance(self.seat, SeatKey):
            raise ValueError("Assignment evidence requires an actual-date seat.")
        ordinary_duty_weight(self.seat.business)
        if (type(self.workload_weight) not in (int, float) or not math.isfinite(self.workload_weight)
                or not .25 <= self.workload_weight <= 4):
            raise ValueError("Assignment evidence requires its frozen ordinary workload weight.")
        if self.rolling_cap is not None:
            if (type(self.rolling_cap) is not tuple or len(self.rolling_cap) != 2
                    or any(type(n) is not int for n in self.rolling_cap)
                    or not 1 <= self.rolling_cap[0] <= 52 or not 1 <= self.rolling_cap[1] <= 2**31 - 1
                    or self.seat.business is BusinessId.ASSIST_IN_CHARGE):
                raise ValueError("Invalid rolling assignment limit.")


@dataclass(frozen=True)
class OrdinaryHistory:
    facts: tuple[OrdinaryAssignmentFact, ...]
    complete_since: tuple[tuple[str, date], ...] = ()
    # Stable person and dated seat within the single series under revision.
    current_nonservice: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        facts = tuple(self.facts)
        if any(not isinstance(item, OrdinaryAssignmentFact) for item in facts):
            raise ValueError("Ordinary history requires typed assignment evidence.")
        facts = tuple(sorted(facts, key=lambda item: (item.publication_id, item.seat.value, item.person_id)))
        if len({(item.publication_id, item.seat) for item in facts}) != len(facts):
            raise ValueError("An effective published seat must occur only once in history.")
        versions = defaultdict(set)
        for item in facts:
            versions[item.publication_id].add(item.publication_version)
        if any(len(value) > 1 for value in versions.values()):
            raise ValueError("History must use one effective version of each publication.")
        coverage = tuple(self.complete_since)
        if (any(type(item) is not tuple or len(item) != 2 or type(item[0]) is not str
                or not item[0] or type(item[1]) is not date for item in coverage)
                or len({item[0] for item in coverage}) != len(coverage)):
            raise ValueError("History coverage requires one actual start date per person.")
        corrections = tuple(self.current_nonservice)
        if any(type(pair) is not tuple or len(pair) != 2 or any(type(v) is not str or not v for v in pair)
               for pair in corrections) or len(set(corrections)) != len(corrections):
            raise ValueError("A non-service correction requires a unique person and seat.")
        object.__setattr__(self, "current_nonservice", tuple(sorted(corrections)))
        object.__setattr__(self, "facts", facts)
        object.__setattr__(self, "complete_since", tuple(sorted(coverage)))

    def payload(self):
        result = {"facts": [[item.publication_id, item.publication_version, item.person_id,
                 [item.seat.duty_date.isoformat(), item.seat.business.value, item.seat.seat_index],
                 item.workload_weight, *(item.rolling_cap or ())] for item in self.facts],
                "completeSince": [[identity, day.isoformat()] for identity, day in self.complete_since]}

        # Preserve the canonical bytes of existing drafts and publications.
        if self.current_nonservice:
            result["currentNonservice"] = [list(pair) for pair in self.current_nonservice]
        return result

    @classmethod
    def decode(cls, raw):
        if type(raw) is not dict or set(raw) - {"currentNonservice"} != {"facts", "completeSince"}:
            raise ValueError("Invalid ordinary history fields.")
        return cls(tuple(OrdinaryAssignmentFact(identity, version, person,
            SeatKey(date.fromisoformat(seat[0]), parse_business_id(seat[1]), seat[2]), weight, tuple(cap) or None)
            for identity, version, person, seat, weight, *cap in raw["facts"]),
            tuple((identity, date.fromisoformat(day)) for identity, day in raw["completeSince"]),
            tuple((person, cell) for person, cell in raw.get("currentNonservice", ())))


def _rolling_window(day, weeks):
    monday = day - timedelta(days=day.weekday())
    return monday - timedelta(weeks=weeks - 1), monday + timedelta(days=6)


class AllocationContext:
    """One validated evidence capture, shared by ranking and all cap checks."""
    def __init__(self, history, year_start, policy_for_date, history_multiplier=1.0):
        if not isinstance(history, OrdinaryHistory):
            raise ValueError("Configured allocation requires a dated ordinary history capture (which may be empty).")
        self.history = history
        self.nonservice = frozenset(history.current_nonservice)
        self.year_start = year_start
        self.policy_for_date = policy_for_date
        if type(history_multiplier) not in (int, float):
            raise ValueError("History multiplier must be numeric, not boolean.")
        self.history_multiplier = _normalized_history_priority_multiplier(history_multiplier)
        self.by_person = defaultdict(list)
        self.published_windows = defaultdict(set)
        for fact in history.facts:
            self.by_person[fact.person_id].append(fact)
            if fact.rolling_cap:
                weeks, limit = fact.rolling_cap
                start, end = _rolling_window(fact.seat.duty_date, weeks)
                self.published_windows[fact.person_id].add((limit, start, end))
        self.coverage = dict(history.complete_since)
        self._periods = {}
        self._historical = {}
        self._settings = {}
        self._rotations = {}
        self._rotation_anchors = {}

    def counts(self, seat, person_id):
        return not self.nonservice or (person_id, seat.value) not in self.nonservice

    def settings(self, key):
        scope = (key.duty_date, key.business)
        if scope not in self._settings:
            self._settings[scope] = self.policy_for_date(key.duty_date).allocation_for(key.business, key.duty_date.weekday())
        return self._settings[scope]

    def rotation(self, key):
        marker = (key.duty_date, key.business)
        if marker not in self._rotations:
            self._rotations[marker] = self.policy_for_date(key.duty_date).ordered_allocation(key)
        return self._rotations[marker]

    def has_ranking(self, key):
        return self.rotation(key) is not None or self.settings(key) is not None

    def period(self, key):
        if key.duty_date not in self._periods:
            settings = self.policy_for_date(key.duty_date).allocation
            start, end = date(self.year_start, 9, 1), date(self.year_start + 1, 8, 31)
            if settings is not None and settings.history_window == "rolling_weeks":
                start, end = _rolling_window(key.duty_date, settings.rolling_weeks)
            self._periods[key.duty_date] = start, end
        return self._periods[key.duty_date]

    def facts(self, person_id, start, end):
        cache_key = person_id, start, end
        if cache_key not in self._historical:
            self._historical[cache_key] = tuple(item for item in self.by_person[person_id]
                                               if start <= item.seat.duty_date <= end)
        return self._historical[cache_key]

    def _ordered_rank(self, key, person, assigned, rotation):
        scope, members = rotation
        if person.id not in members:
            return len(members), person.name, person.id
        start, _ = self.period(key)
        def belongs(seat):
            return seat.business == key.business and (scope == -1 or seat.duty_date.weekday() == scope)
        def position(seat, identity):
            return seat.duty_date, seat.seat_index, identity
        marker = (key.duty_date, key.business)
        if marker not in self._rotation_anchors:
            self._rotation_anchors[marker] = max(
                (position(fact.seat, identity) for identity in members
                 for fact in self.facts(identity, start, key.duty_date - timedelta(days=1)) if belongs(fact.seat)), default=None)
        previous = self._rotation_anchors[marker]
        earlier_in_draft = (position(seat, owner.id) for seat, owner in assigned.items()
            if owner.id in members and belongs(seat) and self.counts(seat, owner.id) and start <= seat.duty_date
            and (seat.duty_date, seat.seat_index) < (key.duty_date, key.seat_index))
        latest_draft = max(earlier_in_draft, default=None)
        if latest_draft is not None and (previous is None or latest_draft > previous):
            previous = latest_draft
        cursor = members.index(previous[2]) + 1 if previous else 0
        return (members.index(person.id) - cursor) % len(members), person.name, person.id

    def _experience(self, key, person_id, start, published):
        # The roster under review is absent from historical facts. Its earlier
        # published seats count here, without duplicating duties or workload.
        other = sum(fact.seat.business == key.business
                    for fact in self.facts(person_id, start, key.duty_date - timedelta(days=1)))
        return other + sum(owner.id == person_id and seat.business == key.business
                           and start <= seat.duty_date < key.duty_date and self.counts(seat, person_id)
                           for seat, owner in published.items())

    def _mentoring_match(self, key, person, assigned, start, published):
        """Prefer a complementary partner at this location, never reserve a person or seat."""
        post = next(p for p in self.policy_for_date(key.duty_date).businesses if p.business == key.business)
        if post.capacity < 2:
            return False
        rooms = {index: room for index, _, room in post.seat_display if room}
        room = rooms.get(key.seat_index, post.room)
        balance = 0
        for other, peer in assigned.items():
            if (other == key or other.duty_date != key.duty_date or other.business != key.business
                    or rooms.get(other.seat_index, post.room) != room or not self.counts(other, peer.id)):
                continue
            if peer.needs_mentoring:
                balance += 1
            elif self._experience(key, peer.id, start, published):
                balance -= 1
        if person.needs_mentoring:
            return balance < 0
        return balance > 0 and self._experience(key, person.id, start, published) > 0

    def rank(self, key, person, assigned, *, published=False):
        """assigned maps seats to people; includes locked Supervisor duties."""
        rotation = self.rotation(key)
        if rotation is not None:
            return self._ordered_rank(key, person, assigned, rotation)
        settings = self.settings(key)
        start, end = self.period(key)
        past = self.facts(person.id, start, key.duty_date - timedelta(days=1))
        own = [seat for seat, owner in assigned.items() if owner.id == person.id
               and start <= seat.duty_date <= end and seat != key and self.counts(seat, person.id)]
        workload = self.history_multiplier * sum(item.workload_weight for item in past) + sum(
            ordinary_duty_weight(seat.business, self.policy_for_date(seat.duty_date)) for seat in own)
        last = max([item.seat.duty_date for item in past]
                   + [seat.duty_date for seat in own if seat.duty_date < key.duty_date], default=None)
        # No dated evidence is unknown, unless complete coverage of the chosen
        # period is explicitly supplied. This is not a lifetime 'never served'.
        known = last is not None or self.coverage.get(person.id, date.max) <= start
        grade = _form_rank(person.form)
        values = {"workload": workload, "duties": len(past) + len(own),
                  "grade_ascending": (grade == 99, grade),
                  "grade_descending": (grade == 99, -grade),
                  "longest_wait": (not known, (last or start).toordinal())}
        if "same_service_experience" in settings.priorities:
            values["same_service_experience"] = -self._experience(key, person.id, start, assigned if published else {})
        if "mentoring_support" in settings.priorities:
            values["mentoring_support"] = 0 if self._mentoring_match(key, person, assigned, start, assigned if published else {}) else 1
        return tuple(values[name] for name in settings.priorities) + (person.name, person.id)

    def remaining_limits(self, key, person_id, assigned):
        """Signed room in each applicable window, including saved and staged duties."""
        settings = self.settings(key)
        if key.business is BusinessId.ASSIST_IN_CHARGE or not self.counts(key, person_id):
            return
        windows = self.published_windows.get(person_id, ())
        if not windows and (settings is None or
                (settings.max_duties_per_week is None and settings.max_duties_per_period is None)):
            return
        own = [seat for seat, person in assigned.items() if person.id == person_id and self.counts(seat, person_id)]

        def remaining(limit, start, end):
            used = len(self.facts(person_id, start, end)) + sum(start <= seat.duty_date <= end for seat in own)
            return limit - used, start, end

        if settings is not None and settings.max_duties_per_week is not None:
            yield "weekly_limit", *remaining(settings.max_duties_per_week, *_rolling_window(key.duty_date, 1))
        if settings is not None and settings.max_duties_per_period is not None:
            yield "period_limit", *remaining(settings.max_duties_per_period, *self.period(key))
        for limit, start, end in windows:
            if start <= key.duty_date <= end:
                yield "period_limit", *remaining(limit, start, end)

    def violations(self, key, person_id, assigned):
        return tuple(dict.fromkeys(reason for reason, left, _, _ in self.remaining_limits(key, person_id, assigned)
                                   if left < 0))

    def adding_violations(self, key, person, assigned):
        proposed = {**assigned, key: person}
        return tuple(sorted({reason for seat, owner in proposed.items() if owner.id == person.id
                             for reason in self.violations(seat, person.id, proposed)}))


def uses_dated_history(dates, policy_for_date, history):
    if any(policy_for_date(day).uses_allocation for day in dates):
        return True
    if history is not None:
        # Even the default order uses workload from retained duties on this roster.
        if history.current_nonservice:
            return True
        # A later published limit can reach back into a roster with no ranking rules.
        for fact in history.facts:
            if fact.rolling_cap:
                start, end = _rolling_window(fact.seat.duty_date, fact.rolling_cap[0])
                if any(start <= day <= end for day in dates):
                    return True
    return False


def context_for_plan(plan, history=None):
    from .assist_seats import plan_policy
    history = plan.ordinary_history if history is None else history
    def policy_for_date(day):
        return plan_policy(plan, day)
    if not uses_dated_history(plan.schedule.dates, policy_for_date, history):
        return None
    return AllocationContext(history, plan.policy_ref.year_start, policy_for_date, plan.history_multiplier)


def validate_allocation(plan, history=None, *, frozen=False):
    context = context_for_plan(plan, history)
    if context is None:
        return
    people = {person.id: person for person in plan.people}
    assigned = {cell.key: people[cell.prefect_id] for cell in plan.cells if cell.state == "assigned"}
    for key, person in assigned.items():
        # Older rotation-only snapshots could carry facts without applying a cap
        # here. Preserve their readability, but check every new assignment.
        if frozen and context.settings(key) is None:
            continue
        reasons = context.violations(key, person.id, assigned)
        if reasons:
            raise ValueError("Ordinary assignment exceeds configured " + ", ".join(reasons) + ".")
