"""Detached whole-week summaries; dated and legacy accounting never form a union.

Publication history owns dated facts. The old ledger owns legacy facts. This
read use case does not materialize either into the other system's counters.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median, pstdev

from sqlalchemy import select

from nicegui_app.persistence.models import (
    DatedPersonRecord, FairnessLedgerRecord, LeaveAdjustmentRecord, PrefectRecord,
    PublicationRevisionRecord, RosterAssignmentRecord, RosterWeekRecord,
)
from nicegui_app.services.workflow_types import WorkflowError
from nicegui_app.services.roster_presentation import roster_location_label
from roster_core.schedule_draft import draft_kind
from roster_core.ordinary_fairness import ordinary_duty_weight
from roster_core.assist_seats import plan_policy
from nicegui_app.services.ordinary_history import capture_ordinary_history
from roster_policy import DutyPost, SchoolDay, DUTY_SERVICE_TIME_WINDOWS
from roster_policy.configurable import BusinessId, ScheduleMode, SeatState


@dataclass(frozen=True)
class ReportSource:
    identity: str
    week_start: date
    version: int
    policy_version: str
    status: str
    dates: tuple[date, ...]
    history_priority_multiplier: float | None = None


@dataclass(frozen=True)
class PeriodAllocation:
    source_id: str
    source_version: int
    seat: str
    duty_date: date
    business: str
    room: str
    start: str
    end: str
    minutes: int
    points: float
    published_name: str
    published_location: str = ""


@dataclass(frozen=True)
class PeriodPerson:
    person_id: str
    name: str
    active: bool
    duty_count: int
    workload_points: float
    scheduled_minutes: int
    assist_count: int
    baseline_weight: float
    baseline_duties: int
    allocations: tuple[PeriodAllocation, ...]
    role_code: str = ""
    status_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class FairnessPoint:
    week_start: date
    source_id: str
    source_version: int
    cohort_ids: tuple[str, ...]
    minimum: float
    median: float
    maximum: float
    spread: float
    population_stddev: float


@dataclass(frozen=True)
class FairnessSource:
    identity: str
    version: int
    kind: str
    rule_profile: str
    actual_dates: tuple[date, ...]
    status: str


@dataclass(frozen=True)
class CoverageIssue:
    source_id: str
    source_version: int
    duty_date: date
    location: str
    location_zh: str
    start: str
    end: str
    state: str
    count: int


@dataclass(frozen=True)
class PeriodSummaryReport:
    source_domain: str
    generated_at: datetime
    period_start: date | None
    period_end: date | None
    sources: tuple[ReportSource, ...]
    active_prefect_count: int
    published_week_count: int
    recorded_slot_count: int
    active_assignment_count: int
    vacant_slot_count: int
    coverage_rate: float | None
    workload_points: float
    scheduled_minutes: int
    assist_required_count: int
    assist_filled_count: int
    day_closed_count: int | None
    business_closed_count: int | None
    unavailable_count: int | None
    leave_adjustment_count: int | None
    replacement_count: int | None
    fairness_ledger_balanced: bool | None
    contributions: tuple[PeriodPerson, ...]
    trend: tuple[FairnessPoint, ...]
    note_codes: tuple[str, ...]
    fairness_minimum: float
    fairness_median: float
    fairness_maximum: float
    fairness_spread: float
    fairness_population_stddev: float
    requested_start: date | None
    requested_end: date | None
    school_year_scope: int | None = None
    fairness_sources: tuple[FairnessSource, ...] = ()
    coverage_issues: tuple[CoverageIssue, ...] = ()


def report_weeks(start, end, *, scope_year=None):
    """Validate inclusive Monday bounds, with a server-owned Head year scope."""
    for value in (start, end):
        if value is not None and (type(value) is not date or value.weekday() != 0):
            raise WorkflowError("Select Monday week starts for the period summary.")
    if start is not None and end is not None and start > end:
        raise WorkflowError("Report start week must not be after its end week.")
    if scope_year is not None:
        if type(scope_year) is not int or not 1 <= scope_year <= 9998:
            raise WorkflowError("A verified school-year scope is required.")
        first, last = date(scope_year, 9, 1), date(scope_year + 1, 8, 31)
        if any(value is not None and not first <= value <= last for value in (start, end)):
            raise PermissionError("Keep the report in the verified Head school year.")
    return start, end


def _in_period(day, start, end):
    return (start is None or day >= start) and (end is None or day <= end)


def _distribution(values):
    values = tuple(values)
    if not values:
        return (0.0,) * 5
    low, high = min(values), max(values)
    return tuple(round(value, 4) for value in
                 (low, median(values), high, high - low, pstdev(values) if len(values) > 1 else 0.0))


def _cohort(records, published_at):
    # Compatibility with the original report, not a claimed historical register.
    return tuple(row.id for row in records if row.created_at <= published_at
                 and (row.active or row.updated_at > published_at))


def _people(records, allocations):
    by_id = {row.id: row for row in records}
    identities = {row.id for row in records if row.active} | set(allocations)
    result = []
    for identity in identities:
        row = by_id.get(identity)
        entries = tuple(sorted(allocations.get(identity, ()), key=lambda item: (item.duty_date, item.source_id, item.seat)))
        result.append(PeriodPerson(identity, entries[-1].published_name if entries else row.name_zh,
            bool(row and row.active), len(entries), round(sum(item.points for item in entries), 4),
            sum(item.minutes for item in entries), sum(item.business in {BusinessId.ASSIST_IN_CHARGE.value,
                DutyPost.ASSIST_IN_CHARGE.name} for item in entries),
            row.history_weight if row else 0.0, row.history_duties if row else 0, entries,
            getattr(row, "role_code", ""), tuple(code for code, included in (
                ("new_prefect", bool(row and not row.history_weight and not row.history_duties)),
                ("needs_mentoring", bool(row and getattr(row, "needs_mentoring", False))),
                ("assistant_head", bool(row and getattr(row, "role_code", "") == "assistant_head"))) if included)))
    return tuple(sorted(result, key=lambda item: (-item.duty_count, -item.workload_points, item.name, item.person_id)))


def _summary(domain, now, start, end, sources, records, allocations, trend, *, required, filled,
             assist_required, assist_filled, closed=0, business_closed=0, unavailable=0,
             adjustments=None, replacements=None, ledger_balanced=None, notes=()):
    published = tuple(item for item in sources if item.status == "published")
    people = _people(records, allocations)
    return PeriodSummaryReport(domain, now, published[0].week_start if published else start,
        published[-1].week_start if published else end, tuple(sources), sum(bool(row.active) for row in records),
        len(published), required, filled, required - filled,
        round(filled / required * 100, 2) if required else None,
        round(sum(person.workload_points for person in people), 4),
        sum(person.scheduled_minutes for person in people), assist_required, assist_filled,
        closed, business_closed, unavailable, adjustments, replacements, ledger_balanced,
        people, tuple(trend), ("scheduled_not_attendance", "current_restated_not_historical_as_of",
            "cohort_legacy_timestamp_heuristic", *notes),
        *((trend[-1].minimum, trend[-1].median, trend[-1].maximum, trend[-1].spread,
           trend[-1].population_stddev) if trend else _distribution(row.history_weight for row in records if row.active)),
        start, end)


def dated_period_report(current, records, *, now, start=None, end=None, first_publications,
                        ledger_balanced=None, scope_year=None, ordinary_history=None):
    """Pure calculation over an already validated, single-read current snapshot."""
    if ordinary_history is None:
        ordinary_history = capture_ordinary_history(current)
    from nicegui_app.services.study_exception_scope import plan_in_year
    eligible = tuple(value for value in current if scope_year is None or plan_in_year(value.plan, scope_year))
    weekly = tuple(sorted((value for value in eligible if draft_kind(value.plan) == "weekly"),
                          key=lambda value: (value.plan.schedule.dates[0], value.identity.value)))
    selected = tuple(value for value in weekly if _in_period(value.plan.schedule.dates[0], start, end))
    published = tuple(value for value in selected if value.status == "published")
    sources = tuple(ReportSource(value.identity.value, value.plan.schedule.dates[0], value.version,
        f"{value.plan.policy_ref.year_start}/{value.plan.policy_ref.revision}", value.status,
        value.plan.schedule.dates, value.plan.history_multiplier) for value in selected)
    allocations = defaultdict(list)
    coverage = Counter()
    required = filled = assist_required = assist_filled = closed = business_closed = unavailable = 0
    for value in published:
        plan = value.plan
        seats = {seat.key: (seat.state, seat.context or row) for row in plan.schedule.rows for seat in row.seats}
        policies = {day: plan_policy(plan, day) for day in plan.schedule.dates}
        chinese_names = {(day, service.business): service.display_name_zh
            for day, policy in policies.items() for service in policy.businesses if service.display_name_zh}
        for cell in value.plan.cells:
            key = cell.key
            state, row = seats[key]
            closed += state is SeatState.DAY_CLOSED
            business_closed += state is SeatState.BUSINESS_CLOSED
            unavailable += state is SeatState.UNAVAILABLE
            required += state is SeatState.REQUIRED
            assist_required += state is SeatState.REQUIRED and key.business is BusinessId.ASSIST_IN_CHARGE
            location = roster_location_label(key.business, row.business_name, row.room,
                custom_display=row.custom_display, weekly=True)
            if state is not SeatState.REQUIRED or cell.state != "assigned":
                zh = chinese_names.get((key.duty_date, key.business))
                local_location = roster_location_label(key.business, zh, row.room, custom_display=True) if zh else location
                issue = "vacant" if state is SeatState.REQUIRED else state.value
                coverage[value.identity.value, value.version, key.duty_date, location, local_location,
                    row.service.start, row.service.end, issue] += 1
                continue
            filled += 1
            assist_filled += key.business is BusinessId.ASSIST_IN_CHARGE
            allocations[cell.prefect_id].append(PeriodAllocation(value.identity.value, value.version,
                key.value, key.duty_date, key.business.value, row.room or "",
                row.service.start, row.service.end, row.service_minutes,
                ordinary_duty_weight(key.business, policies[key.duty_date]), cell.prefect_name, location))
    # The same manual/legacy base used by current fairness, never raw+ledger twice.
    # Custom ordinary contributions retain true actual dates; CP contributes none.
    allowed_ids = {value.identity.value for value in eligible}
    ordinary = tuple(item for item in ordinary_history.facts if item.publication_id in allowed_ids)
    trend = []
    for value in published:
        cutoff = value.plan.schedule.dates[-1]
        cohort = _cohort(records, first_publications[value.identity.value])
        totals = {row.id: row.history_weight for row in records}
        for item in ordinary:
            if item.seat.duty_date <= cutoff and item.person_id in totals:
                totals[item.person_id] = round(totals[item.person_id] + item.workload_weight, 4)
        trend.append(FairnessPoint(value.plan.schedule.dates[0], value.identity.value, value.version,
            cohort, *_distribution(totals[identity] for identity in cohort)))
    from dataclasses import replace
    report = _summary("dated", now, start, end, sources, records, allocations, trend,
        required=required, filled=filled, assist_required=assist_required, assist_filled=assist_filled,
        closed=closed, business_closed=business_closed, unavailable=unavailable,
        ledger_balanced=ledger_balanced, notes=("whole_regular_weeks_only", "frozen_publication_minutes",
            "dated_trend_current_manual_legacy_base_plus_ordinary_actual_dates",
            "weekly_custom_in_fairness_cp_excluded", "dated_leave_counts_not_legacy_authority"))
    cutoff = max((value.plan.schedule.dates[-1] for value in published), default=None)
    fairness_sources = tuple(FairnessSource(value.identity.value, value.version, draft_kind(value.plan),
        value.plan.schedule.mode.value, value.plan.schedule.dates, value.status) for value in eligible
        if cutoff is not None and value.plan.schedule.mode is ScheduleMode.WEEKLY
        and min(value.plan.schedule.dates) <= cutoff)
    issues = tuple(sorted((CoverageIssue(*key, count) for key, count in coverage.items()),
        key=lambda item: (item.duty_date, item.location, item.start, item.state, item.source_id)))
    return replace(report, fairness_sources=tuple(sorted(fairness_sources, key=lambda item: item.identity)),
        coverage_issues=issues)


class ReportingWorkflowMixin:
    period_report_domains = ("dated", "legacy")

    def build_period_report(self, *, period_start=None, period_end=None, source_domain="dated"):
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            return self._build_period_report(session, period_start=period_start, period_end=period_end,
                                             source_domain=source_domain)

    def _build_period_report(self, session, *, period_start=None, period_end=None,
                             source_domain="dated", scope_year=None):
        """Internal read: a Head facade must verify its actor in this same session."""
        start, end = report_weeks(period_start, period_end, scope_year=scope_year)
        if source_domain not in {"dated", "legacy"}:
            raise WorkflowError("Select dated or legacy source records explicitly.")
        query = select(PrefectRecord) if scope_year is None else select(DatedPersonRecord).where(
            DatedPersonRecord.team_id == "study_prefects", DatedPersonRecord.year_start == scope_year)
        records = tuple(session.scalars(query.order_by(PrefectRecord.id if scope_year is None else DatedPersonRecord.id)))
        balanced = self._fairness_reconciliation(session).balanced
        from dataclasses import replace
        if source_domain == "legacy":
            return replace(self._legacy_period_report(session, records, start, end, scope_year, balanced),
                           school_year_scope=scope_year)
        current = self._current_publications(session)
        first = dict(session.execute(select(PublicationRevisionRecord.schedule_id, PublicationRevisionRecord.created_at)
                                    .where(PublicationRevisionRecord.version == 1)).all())
        return replace(dated_period_report(current, records, now=self._now(), start=start, end=end,
            first_publications=first, ledger_balanced=balanced, scope_year=scope_year,
            ordinary_history=capture_ordinary_history(current, session=session)), school_year_scope=scope_year)

    def _legacy_period_report(self, session, records, start, end, scope_year, balanced):
        query = select(RosterWeekRecord).where(RosterWeekRecord.status == "published")
        if end is not None:
            query = query.where(RosterWeekRecord.week_start <= end)
        if scope_year is not None:
            # Legacy records cover Monday to Friday as a unit. Keep the whole week in the Head's year.
            latest_start = date(scope_year + 1, 8, 31) - timedelta(days=4)
            query = query.where(RosterWeekRecord.week_start >= date(scope_year, 9, 1),
                                RosterWeekRecord.week_start <= latest_start)
        all_weeks = tuple(session.scalars(query.order_by(RosterWeekRecord.week_start, RosterWeekRecord.id)))
        weeks = tuple(week for week in all_weeks if start is None or week.week_start >= start)
        week_by_id = {week.id: week for week in weeks}
        ids = tuple(week_by_id)
        assignments = tuple(session.scalars(select(RosterAssignmentRecord).where(
            RosterAssignmentRecord.roster_week_id.in_(ids)).order_by(RosterAssignmentRecord.id))) if ids else ()
        adjustments = tuple(session.scalars(select(LeaveAdjustmentRecord).where(
            LeaveAdjustmentRecord.roster_week_id.in_(ids)))) if ids else ()
        ledger = tuple(session.scalars(select(FairnessLedgerRecord).where(
            FairnessLedgerRecord.roster_week_id.in_(tuple(week.id for week in all_weeks)))
            .order_by(FairnessLedgerRecord.created_at, FairnessLedgerRecord.id))) if all_weeks else ()
        deltas = defaultdict(list)
        for row in ledger:
            deltas[row.roster_week_id].append(row)
        totals = {row.id: row.history_weight_anchor for row in records}
        trend = []
        for week in all_weeks:
            for row in deltas[week.id]:
                if row.prefect_id in totals:
                    totals[row.prefect_id] = round(totals[row.prefect_id] + row.delta, 4)
            if start is not None and week.week_start < start:
                continue
            cohort = _cohort(records, week.published_at or week.updated_at)
            trend.append(FairnessPoint(week.week_start, str(week.id), week.version, cohort,
                *_distribution(totals[identity] for identity in cohort)))
        allocations = defaultdict(list)
        active = tuple(row for row in assignments if row.status == "active" and row.prefect_id is not None)
        for row in active:
            window = DUTY_SERVICE_TIME_WINDOWS[DutyPost[row.post_code]]
            begin, finish = (int(part[:2]) * 60 + int(part[3:]) for part in window)
            allocations[row.prefect_id].append(PeriodAllocation(str(row.roster_week_id),
                week_by_id[row.roster_week_id].version, str(row.id),
                week_by_id[row.roster_week_id].week_start + timedelta(days=int(SchoolDay[row.day])),
                row.post_code, "", window[0], window[1], finish - begin, row.weight, row.prefect_name_snapshot))
        sources = tuple(ReportSource(str(week.id), week.week_start, week.version, week.policy_version,
                                    week.status, tuple(week.week_start + timedelta(days=i) for i in range(5)),
                                    week.history_priority_multiplier) for week in weeks)
        from dataclasses import replace
        report = _summary("legacy", self._now(), start, end, sources, records, allocations, trend,
            required=len(assignments), filled=len(active),
            assist_required=sum(row.post_code == DutyPost.ASSIST_IN_CHARGE.name for row in assignments),
            assist_filled=sum(row.post_code == DutyPost.ASSIST_IN_CHARGE.name for row in active),
            closed=None, business_closed=None, unavailable=None,
            adjustments=len(adjustments), replacements=sum(row.status == "replaced" for row in adjustments),
            ledger_balanced=balanced, notes=("legacy_records_only_no_dated_union", "legacy_current_policy_minutes",
                "legacy_trend_raw_anchor_plus_published_ledger", "ledger_current_directory_scope",
                "legacy_excluded_cell_counts_not_recorded"))
        return replace(report, fairness_sources=tuple(FairnessSource(str(week.id), week.version,
            "legacy", "weekly", tuple(week.week_start + timedelta(days=i) for i in range(5)), week.status)
            for week in all_weeks))
