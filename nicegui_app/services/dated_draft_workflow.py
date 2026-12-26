"""Dated ordinary draft commands in the existing official transaction lifecycle."""
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import date, timedelta
import hashlib
import logging
from pathlib import Path

from sqlalchemy import select, func, and_, or_

from roster_core.assist_seats import supervisor_history
from roster_core.command_identity import normalize_command_id
from roster_core.dated_draft import WeeklyDraft, DutyCommitment, accepted_assist_ownership, generate_draft, revise_exceptions
from roster_core.dated_draft import locked_cells
from roster_core.schedule_draft import decode_draft, draft_kind, edit_draft, encode_draft
from roster_core.cp_draft import CpDraft
from roster_core.models import Prefect
from roster_core.policy_settings import PolicyRevision, PolicySettings, PolicyVersionConflict
from roster_policy import AssistAssignmentMode, SchoolDay
from roster_policy.configurable import ScheduleExceptions, SeatKey
from nicegui_app.services.policy_calendars import calendar_review_payload
from nicegui_app.persistence.models import (
    BackupObligationRecord, DatedDraftCurrentRecord, DatedDraftRevisionRecord, OperationCommandRecord,
    PrefectRecord, LeaveDeclarationRecord,
    SchoolYearPolicyCurrentRecord, PublicationCurrentRecord, PublicationRebuildRecord,
    PublicationSeriesRecord, PublicationRevisionRecord,
)
from nicegui_app.services.dated_draft_types import (
    DatedDraftCommandResult, DatedDraftSnapshot, draft_identity, draft_version, edit_payload, exception_payload, lock_payload,
)
from nicegui_app.services.dated_command_outcome import _DatedCommandOutcome
from nicegui_app.services.daily_assist import selection_intent, selection_payload, validate_selection_update
from nicegui_app.services.maintenance import CalculationBusyError, MaintenanceModeError
from nicegui_app.services.operation_context import current_operation_actor
from nicegui_app.services.transaction_policy_repository import TransactionPolicyRepository
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError, WorkflowMaintenanceError
from nicegui_app.services.cp_workflow import CpWorkflowMixin
from nicegui_app.services.custom_workflow import CustomWorkflowMixin, prepare_custom
from nicegui_app.services.ordinary_history import (
    fairness_occupancy, ordinary_history_arguments, ranking_history_arguments, series_for_source,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class DatedCalculation:
    """Captured values only: computation cannot keep a Session or ORM row alive."""
    identity: str
    expected_version: int
    reference: PolicyRevision
    monday: date
    people: tuple[Prefect, ...]
    leaves: tuple
    occupied: tuple[DutyCommitment, ...]
    previous: tuple
    exceptions: ScheduleExceptions
    assist_mode: AssistAssignmentMode
    history_multiplier: float
    original: WeeklyDraft | None = None
    changes: tuple = ()
    rebuild: tuple[str, int] | None = None
    revised_exceptions: ScheduleExceptions | None = None
    locks: tuple | None = None
    fixed_cells: tuple = ()
    assist_choices: tuple = ()
    generation_seed: str | None = None
    output_style: str | None = "sing_yin_regular_weekly_v1"
    supervisor_history: tuple[tuple[str, int, int, date | None], ...] = ()
    effective_policies: tuple[tuple[date, PolicyRevision], ...] = ()
    ordinary_history: object | None = None
    operational_events: tuple = ()

    def calculate(self):
        if self.original is not None:
            original = self.original
            if self.revised_exceptions is not None:
                original = revise_exceptions(original, self.revised_exceptions, people=self.people,
                                             leaves=self.leaves, occupied=self.occupied,
                                             **({"ordinary_history": self.ordinary_history} if self.ordinary_history is not None else {}))
            return edit_draft(original, dict(self.changes), people=self.people,
                              leaves=self.leaves, occupied=self.occupied, locks=self.locks,
                              **({"ordinary_history": self.ordinary_history} if self.ordinary_history is not None else {})), {}
        draft = generate_draft(self.reference, self.monday, self.people, exceptions=self.exceptions,
            leaves=self.leaves, occupied=self.occupied, assist_mode=self.assist_mode,
            history_multiplier=self.history_multiplier, previous_assist=dict(self.previous), locked_cells=self.fixed_cells,
            assist_choices=self.assist_choices, generation_seed=self.generation_seed, supervisor_history=self.supervisor_history,
            effective_policies=self.effective_policies, operational_events=self.operational_events,
            **({"ordinary_history": self.ordinary_history} if self.ordinary_history is not None else {}))
        return accepted_assist_ownership(replace(draft, output_style=self.output_style))




class DatedDraftWorkflowMixin(CpWorkflowMixin, CustomWorkflowMixin):
    def dated_roster_summaries(self, *, page=1, week_start=None, mode="weekly", draft_id=None,
                               lookahead=False, published_only=False):
        self._require_policy_actor()
        if type(lookahead) is not bool or type(published_only) is not bool:
            raise WorkflowError("Choose explicit roster summary options.")
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            return self._dated_summaries(session, page=page, week_start=week_start, mode=mode, draft_id=draft_id,
                                         limit=21 if lookahead else 20, published_only=published_only)

    def _dated_summaries(self, session, *, page=1, week_start=None, limit=20, mode="weekly", draft_id=None,
                         published_only=False):
        from nicegui_app.services.dated_draft_types import DatedRosterSummary, summary_page
        offset = summary_page(page, week_start, mode)
        draft, series, current, revision, rebuild = (DatedDraftCurrentRecord, PublicationSeriesRecord,
            PublicationCurrentRecord, PublicationRevisionRecord, PublicationRebuildRecord)
        status = func.json_extract(revision.document, "$.status")
        statement = (select(draft.schedule_id, draft.week_start, draft.version, series.schedule_id,
                            current.version, status, rebuild.first_draft_version)
                     .outerjoin(series, series.source_draft_id == draft.schedule_id)
                     .outerjoin(current, current.schedule_id == series.schedule_id)
                     .outerjoin(revision, and_(revision.schedule_id == current.schedule_id, revision.version == current.version))
                     .outerjoin(rebuild, and_(rebuild.schedule_id == current.schedule_id, rebuild.withdrawn_version == current.version))
                     .where(draft.mode == mode))
        if published_only:
            statement = statement.where(status == "published")
        source = DatedDraftRevisionRecord
        exact_revision = and_(source.schedule_id == draft.schedule_id, source.version == draft.version)
        if mode == "custom":
            statement = statement.join(source, exact_revision)
            statement = statement.add_columns(func.json_extract(source.document, "$.custom.title"))
        if week_start is not None:
            statement = statement.where(draft.week_start == week_start)
        if draft_id is not None:
            statement = statement.where(draft.schedule_id == draft_identity(draft_id))
        from nicegui_app.services.operation_context import head_roster_scope
        scope = head_roster_scope(self)
        if scope is not None:
            year = scope[1](session)['yearStart']
            from nicegui_app.services.study_exception_scope import draft_revision_in_year
            in_year = draft_revision_in_year(year)
            if mode == "custom":
                statement = statement.where(*in_year)
            else:
                statement = statement.where(select(source.schedule_id).where(
                    exact_revision, *in_year).correlate(draft).exists())
        statement = statement.order_by(draft.week_start.desc(), draft.schedule_id).limit(limit).offset(offset)
        return tuple(DatedRosterSummary(*row[:6], rebuilt=row[5] == "withdrawn" and row[6] is not None, mode=mode,
                                       title=row[7] if mode == "custom" else None)
                     for row in session.execute(statement))

    def dashboard_summary(self, week_start):
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            has_people = bool(session.scalar(select(select(PrefectRecord.id).where(PrefectRecord.active.is_(True)).exists())))
            selected = self._dated_summaries(session, week_start=week_start, limit=1)
            latest = self._dated_summaries(session, limit=1)
            return {"hasPrefects": has_people, "selectedWeek": selected[0].dashboard_week() if selected else None,
                    "recentWeeks": [item.dashboard_week() for item in latest]}

    def dated_draft_candidates(self, schedule_id, seat, *, expected_version, changes=None, locks=None):
        return self.dated_draft_candidate_review(schedule_id, seat, expected_version=expected_version,
            changes=changes, locks=locks).eligible

    def dated_draft_candidate_review(self, schedule_id, seat, *, expected_version, changes=None, locks=None, cache=None):
        from nicegui_app.services.dated_candidates import cached_candidate_review
        self._require_policy_actor()
        draft_identity(schedule_id)
        draft_version(expected_version)
        edit_payload({seat: None})
        changes = {} if changes is None else dict(changes)
        edit_payload(changes)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            self._require_editable_publication_draft(session, schedule_id)
            snapshot = self._read_dated_draft(session, schedule_id)
            if snapshot.version != expected_version:
                raise WorkflowConflictError("This draft changed; reload before choosing a person.")
            publications = self._current_publications(session)
            people, leaves, occupied = self._publication_inputs(session, snapshot.draft, publications=publications)
            history_args = ranking_history_arguments(snapshot.draft, publications, session=session, seat=seat,
                exclude=series_for_source(publications, schedule_id))
            stat = self.database_path.stat()
            source = (str(self.database_path.resolve()), stat.st_dev, stat.st_ino, stat.st_ctime_ns)
        return cached_candidate_review(source, snapshot, seat, people, leaves, occupied, changes, locks, cache, **history_args)

    def dated_draft_edit_preview(self, schedule_id, *, expected_version, changes, locks):
        """Check the full proposed edit against the same live inputs as save."""
        self._require_policy_actor()
        self._assert_business_write_admitted("dated_draft_edited")
        draft_identity(schedule_id)
        draft_version(expected_version)
        edit_payload(changes)
        lock_payload(locks)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            self._require_editable_publication_draft(session, schedule_id)
            snapshot = self._read_dated_draft(session, schedule_id)
            if snapshot.version != expected_version:
                raise WorkflowConflictError("The draft changed; review the new version before applying edits.")
            draft = snapshot.draft
            publications = self._current_publications(session)
            people, leaves, occupied = self._publication_inputs(session, draft, publications=publications)
            return edit_draft(draft, changes, people=people, leaves=leaves, occupied=occupied, locks=locks,
                **ordinary_history_arguments(draft, publications, session=session,
                    exclude=series_for_source(publications, schedule_id)))

    def dated_draft_vacancy_shortages(self, schedule_id, *, expected_version, changes, locks):
        from nicegui_app.services.dated_candidates import vacancy_shortages
        self._require_policy_actor()
        draft_identity(schedule_id)
        draft_version(expected_version)
        edit_payload(changes)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            self._require_editable_publication_draft(session, schedule_id)
            snapshot = self._read_dated_draft(session, schedule_id)
            if snapshot.version != expected_version or draft_kind(snapshot.draft) != "weekly":
                raise WorkflowConflictError("Review the current regular draft before checking vacancies.")
            publications = self._current_publications(session)
            people, leaves, occupied = self._publication_inputs(session, snapshot.draft, publications=publications)
            history_args = ordinary_history_arguments(snapshot.draft, publications, session=session,
                exclude=series_for_source(publications, schedule_id))
        return vacancy_shortages(snapshot, people, leaves, occupied, changes, locks, **history_args)

    def dated_repair_preview(self, schedule_id, *, expected_version, changes=None, locks=None, exclusions=(), editable_keys=None):
        from nicegui_app.services.dated_repair import preview_repair
        self._require_policy_actor()
        draft_identity(schedule_id)
        draft_version(expected_version)
        edit_payload(changes or {})
        try:
            with self.maintenance.operation(), self.maintenance.calculation():
                with self._session() as session:
                    self._begin_consistent_read(session)
                    self._require_policy_actor(session=session)
                    self._require_editable_publication_draft(session,schedule_id)
                    snapshot = self._read_dated_draft(session,schedule_id)
                    if snapshot.version != expected_version:
                        raise WorkflowConflictError("The draft changed; reload before comparing proposals.")
                    publications = self._current_publications(session)
                    history = None
                    if isinstance(snapshot.draft,CpDraft):
                        people, leaves, occupied, history = self._cp_inputs(session,snapshot.draft.schedule.dates,
                            snapshot.draft.leaves, year_start=snapshot.draft.policy_ref.year_start, publications=publications)
                    else:
                        people, leaves, occupied = self._publication_inputs(session, snapshot.draft, publications=publications)
                    history_args = ranking_history_arguments(snapshot.draft, publications, session=session,
                        exclude=series_for_source(publications, schedule_id))
                    stamp = self._dated_input_stamp(session)
                preview = preview_repair(snapshot,people=people,leaves=leaves,occupied=occupied,
                    changes=changes,locks=locks,exclusions=exclusions,history=history,editable_keys=editable_keys, **history_args)
                with self._session() as session:
                    self._begin_consistent_read(session)
                    self._require_policy_actor(session=session)
                    if self._dated_input_stamp(session) != stamp:
                        raise WorkflowConflictError("Inputs changed during the search; compare again.")
                return preview
        except CalculationBusyError as error:
            raise WorkflowConflictError(str(error)) from error
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

    def dated_draft_command_result(self, *, command_id: str) -> DatedDraftCommandResult | None:
        self._require_policy_actor()
        command_id = normalize_command_id(command_id)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            command = session.get(OperationCommandRecord, command_id)
            if command is None or command.operation_type not in {
                "dated_draft_created", "dated_draft_edited", "dated_draft_regenerated", "dated_draft_policy_adopted", "dated_draft_rebuilt", "dated_draft_exceptions_revised", "cp_draft_settings_revised", "custom_draft_settings_revised",
            }:
                return None
            if command.status != "committed":
                raise WorkflowError("The dated draft command has no committed result.")
            snapshot = self._read_dated_receipt(session, command_id, self._decode_operation_receipt(command.result_json))
            if self._command_backup_version(session, command_id) == 2:
                return DatedDraftCommandResult(command_id, snapshot, "not_required", True, 2)
            obligation = session.scalar(select(BackupObligationRecord).where(BackupObligationRecord.command_id == command_id))
            if obligation is None or obligation.operation_type != command.operation_type:
                raise WorkflowError("The dated draft receipt is missing its recovery obligation.")
            completed = obligation.status == "completed"
            path = Path(obligation.backup_path) if obligation.backup_path is not None else None
        # Do not pin the live WAL while hashing/verifying recovery evidence.
        verified = completed and path is not None and path.is_file() and self.verify_backup(path).get("valid") is True
        return DatedDraftCommandResult(command_id, snapshot, "verified" if verified else "pending", True)

    def _read_dated_receipt(self, session, command_id, receipt):
        if set(receipt) != {"scheduleId", "version", "documentDigest"}:
            raise WorkflowError("Invalid dated draft command receipt.")
        snapshot = self._read_dated_draft(session, receipt["scheduleId"], receipt["version"])
        record = session.get(DatedDraftRevisionRecord, (snapshot.schedule_id, snapshot.version))
        if (record.command_id != command_id
                or hashlib.sha256(encode_draft(snapshot.draft).encode("utf-8")).hexdigest() != receipt["documentDigest"]):
            raise WorkflowError("Dated draft receipt does not identify its original result.")
        return snapshot

    def dated_draft_snapshot(self, schedule_id: str, *, version: int | None = None) -> DatedDraftSnapshot:
        self._require_policy_actor()
        draft_identity(schedule_id)
        if version is not None:
            draft_version(version)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            return self._read_dated_draft(session, schedule_id, version)

    def _read_dated_draft(self, session, identity, version=None):
        draft_identity(identity)
        if version is None:
            current = session.get(DatedDraftCurrentRecord, identity)
            if current is None:
                raise WorkflowError("Dated draft was not found.")
            version = current.version
        draft_version(version)
        record = session.get(DatedDraftRevisionRecord, (identity, version))
        if record is None:
            raise WorkflowError("The immutable dated draft revision was not found.")
        draft = decode_draft(record.document)
        reference = (draft.policy_ref if draft_kind(draft) != "weekly" else
                     PolicySettings(TransactionPolicyRepository(session, self)).revision(record.year_start, record.policy_revision))
        if (reference != draft.policy_ref or draft.schedule.dates[0] != record.week_start
                or draft_kind(draft) != record.mode or draft.policy_ref.year_start != record.year_start
                or draft.policy_ref.revision != record.policy_revision
                or record.weekly_policy_revision != (record.policy_revision if draft_kind(draft) == "weekly" else None)
                or encode_draft(draft) != record.document):
            raise WorkflowError("The saved draft does not match its policy reference.")
        references = {(item.year_start, item.revision): item for _, item in getattr(draft, 'effective_policies', ())}
        references.pop((reference.year_start, reference.revision), None)
        if references:
            settings = PolicySettings(TransactionPolicyRepository(session, self))
            if any(settings.revision(year, version) != expected for (year, version), expected in references.items()):
                raise WorkflowError("A frozen duty-date policy differs from its stored revision.")
        return DatedDraftSnapshot(identity, version, draft)

    def _dated_directory_inputs(self, session, monday):
        from nicegui_app.services.effective_availability import project_people
        dates = tuple(monday + timedelta(days=day) for day in range(5))
        people = project_people(session, sorted(self._active_prefects(session, dates=dates), key=lambda person: person.id), dates)
        ids = {person.id for person in people}
        leaves = tuple(sorted((identity, monday + timedelta(days=int(day)))
                              for identity, days in self._declared_leave_days_for_week(session, monday).items()
                              for day in days if identity in ids))
        return people, leaves

    def _capture_dated_calculation(self, session, identity, expected, reference, monday, *, exceptions, assist_mode, history_multiplier, rebuild=None, fixed_cells=(), assist_choices=(), generation_seed=None, output_style="sing_yin_regular_weekly_v1", effective_policies=(), publications=None, operational_events=()):
        publications = self._current_publications(session) if publications is None else publications
        people, leaves, occupied = self._publication_inputs(session, monday, publications=publications)
        previous = {}
        draft, series, current, revision, rebuilt = (DatedDraftCurrentRecord, PublicationSeriesRecord,
            PublicationCurrentRecord, PublicationRevisionRecord, PublicationRebuildRecord)
        status = func.json_extract(revision.document, "$.status")
        prior = session.execute(
            select(draft.schedule_id, series.schedule_id.label("publication_id"))
            .outerjoin(series, series.source_draft_id == draft.schedule_id)
            .outerjoin(current, current.schedule_id == series.schedule_id)
            .outerjoin(revision, and_(revision.schedule_id == current.schedule_id, revision.version == current.version))
            .outerjoin(rebuilt, and_(rebuilt.schedule_id == current.schedule_id, rebuilt.withdrawn_version == current.version))
            .where(draft.week_start < monday, draft.mode == "weekly",
                   or_(status.is_(None), status != "withdrawn", rebuilt.first_draft_version.is_not(None)))
            .order_by(draft.week_start.desc()).limit(1)
        ).first()
        if prior is not None:
            from roster_policy.configurable import BusinessId
            by_id = {value.identity.value: value for value in publications}
            publication = by_id[prior.publication_id] if prior.publication_id else None
            # A published correction supersedes its immutable source draft.
            # A withdrawn series participates again only after explicit rebuild.
            plan = (publication.plan if publication is not None and publication.status == "published"
                    else self._read_dated_draft(session, prior.schedule_id).draft)
            previous = {SchoolDay(cell.key.duty_date.weekday()): cell.prefect_id
                        for cell in plan.cells
                        if cell.key.business is BusinessId.ASSIST_IN_CHARGE and cell.state == "assigned"}
        friday_reference = dict(effective_policies)[monday + timedelta(days=4)] if effective_policies else reference
        rotation = friday_reference.policy.supervisor_rotation
        history = supervisor_history(rotation, fairness_occupancy(publications, session=session),
            monday + timedelta(days=4)) if rotation is not None else ()
        return DatedCalculation(identity, expected, reference, monday, people, leaves, occupied,
            tuple(sorted(previous.items())), exceptions, assist_mode, history_multiplier, rebuild=rebuild, fixed_cells=fixed_cells,
            assist_choices=assist_choices, generation_seed=generation_seed, output_style=output_style, supervisor_history=history,
            effective_policies=effective_policies, operational_events=operational_events,
            **ordinary_history_arguments(reference, publications, effective_policies=effective_policies, session=session,
                exclude=series_for_source(publications, identity)))

    def _dated_input_stamp(self, session):
        """Version-only reads; no history replay or ranking in the write transaction.

        Person counters retain explicit manual fairness adjustments.
        Availability is edited with person versions.
        Restore cannot run while the enclosing operation lease is held.
        """
        from nicegui_app.persistence.models import AvailabilityChangeRecord, TeamMembershipRecord, PersonSourceMappingRecord, CollaborationPolicyCurrentRecord
        from nicegui_app.persistence.coordination_models import CoordinationSourceRecord
        from nicegui_app.persistence.policy_calendar_models import PolicyCalendarRecord
        from nicegui_app.persistence.models import (AvailabilityCollectionCurrentRecord,
            AvailabilityResponseCurrentRecord, AvailabilityApplicationRecord)
        from nicegui_app.services.effective_availability import SCHEDULING_CHANGE
        statements = (
            select(OperationCommandRecord.command_id).where(
                OperationCommandRecord.operation_type.in_(("head_nonservice_corrected", SCHEDULING_CHANGE)),
                OperationCommandRecord.status == "committed").order_by(OperationCommandRecord.command_id),
            select(PolicyCalendarRecord.year_start, func.max(PolicyCalendarRecord.revision))
                .group_by(PolicyCalendarRecord.year_start).order_by(PolicyCalendarRecord.year_start),
            select(AvailabilityCollectionCurrentRecord.collection_id, AvailabilityCollectionCurrentRecord.current_version,
                AvailabilityCollectionCurrentRecord.team_id, AvailabilityCollectionCurrentRecord.year_start)
                .order_by(AvailabilityCollectionCurrentRecord.collection_id),
            select(AvailabilityResponseCurrentRecord.collection_id, AvailabilityResponseCurrentRecord.person_id,
                AvailabilityResponseCurrentRecord.revision).order_by(
                    AvailabilityResponseCurrentRecord.collection_id, AvailabilityResponseCurrentRecord.person_id),
            select(AvailabilityApplicationRecord.command_id, AvailabilityApplicationRecord.status,
                AvailabilityApplicationRecord.resolution_of).order_by(AvailabilityApplicationRecord.command_id),
            select(CoordinationSourceRecord.namespace, CoordinationSourceRecord.revision).order_by(CoordinationSourceRecord.namespace),
            select(PersonSourceMappingRecord.namespace, PersonSourceMappingRecord.source_key, PersonSourceMappingRecord.person_id,
                PersonSourceMappingRecord.version).order_by(PersonSourceMappingRecord.namespace, PersonSourceMappingRecord.source_key),
            select(CollaborationPolicyCurrentRecord.revision),
            select(func.max(AvailabilityChangeRecord.sequence)),
            select(TeamMembershipRecord.membership_id, TeamMembershipRecord.membership_version,
                   TeamMembershipRecord.active, TeamMembershipRecord.starts_on, TeamMembershipRecord.ends_before)
                .order_by(TeamMembershipRecord.membership_id),
            select(PrefectRecord.id, PrefectRecord.version, PrefectRecord.active,
                   PrefectRecord.history_weight, PrefectRecord.history_duties).order_by(PrefectRecord.id),
            select(SchoolYearPolicyCurrentRecord.year_start, SchoolYearPolicyCurrentRecord.revision)
                .order_by(SchoolYearPolicyCurrentRecord.year_start),
            select(LeaveDeclarationRecord.id, LeaveDeclarationRecord.version, LeaveDeclarationRecord.active)
                .order_by(LeaveDeclarationRecord.id),
            select(PublicationCurrentRecord.schedule_id, PublicationCurrentRecord.version)
                .order_by(PublicationCurrentRecord.schedule_id),
            select(DatedDraftCurrentRecord.schedule_id, DatedDraftCurrentRecord.version)
                .order_by(DatedDraftCurrentRecord.schedule_id),
        )
        return tuple(tuple(tuple(row) for row in session.execute(statement)) for statement in statements)

    def create_dated_weekly_draft(
        self, year_start: int, policy_revision: int, week_start: date, *, command_id: str,
        exceptions: ScheduleExceptions = ScheduleExceptions(),
        assist_mode: AssistAssignmentMode = AssistAssignmentMode.LEGACY_FIXED_WEEKDAY,
        history_multiplier: float = 1.0, assist_choices=(), calendar_revisions=(),
    ) -> DatedDraftCommandResult:
        self._require_policy_actor()
        if type(week_start) is not date or week_start.weekday() != 0:
            raise WorkflowError("An ordinary draft requires an actual Monday.")
        if not isinstance(assist_mode, AssistAssignmentMode):
            raise WorkflowError("Select a supported Assist mode.")
        assist_choices, seed = selection_intent(assist_choices, command_id)
        payload = {"year": year_start, "policyRevision": policy_revision, "monday": week_start.isoformat(),
                   "exceptions": exception_payload(exceptions), "assistMode": assist_mode.value, "multiplier": history_multiplier}
        if assist_choices:
            payload.update(selection_payload(assist_choices, seed))
        payload.update(calendar_review_payload(calendar_revisions))

        def create(session):
            reference = PolicySettings(TransactionPolicyRepository(session, self)).current(year_start)
            if type(policy_revision) is not int or reference.revision != policy_revision:
                raise PolicyVersionConflict("Review the current school-year policy before generating.")
            if session.scalar(select(DatedDraftCurrentRecord).where(DatedDraftCurrentRecord.week_start == week_start, DatedDraftCurrentRecord.mode == "weekly")) is not None:
                raise WorkflowConflictError("This week already has a dated draft; reopen it.")
            from roster_core.dated_draft import _compiled_policy_schedule
            reference, effective, events = self._calendar_week(session, reference, week_start, calendar_revisions)
            validate_selection_update(assist_choices, _compiled_policy_schedule(reference, week_start, exceptions, None, effective, events))
            identity = "DRAFT-" + hashlib.sha256(normalize_command_id(command_id).encode("utf-8")).hexdigest()[:32]
            return self._capture_dated_calculation(session, identity, 0, reference, week_start,
                exceptions=exceptions, assist_mode=assist_mode, history_multiplier=history_multiplier,
                assist_choices=assist_choices, generation_seed=seed, effective_policies=effective, operational_events=events)

        return self._run_dated_command("dated_draft_created", command_id, payload, create, expected_version=0)

    def regenerate_dated_draft(self, schedule_id: str, *, expected_version: int, command_id: str, assist_choices=None) -> DatedDraftCommandResult:
        return self._change_dated_draft(schedule_id, expected_version, command_id, "dated_draft_regenerated", assist_choices=assist_choices)

    def adopt_dated_draft_policy(self, schedule_id: str, policy_revision: int, *, expected_version: int, command_id: str, calendar_revisions=()) -> DatedDraftCommandResult:
        draft_version(policy_revision)
        return self._change_dated_draft(schedule_id, expected_version, command_id, "dated_draft_policy_adopted", policy_revision=policy_revision, calendar_revisions=calendar_revisions)

    def edit_dated_draft(self, schedule_id: str, changes: dict[SeatKey, str | None], *, expected_version: int, command_id: str, locks=None, exceptions=None) -> DatedDraftCommandResult:
        outcome = _DatedCommandOutcome()
        try:
            edit_payload(changes)
            if exceptions is not None:
                exception_payload(exceptions)
            return self._change_dated_draft(schedule_id, expected_version, command_id, "dated_draft_edited", changes=changes, locks=locks, exceptions=exceptions, _outcome=outcome)
        except Exception as error:
            error._command_outcome = outcome
            raise

    def revise_dated_exceptions(self, schedule_id, exceptions, *, expected_version, command_id):
        exception_payload(exceptions)
        return self._change_dated_draft(schedule_id, expected_version, command_id,
            "dated_draft_exceptions_revised", exceptions=exceptions)

    def _change_dated_draft(self, identity, expected, command_id, operation, *, policy_revision=None, changes=None, exceptions=None, locks=None, assist_choices=None, calendar_revisions=(), _outcome=None):
        self._require_policy_actor()
        draft_identity(identity)
        draft_version(expected)
        changes = dict(changes) if changes is not None else None
        payload = {"scheduleId": identity, "expectedVersion": expected, "policyRevision": policy_revision,
                   "changes": edit_payload(changes) if changes is not None else None}
        payload.update(calendar_review_payload(calendar_revisions))
        if exceptions is not None:
            payload["exceptions"] = exception_payload(exceptions)
        if locks is not None:
            payload["locks"] = lock_payload(locks)

        if assist_choices is not None:
            selected_choices, selected_seed = selection_intent(assist_choices, command_id)
            payload.update(selection_payload(selected_choices, selected_seed))

        def change(session):
            self._require_editable_publication_draft(session, identity)
            current = self._read_dated_draft(session, identity)
            if current.version != expected:
                raise WorkflowConflictError("The dated draft changed; reload before editing.")
            old = current.draft
            reference = old.policy_ref
            effective = getattr(old, 'effective_policies', ())
            events = getattr(old, 'operational_events', ())
            choice_args = dict(assist_choices=old.assist_choices, generation_seed=old.generation_seed) if isinstance(old, WeeklyDraft) else {}
            if assist_choices is not None:
                if not isinstance(old, WeeklyDraft):
                    raise WorkflowError("Daily Assist selection applies only to the ordinary rule profile.")
                validate_selection_update(selected_choices, old.schedule, old.assist_choices)
                choice_args = dict(assist_choices=selected_choices, generation_seed=selected_seed)
            if old.custom is not None:
                if policy_revision is not None:
                    raise WorkflowError("Review the custom document settings instead of adopting a global policy.")
                if changes is None and exceptions is None:
                    return prepare_custom(self, session, identity, expected, reference, old.custom, old.custom.unavailability,
                        old.exceptions, getattr(old, "assist_mode", AssistAssignmentMode.LEGACY_FIXED_WEEKDAY),
                        getattr(old, "history_multiplier", 1.0), old=old, **choice_args)
            if isinstance(old, CpDraft):
                if policy_revision is not None:
                    raise WorkflowError("CP activity settings require an explicit CP revision, not ordinary policy adoption.")
                return self._capture_cp(session, identity, expected, old, edit=changes, exceptions=exceptions, locks=locks)
            if policy_revision is not None:
                reference = PolicySettings(TransactionPolicyRepository(session, self)).current(reference.year_start)
                if reference.revision != policy_revision:
                    raise PolicyVersionConflict("Review the current policy before explicit adoption.")
                reference, effective, events = self._calendar_week(session, reference, old.schedule.dates[0], calendar_revisions)
            if changes is not None or exceptions is not None:
                publications = self._current_publications(session)
                people, leaves, occupied = self._publication_inputs(session, old, publications=publications)
                # Verify the proposed complete result against live eligibility;
                # the previous immutable revision retains its original inputs.
                return DatedCalculation(identity, expected, reference, old.schedule.dates[0], people,
                    leaves, occupied, old.previous_assist, old.exceptions, old.assist_mode, old.history_multiplier,
                    original=old, changes=tuple((changes or {}).items()), revised_exceptions=exceptions, locks=locks,
                    **ordinary_history_arguments(old, publications, session=session,
                        exclude=series_for_source(publications, identity)))
            else:
                return self._capture_dated_calculation(session, identity, expected, reference, old.schedule.dates[0],
                    exceptions=old.exceptions, assist_mode=old.assist_mode, history_multiplier=old.history_multiplier, fixed_cells=locked_cells(old), output_style=old.output_style,
                    effective_policies=effective, operational_events=events, **choice_args)

        return self._run_dated_command(operation, command_id, payload, change, expected_version=expected, **({"_outcome": _outcome} if _outcome is not None else {}))

    def _store_dated_draft(self, session, identity, expected, draft):
        version = draft_version(expected + 1)
        document = encode_draft(draft)
        session.add(DatedDraftRevisionRecord(schedule_id=identity, version=version,
                                            year_start=draft.policy_ref.year_start, policy_revision=draft.policy_ref.revision,
                                            mode=draft_kind(draft),
                                            weekly_policy_revision=draft.policy_ref.revision if draft_kind(draft) == "weekly" else None,
                                            week_start=draft.schedule.dates[0], document=document,
                                            command_id=current_operation_actor().command_id))
        session.flush()
        current = session.get(DatedDraftCurrentRecord, identity)
        if current is None:
            if expected != 0:
                raise WorkflowConflictError("Dated draft current pointer is missing.")
            session.add(DatedDraftCurrentRecord(schedule_id=identity, version=version, week_start=draft.schedule.dates[0], mode=draft_kind(draft)))
        else:
            if current.version != expected:
                raise WorkflowConflictError("The dated draft changed in another operation.")
            if current.mode != draft_kind(draft):
                raise WorkflowError("A draft cannot silently change its document kind.")
            current.version = version
            current.week_start = draft.schedule.dates[0]
        session.flush()
        from nicegui_app.persistence.member_exchanges import mark_recheck_drafts
        if expected:
            mark_recheck_drafts(session, {identity})
        return DatedDraftSnapshot(identity, version, draft)

    def _run_dated_command(self, operation, command_id, payload, action, *, expected_version, _outcome=None):
        from nicegui_app.services.operation_context import head_roster_scope
        scope = head_roster_scope(self)
        if scope is not None:
            _outcome = scope[2]
        command_id = normalize_command_id(command_id)
        self._require_policy_actor(command_id)
        expected_id = payload.get("scheduleId", "DRAFT-" + hashlib.sha256(command_id.encode("utf-8")).hexdigest()[:32])
        rolled_back_error = None
        try:
            with self.maintenance.operation(), ExitStack() as stack:
                prepared = None
                with self._session() as session:
                    read_existing = None
                    if _outcome is not None:
                        _outcome.evidence = "unknown"
                    try:
                        self._begin_consistent_read(session)
                        self._require_policy_actor(command_id, session=session)
                        read_existing = session.get(OperationCommandRecord, command_id) is not None
                        if read_existing:
                            # Validate retry intent before spending CPU; no new command
                            # is claimed in this read-only phase.
                            self._claim_operation_command(session, operation_type=operation, command_id=command_id, payload=payload)
                        else:
                            self._assert_business_write_admitted(operation)
                            if operation not in {"dated_draft_edited", "dated_draft_exceptions_revised"}:
                                stack.enter_context(self.maintenance.calculation())
                            prepared = action(session)
                            stamp = self._dated_input_stamp(session)
                    except Exception as error:
                        if _outcome is None or read_existing is not False:
                            raise
                        session.rollback()
                        rolled_back_error = error
                        raise
                if prepared is not None and _outcome is not None:
                    _outcome.evidence = "not_started"
                if prepared is not None:
                    draft, ownership = prepared.calculate()
                # No business connection/transaction survives into calculation.
                # Unrelated writes may have committed: validate versions again.
                with self.maintenance.serialized_operation():
                    with self._session() as session:
                        replayed = commit_started = False
                        if _outcome is not None:
                            _outcome.evidence = "unknown"
                        try:
                            self._begin_serialized_write(session)
                            self._require_policy_actor(command_id, session=session)
                            replayed = session.get(OperationCommandRecord, command_id) is not None
                            if not replayed:
                                self._assert_business_write_admitted(operation)
                            command, receipt = self._claim_operation_command(session, operation_type=operation, command_id=command_id, payload=payload)
                            if receipt is None:
                                if prepared is None or self._dated_input_stamp(session) != stamp:
                                    raise WorkflowConflictError("Roster inputs changed during calculation. Reload and review before generating again.")
                                for identity, weekday in ownership.items():
                                    from nicegui_app.persistence.models import DatedPersonRecord
                                    from nicegui_app.services.directory_identity import update_record
                                    person = session.scalar(select(DatedPersonRecord).where(DatedPersonRecord.id == identity,
                                        DatedPersonRecord.team_id == "study_prefects", DatedPersonRecord.year_start == draft.policy_ref.year_start))
                                    update_record(session, person, expected_version=person.version,
                                        values={"fixed_general_duty": weekday, "updated_at": self._now()})
                                snapshot = self._store_dated_draft(session, prepared.identity, prepared.expected_version, draft)
                                if prepared.rebuild is not None:
                                    identity, withdrawn_version = prepared.rebuild
                                    session.add(PublicationRebuildRecord(schedule_id=identity, withdrawn_version=withdrawn_version,
                                        draft_id=snapshot.schedule_id, first_draft_version=snapshot.version, command_id=command_id))
                                    session.flush()
                                receipt = {"scheduleId": snapshot.schedule_id, "version": snapshot.version,
                                           "documentDigest": hashlib.sha256(encode_draft(snapshot.draft).encode("utf-8")).hexdigest()}
                                self._audit(session, operation, None, {"version": snapshot.version, "cellCount": len(snapshot.draft.cells)})
                                self._commit_operation_command(session, record=command, result=receipt, roster_week_id=None)
                            else:
                                snapshot = self._read_dated_receipt(session, command_id, receipt)
                            if snapshot.version != expected_version + 1 or snapshot.schedule_id != expected_id:
                                raise WorkflowError("Dated draft receipt does not identify its original result.")
                            backup_version = command.backup_policy_version
                            initial_backup = "not_required" if backup_version == 2 else "pending"
                            if replayed and _outcome is not None:
                                _outcome.record(receipt, command_id, snapshot, replayed=True, backup_status=initial_backup, backup_policy_version=backup_version)
                            commit_started = True
                            session.commit()
                            if _outcome is not None:
                                _outcome.record(receipt, command_id, snapshot, replayed=replayed, backup_status=initial_backup, backup_policy_version=backup_version)
                        except Exception as error:
                            if _outcome is None or replayed or commit_started:
                                raise
                            session.rollback()
                            # Attest only after all owned context exits succeed.
                            rolled_back_error = error
                    if rolled_back_error is None:
                        try:
                            disposition = self._settle_command_backup(command_id)
                            backup_status = disposition.status
                        except Exception as error:
                            if backup_version != 1:
                                raise
                            _LOGGER.warning("Dated draft committed; backup pending (%s)", type(error).__name__)
                            backup_status = "pending"
                        result = DatedDraftCommandResult(command_id, snapshot, backup_status, replayed, 2 if backup_version == 2 else None)
                        if _outcome is not None:
                            _outcome.record(receipt, command_id, snapshot, replayed=replayed, backup_status=backup_status, backup_policy_version=backup_version)
            if rolled_back_error is not None:
                _outcome.evidence = "not_committed"
                raise rolled_back_error
            return result
        except CalculationBusyError as error:
            if _outcome is not None and error is rolled_back_error:
                _outcome.evidence = "not_committed"
            raise WorkflowConflictError(str(error)) from error
        except MaintenanceModeError as error:
            if _outcome is not None and error is rolled_back_error:
                _outcome.evidence = "not_committed"
            raise WorkflowMaintenanceError(str(error)) from error
        except Exception as error:
            if _outcome is not None and error is rolled_back_error:
                _outcome.evidence = "not_committed"
            raise
