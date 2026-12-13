"""Duty-date calendars reuse existing policies, authority, commands and backups."""
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select

from nicegui_app.persistence.models import OperationCommandRecord
from nicegui_app.persistence.policy_calendar_models import PolicyCalendarRecord
from nicegui_app.persistence.policy_calendars import (
    CALENDAR_OPERATION, calendar_document, calendar_receipt, calendar_scope, read_calendar_document,
)
from nicegui_app.services.maintenance import MaintenanceModeError
from nicegui_app.services.operation_context import head_roster_scope
from nicegui_app.services.transaction_policy_repository import TransactionPolicyRepository
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError, WorkflowMaintenanceError
from roster_core.command_identity import normalize_command_id
from roster_core.effective_policy import OperationalEvent, PolicyCalendar, validate_calendar_versions
from roster_core.policy_settings import PolicyNotFound, PolicySettings


@dataclass(frozen=True)
class PolicyCalendarSnapshot:
    year_start: int
    revision: int
    calendar: PolicyCalendar | None


@dataclass(frozen=True)
class PolicyCalendarResult:
    command_id: str
    snapshot: PolicyCalendarSnapshot
    backup_status: str
    replayed: bool = False
    backup_policy_version: int | None = None


@dataclass(frozen=True)
class ActivityCalendarReview:
    versions: tuple[tuple[int, int], ...] = ()
    events: tuple[OperationalEvent, ...] = ()


def activity_calendar_years(dates):
    return tuple(sorted({day.year if day.month >= 9 else day.year - 1 for day in dates}))


def frozen_activity_calendar(plan, dates):
    years = activity_calendar_years(dates)
    return ActivityCalendarReview(
        tuple((year, version) for year, version in plan.operational_calendar_versions if year in years),
        tuple(event for event in plan.operational_events if any(event.start <= day <= event.end for day in dates)))


def activity_calendar_payload(dates, reviewed):
    if reviewed is None:
        return {}
    validate_calendar_versions(dates, reviewed)
    return {'calendarRevisions': [list(pair) for pair in reviewed]}


def _review_activity_calendars(owner, storage, dates, *, guest):
    if guest:
        from nicegui_app.services.guest_policy_calendars import calendar_snapshot
    versions, events = [], []
    for year in activity_calendar_years(dates):
        if not guest:
            owner._require_calendar_actor(year, session=storage)
        try:
            snapshot = calendar_snapshot(storage, year) if guest else owner._policy_calendar_snapshot(storage, year)
        except PolicyNotFound:
            versions.append((year, 0))
            continue
        versions.append((year, snapshot.revision))
        if snapshot.calendar is not None:
            events.extend(event for event in snapshot.calendar.events if any(event.start <= day <= event.end for day in dates))
    return ActivityCalendarReview(tuple(versions), tuple(sorted(events, key=lambda item: item.sort_key)))


def bind_activity_calendar(owner, storage, dates, reviewed, *, prior=None, guest=False):
    if reviewed is None:
        return frozen_activity_calendar(prior, dates) if prior is not None else ActivityCalendarReview()
    if not reviewed:
        return ActivityCalendarReview()
    actual = _review_activity_calendars(owner, storage, dates, guest=guest)
    if reviewed != actual.versions:
        raise WorkflowConflictError('The school calendar changed. Review the activity dates and calendar again.')
    return actual


def calendar_years(monday):
    return activity_calendar_years(monday + timedelta(days=index) for index in range(5))


def calendar_review_payload(revisions):
    if type(revisions) is not tuple:
        raise ValueError('Review the policy calendar versions for these dates.')
    for item in revisions:
        if type(item) is not tuple or len(item) != 2:
            raise ValueError('Review each school year and calendar version.')
        calendar_scope(*item)
    if revisions != tuple(sorted(dict(revisions).items())):
        raise ValueError('Review one calendar version per school year.')
    return {'calendarRevisions': [list(item) for item in revisions]} if revisions else {}


def select_calendar_week(reference, monday, snapshots, reviewed):
    """Freeze reviewed settings; never refresh existing drafts implicitly."""
    calendar_review_payload(reviewed)
    actual = tuple((item.year_start, item.revision) for item in snapshots)
    if (reviewed and reviewed != actual) or (not reviewed and any(version for _, version in actual)):
        raise WorkflowConflictError('The policy calendar changed. Review the dates and settings before generating.')
    calendars = {item.year_start: item.calendar for item in snapshots}
    if not any(calendars.values()):
        return reference, (), ()
    values = []
    for i in range(5):
        day = monday+timedelta(days=i)
        year = day.year if day.month >= 9 else day.year-1
        calendar = calendars[year]
        if calendar is None and year != reference.year_start:
            raise WorkflowError('Set an explicit baseline calendar for each school year in this week.')
        values.append((day, calendar.for_date(day) if calendar else reference))
    friday = monday + timedelta(days=4)
    events = tuple(sorted((event for calendar in calendars.values() if calendar is not None
                           for event in calendar.events if event.start <= friday and event.end >= monday),
                          key=lambda event: event.sort_key))
    return values[0][1], tuple(values), events


class PolicyCalendarWorkflowMixin:
    def activity_calendar_review(self, dates):
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            return _review_activity_calendars(self, session, dates, guest=False)

    def _calendar_week(self, session, reference, monday, revisions):
        snapshots = tuple(self._policy_calendar_snapshot(session, year) for year in calendar_years(monday))
        return select_calendar_week(reference, monday, snapshots, revisions)

    def _require_calendar_actor(self, year, command_id=None, *, session=None):
        self._require_policy_actor(command_id, session=session)
        scope = head_roster_scope(self)
        if scope is not None and session is not None and scope[1](session)['yearStart'] != year:
            raise PermissionError('The calendar belongs to another Head school year.')

    def _policy_calendar_snapshot(self, session, year, revision=None):
        calendar_scope(year, revision)
        settings = PolicySettings(TransactionPolicyRepository(session, self))
        settings.current(year)  # A calendar cannot create a second unconfigured school year.
        if revision == 0:
            return PolicyCalendarSnapshot(year, 0, None)
        model = PolicyCalendarRecord
        query = select(model).where(model.year_start == year)
        query = query.where(model.revision == revision) if revision is not None else query.order_by(model.revision.desc()).limit(1)
        record = session.scalar(query)
        if record is None:
            if revision is not None:
                raise WorkflowError('This policy calendar version was not found.')
            return PolicyCalendarSnapshot(year, 0, None)
        calendar = read_calendar_document(record.document, year, settings.revision)
        return PolicyCalendarSnapshot(year, record.revision, calendar)

    def policy_calendar(self, year_start, *, revision=None):
        calendar_scope(year_start, revision)
        self._require_calendar_actor(year_start)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_calendar_actor(year_start, session=session)
            return self._policy_calendar_snapshot(session, year_start, revision)

    def save_policy_calendar(self, year_start, calendar, *, expected_revision, command_id):
        calendar_scope(year_start, expected_revision)
        if calendar is not None and (not isinstance(calendar, PolicyCalendar) or calendar.baseline.year_start != year_start):
            raise ValueError('Choose a policy calendar for this school year.')
        command_id = normalize_command_id(command_id)
        self._require_calendar_actor(year_start, command_id)
        raw = calendar_document(calendar)
        payload = {'yearStart': year_start, 'expectedRevision': expected_revision, 'calendar': raw}
        try:
            with self.maintenance.serialized_operation():
                with self._session() as session:
                    self._begin_serialized_write(session)
                    self._require_calendar_actor(year_start, command_id, session=session)
                    if session.get(OperationCommandRecord, command_id) is None:
                        self._assert_business_write_admitted(CALENDAR_OPERATION)
                    command, receipt = self._claim_operation_command(session, operation_type=CALENDAR_OPERATION,
                        command_id=command_id, payload=payload)
                    replayed = receipt is not None
                    if replayed:
                        snapshot = self._calendar_replay(session, command_id, receipt)
                    else:
                        current = self._policy_calendar_snapshot(session, year_start)
                        if current.revision != expected_revision:
                            raise WorkflowConflictError('The policy calendar changed. Review the current periods before saving.')
                        settings = PolicySettings(TransactionPolicyRepository(session, self))
                        if read_calendar_document(raw, year_start, settings.revision) != calendar:
                            raise WorkflowConflictError('The selected policy differs from its saved revision.')
                        snapshot = PolicyCalendarSnapshot(year_start, current.revision+1, calendar)
                        session.add(PolicyCalendarRecord(year_start=year_start, revision=snapshot.revision,
                            document=raw, command_id=command_id))
                        receipt = calendar_receipt(year_start, snapshot.revision, raw)
                        self._audit(session, CALENDAR_OPERATION, None, receipt)
                        self._commit_operation_command(session, record=command, result=receipt, roster_week_id=None)
                    session.commit()
                try:
                    disposition = self._settle_command_backup(command_id)
                except Exception:
                    if self._command_backup_fields(command_id).get('backupPolicyVersion') == 2:
                        raise
                    return PolicyCalendarResult(command_id, snapshot, 'pending', replayed)
                return PolicyCalendarResult(command_id, snapshot, disposition.status, replayed,
                    2 if disposition.version == 2 else None)
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

    def _calendar_replay(self, session, command_id, receipt):
        try:
            year, version = receipt['yearStart'], receipt['calendarRevision']
            calendar_scope(year, version)
            record = session.get(PolicyCalendarRecord, (year, version))
            if record is None or record.command_id != command_id or receipt != calendar_receipt(year, version, record.document):
                raise ValueError('The command does not own this calendar revision.')
            return self._policy_calendar_snapshot(session, year, version)
        except (TypeError, KeyError, ValueError) as error:
            raise WorkflowError('The saved policy calendar receipt is invalid.') from error

    def policy_calendar_command_result(self, *, command_id):
        command_id = normalize_command_id(command_id)
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            command = session.get(OperationCommandRecord, command_id)
            if command is None or command.operation_type != CALENDAR_OPERATION:
                return None
            if command.status != 'committed':
                raise WorkflowError('The policy calendar command has no committed result.')
            snapshot = self._calendar_replay(session, command_id, self._decode_operation_receipt(command.result_json))
            self._require_calendar_actor(snapshot.year_start, session=session)
        disposition = self._read_command_backup(command_id)
        return PolicyCalendarResult(command_id, snapshot, disposition.status, True,
                                    2 if disposition.version == 2 else None)
