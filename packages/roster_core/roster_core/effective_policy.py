"""Date-selected policy references and daily compilation; never choose by the clock.

The calendar references existing immutable policy revisions. Its baseline is
explicit: saving a newer policy cannot retrospectively change an earlier day.
This module does not activate settings, assign people or mutate issued rosters.
"""
from dataclasses import dataclass, replace
from datetime import date, timedelta
import json
from typing import Callable

from roster_core.policy_settings import PolicyRevision, PolicySettingsError
from roster_policy.configurable import (
    BusinessId, CompiledSchedule, CustomBusinessId, ScheduleExceptions, TimeWindow,
    compile_weekly_date, is_business_id, parse_business_id,
)
from roster_policy.policy_codec import encode_weekly_policy, decode_weekly_policy


@dataclass(frozen=True)
class PolicyPeriod:
    start: date
    end: date
    policy_ref: PolicyRevision

    def __post_init__(self):
        if type(self.start) is not date or type(self.end) is not date or self.start > self.end:
            raise PolicySettingsError('Choose an increasing inclusive policy period.')
        if not isinstance(self.policy_ref, PolicyRevision):
            raise PolicySettingsError('Choose an existing policy revision.')
        year = self.policy_ref.year_start
        if not date(year, 9, 1) <= self.start <= self.end <= date(year + 1, 8, 31):
            raise PolicySettingsError('A policy period must stay within its school year.')


OPERATIONAL_EVENT_KINDS = ('public_holiday', 'school_holiday', 'special_timetable', 'examination', 'school_activity')


@dataclass(frozen=True)
class OperationalEvent:
    start: date
    end: date
    kind: str
    name: str
    close_all: bool
    services: tuple[BusinessId | CustomBusinessId, ...] = ()
    window: TimeWindow | None = None

    def __post_init__(self):
        if (type(self.start) is not date or type(self.end) is not date or self.start > self.end
                or self.kind not in OPERATIONAL_EVENT_KINDS or type(self.close_all) is not bool
                or type(self.name) is not str or not 1 <= len(self.name) <= 120
                or self.name != self.name.strip() or not self.name.isprintable()):
            raise PolicySettingsError('Enter a calendar event name, category and inclusive dates.')
        if (type(self.services) is not tuple or any(not is_business_id(item) for item in self.services)
                or len(set(self.services)) != len(self.services) or self.window is not None and not isinstance(self.window, TimeWindow)
                or self.close_all and (self.services or self.window is not None)):
            raise PolicySettingsError('Choose all-day closure, selected services or a closure time range.')
        object.__setattr__(self, 'services', tuple(sorted(self.services, key=lambda service: service.value)))

    @property
    def sort_key(self):
        return (self.start, self.end, self.kind, self.name, self.close_all, tuple(item.value for item in self.services),
                self.window.start if self.window else '', self.window.end if self.window else '')

    def closes_service(self, business, service):
        if not self.services and self.window is None:
            return self.close_all
        return ((not self.services or business in self.services) and
                (self.window is None or self.window.start < service.end and service.start < self.window.end))

    def payload(self):
        payload = [self.start.isoformat(), self.end.isoformat(), self.kind, self.name, self.close_all]
        if self.services or self.window is not None:
            payload.extend(([service.value for service in self.services],
                            [self.window.start, self.window.end] if self.window is not None else None))
        return payload

    @classmethod
    def from_payload(cls, value):
        if type(value) is not list or len(value) not in (5, 7):
            raise PolicySettingsError('Invalid calendar event document.')
        start, end, kind, name, close_all = value[:5]
        services, window = value[5:] if len(value) == 7 else ((), None)
        return cls(date.fromisoformat(start), date.fromisoformat(end), kind, name, close_all,
                   tuple(parse_business_id(identity) for identity in services),
                   TimeWindow(*window) if window is not None else None)


def operational_closures(policy, dates, events, exceptions):
    if not events:
        return exceptions, frozenset()
    closed_days = set(exceptions.closed_dates)
    closed_services = set()
    for day in dates:
        active = tuple(event for event in events if event.start <= day <= event.end)
        if day in closed_days or any(event.close_all for event in active):
            closed_days.add(day)
        else:
            closed_services.update((day, post.business) for post in policy.businesses
                                   if any(event.closes_service(post.business, post.times.service) for event in active))
    return replace(exceptions, closed_dates=tuple(sorted(closed_days))), frozenset(closed_services)


def validate_operational_events(dates, events):
    if (type(events) is not tuple or any(
            type(event) is not OperationalEvent or not any(event.start <= day <= event.end for day in dates)
            for event in events) or events != tuple(sorted(set(events), key=lambda event: event.sort_key))):
        raise PolicySettingsError('Freeze each distinct calendar event for a selected duty date.')


def validate_calendar_versions(dates, versions):
    years = {day.year if day.month >= 9 else day.year - 1 for day in dates}
    if type(versions) is not tuple or any(
            type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not int or pair[0] not in years
            or type(pair[1]) is not int or not 0 <= pair[1] < 2**63 for pair in versions
    ) or versions != tuple(sorted(dict(versions).items())):
        raise PolicySettingsError('Freeze one reviewed calendar version for each applicable school year.')


@dataclass(frozen=True)
class PolicyCalendar:
    baseline: PolicyRevision
    periods: tuple[PolicyPeriod, ...] = ()
    events: tuple[OperationalEvent, ...] = ()

    def __post_init__(self):
        if not isinstance(self.baseline, PolicyRevision):
            raise PolicySettingsError('Choose an explicit baseline policy revision.')
        if type(self.periods) is not tuple or not all(isinstance(p, PolicyPeriod) for p in self.periods):
            raise PolicySettingsError('Policy periods must be an immutable sequence.')
        periods = tuple(sorted(self.periods, key=lambda period: period.start))
        known = {self.baseline.revision: self.baseline}
        previous = None
        for period in periods:
            reference = period.policy_ref
            if reference.year_start != self.baseline.year_start:
                raise PolicySettingsError('Policy periods must belong to the same school year.')
            if previous is not None and period.start <= previous.end:
                raise PolicySettingsError('Active policy periods must not overlap, including their end dates.')
            if reference.revision in known and known[reference.revision] != reference:
                raise PolicySettingsError('One policy revision cannot identify different settings.')
            known[reference.revision] = reference
            previous = period
        object.__setattr__(self, 'periods', periods)
        year = self.baseline.year_start
        if type(self.events) is not tuple or any(
                type(event) is not OperationalEvent or not date(year, 9, 1) <= event.start <= event.end <= date(year + 1, 8, 31)
                for event in self.events):
            raise PolicySettingsError('Calendar events must stay within their school year.')
        if len(set(self.events)) != len(self.events):
            raise PolicySettingsError('Calendar events must be distinct.')
        object.__setattr__(self, 'events', tuple(sorted(self.events, key=lambda event: event.sort_key)))

    def for_date(self, duty_date: date) -> PolicyRevision:
        year = self.baseline.year_start
        if type(duty_date) is not date or not date(year, 9, 1) <= duty_date <= date(year + 1, 8, 31):
            raise PolicySettingsError('Choose a duty date within this calendar’s school year.')
        return next((period.policy_ref for period in self.periods
                     if period.start <= duty_date <= period.end), self.baseline)


def encode_policy_calendar(calendar: PolicyCalendar) -> str:
    """Store references, not another copy of every policy's settings."""
    payload = {
        'schemaVersion': 1, 'yearStart': calendar.baseline.year_start,
        'baselineRevision': calendar.baseline.revision,
        'periods': [{'start': item.start.isoformat(), 'end': item.end.isoformat(),
                     'policyRevision': item.policy_ref.revision} for item in calendar.periods],
    }
    if calendar.events:
        payload['events'] = [item.payload() for item in calendar.events]
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def decode_policy_calendar(document: str, read_revision: Callable[[int, int], PolicyRevision]) -> PolicyCalendar:
    """Resolve exact versions through the existing policy repository."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise PolicySettingsError('Duplicate policy calendar field.')
            result[key] = value
        return result

    try:
        raw = json.loads(document, object_pairs_hook=unique)
        if (type(raw) is not dict or set(raw) - {'events'} != {'schemaVersion', 'yearStart', 'baselineRevision', 'periods'}
                or type(raw['schemaVersion']) is not int or raw['schemaVersion'] != 1
                or type(raw['yearStart']) is not int or not 1 <= raw['yearStart'] <= 9998
                or type(raw['periods']) is not list):
            raise PolicySettingsError('Invalid policy calendar document.')
        references = [raw['baselineRevision']]
        periods = []
        for item in raw['periods']:
            if type(item) is not dict or set(item) != {'start', 'end', 'policyRevision'}:
                raise PolicySettingsError('Invalid policy period document.')
            periods.append((date.fromisoformat(item['start']), date.fromisoformat(item['end']), item['policyRevision']))
            references.append(item['policyRevision'])
        if any(type(revision) is not int or not 1 <= revision <= 2**63 - 1 for revision in references):
            raise PolicySettingsError('Policy references must be positive revision numbers.')
        resolved = {revision: read_revision(raw['yearStart'], revision) for revision in dict.fromkeys(references)}
        if any(not isinstance(value, PolicyRevision) or (value.year_start, value.revision) != (raw['yearStart'], key)
               for key, value in resolved.items()):
            raise PolicySettingsError('The repository returned a different policy reference.')
        result = PolicyCalendar(resolved[raw['baselineRevision']], tuple(
            PolicyPeriod(start, end, resolved[revision]) for start, end, revision in periods),
            tuple(OperationalEvent.from_payload(value) for value in raw.get('events', ())))
        # Keep stored intent canonical, including dates and period ordering.
        if json.loads(encode_policy_calendar(result)) != raw:
            raise PolicySettingsError('Policy dates and ordering must be canonical.')
        return result
    except (TypeError, KeyError, json.JSONDecodeError, ValueError) as error:
        if isinstance(error, PolicySettingsError):
            raise
        raise PolicySettingsError('Invalid policy calendar document.') from error


@dataclass(frozen=True)
class EffectivePolicyDay:
    duty_date: date
    policy_ref: PolicyRevision
    schedule: CompiledSchedule


def policy_dates_payload(baseline, values):
    revisions = {(baseline.year_start, baseline.revision): baseline}
    for _, reference in values:
        key = reference.year_start, reference.revision
        if key in revisions and revisions[key] != reference:
            raise PolicySettingsError('One frozen policy reference cannot identify different settings.')
        revisions[key] = reference
    return {
        'dates': [[day.isoformat(), reference.year_start, reference.revision] for day, reference in values],
        'revisions': [[year, version, encode_weekly_policy(reference.policy)]
                      for (year, version), reference in sorted(revisions.items())
                      if reference != baseline],
    }


def decode_policy_dates(raw, baseline):
    if type(raw) is not dict or set(raw) != {'dates', 'revisions'}:
        raise PolicySettingsError('Invalid frozen date-policy mapping.')
    revisions = {(baseline.year_start, baseline.revision): baseline}
    for year, version, document in raw['revisions']:
        reference = PolicyRevision(year, version, decode_weekly_policy(document))
        key = year, version
        if key in revisions:
            raise PolicySettingsError('Repeated frozen policy reference.')
        revisions[key] = reference
    values = tuple((date.fromisoformat(day), revisions[year, version]) for day, year, version in raw['dates'])
    if policy_dates_payload(baseline, values) != raw:
        raise PolicySettingsError('Frozen policy references must be canonical and used by a duty date.')
    return values


def compile_frozen_week(baseline, values, monday, *, exceptions=ScheduleExceptions(), operational_events=()):
    """One logical post/slot row; each actual seat retains its own daily context."""
    if type(monday) is not date or monday.weekday() != 0:
        raise PolicySettingsError('An ordinary schedule starts on Monday.')
    expected = tuple(monday + timedelta(days=index) for index in range(5))
    if (type(values) is not tuple or len(values) != 5
            or any(type(item) is not tuple or len(item) != 2 or not isinstance(item[1], PolicyRevision) for item in values)
            or tuple(item[0] for item in values) != expected or values[0][1] != baseline):
        raise PolicySettingsError('Freeze one policy per actual date, starting with the first date’s policy.')
    policy_dates_payload(baseline, values)  # A revision identity must stay unambiguous.
    # Reuse the calendar's year and exception checks, with exact one-day periods.
    by_year = {}
    for day, reference in values:
        by_year.setdefault(reference.year_start, []).append(PolicyPeriod(day, day, reference))
    events_by_year = {year: [] for year in by_year}
    for event in operational_events:
        year = event.start.year if event.start.month >= 9 else event.start.year - 1
        if year not in events_by_year:
            raise PolicySettingsError('A frozen event must belong to a school year of the duty week.')
        events_by_year[year].append(event)
    calendars = tuple(PolicyCalendar(periods[0].policy_ref, tuple(periods), tuple(events_by_year[year]))
                      for year, periods in by_year.items())
    daily = compile_effective_dates(calendars, expected, exceptions=exceptions)
    rows = {}
    for item in daily:
        for row in item.schedule.rows:
            identity = row.business, row.seat_index
            base, seats = rows.setdefault(identity, (row, []))
            seats.extend(replace(seat, context=row) for seat in row.seats)
    # Earlier frozen mappings allowed larger unions even though each day's
    # policy had at most twenty rows. Preserve their existing read contract.
    if len(rows) > 20 and any(post.archived for _, reference in values for post in reference.policy.businesses):
        raise PolicySettingsError('The selected dates require more than 20 displayed rows. Split the period or use the same service identities across dates.')
    business_order = dict.fromkeys(post.business for _, reference in values for post in reference.policy.businesses)
    order = {business: index for index, business in enumerate(business_order)}
    logical = tuple(replace(base, seats=tuple(seats)) for (business, index), (base, seats) in sorted(
        rows.items(), key=lambda item: (order[item[0][0]], item[0][1])))
    return replace(daily[0].schedule, dates=expected, rows=logical)


def compile_effective_dates(
    calendars: tuple[PolicyCalendar, ...], dates: tuple[date, ...], *,
    exceptions: ScheduleExceptions = ScheduleExceptions(),
) -> tuple[EffectivePolicyDay, ...]:
    """Keep each day's own rows, hours and staffing, including across school years.

    Consumers must use these daily contexts for the same seat identities; they
    must not pick a single week's room or hours and apply it to all days.
    Existing assignments and fairness ranking are intentionally not recalculated
    here. They remain owned by the scheduling engine.
    """
    if (type(calendars) is not tuple or not calendars
            or not all(isinstance(item, PolicyCalendar) for item in calendars)):
        raise PolicySettingsError('Select the policy calendars for these duty dates.')
    years = {item.baseline.year_start: item for item in calendars}
    if len(years) != len(calendars):
        raise PolicySettingsError('Select only one policy calendar for each school year.')
    if (type(dates) is not tuple or not dates or any(type(day) is not date for day in dates)
            or dates != tuple(sorted(set(dates)))):
        raise PolicySettingsError('Select unique, ordered duty dates.')
    if not isinstance(exceptions, ScheduleExceptions):
        raise PolicySettingsError('Use the existing dated exception structure.')
    selected = set(dates)
    if (not set(exceptions.closed_dates) <= selected
            or any(item.seat.duty_date not in selected for item in exceptions.unavailable)
            or any(key.duty_date not in selected for key in exceptions.reopened)):
        raise PolicySettingsError('An exception refers to a date outside this schedule.')
    result = []
    for day in dates:
        year = day.year if day.month >= 9 else day.year - 1
        if year not in years:
            raise PolicySettingsError(f'No policy calendar is selected for school year {year}.')
        calendar = years[year]
        reference = calendar.for_date(day)
        scoped = ScheduleExceptions(
            tuple(value for value in exceptions.closed_dates if value == day),
            tuple(item for item in exceptions.unavailable if item.seat.duty_date == day),
            tuple(key for key in exceptions.reopened if key.duty_date == day))
        scoped, closed_services = operational_closures(reference.policy, (day,), calendar.events, scoped)
        schedule = compile_weekly_date(reference.policy, day, exceptions=scoped, closed_services=closed_services)
        result.append(EffectivePolicyDay(day, reference, schedule))
    return tuple(result)
