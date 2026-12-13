"""Stable facade for transactional roster use cases."""

from __future__ import annotations

from collections import OrderedDict
from threading import Lock

from nicegui_app.services.policy_workflow import PolicyWorkflowMixin
from nicegui_app.services.dated_draft_workflow import DatedDraftWorkflowMixin
from nicegui_app.services.export_profiles import ExportProfileWorkflowMixin
from nicegui_app.services.policy_calendars import PolicyCalendarWorkflowMixin
from nicegui_app.services.publication_workflow import PublicationWorkflowMixin
from nicegui_app.services.period_report import ReportingWorkflowMixin
from nicegui_app.services.workflow_dependencies import (
    DEFAULT_BACKUP_DIR,
    DEFAULT_DATABASE_PATH,
    MaintenanceModeError,
    MaintenanceStatus,
    Path,
    PrefectRecord,
    Session,
    create_session_factory,
    func,
    maintenance_coordinator,
    select,
    sessionmaker,
)
from nicegui_app.services.workflow_parts import (
    ExternalShareOutboxMixin,
    PeopleWorkflowMixin,
    PersistenceWorkflowMixin,
    RecoveryWorkflowMixin,
)
from nicegui_app.services.workflow_types import (
    BackupResult,
    CommittedWriteBackupError,
    FLEXIBLE_WEEKLY,
    LEGACY_FIXED_WEEKDAY,
    PREFECT_PATCH_FIELDS,
    PrefectInput,
    PrefectPatch,
    WorkflowConflictError,
    WorkflowError,
    WorkflowMaintenanceError,
)


__all__ = [
    "BackupResult",
    "CommittedWriteBackupError",
    "FLEXIBLE_WEEKLY",
    "LEGACY_FIXED_WEEKDAY",
    "PREFECT_PATCH_FIELDS",
    "PrefectInput",
    "PrefectPatch",
    "RosterWorkflow",
    "WorkflowConflictError",
    "WorkflowError",
    "WorkflowMaintenanceError",
]


class RosterWorkflow(
    ReportingWorkflowMixin,
    PublicationWorkflowMixin,
    DatedDraftWorkflowMixin,
    PolicyWorkflowMixin,
    ExportProfileWorkflowMixin,
    PolicyCalendarWorkflowMixin,
    ExternalShareOutboxMixin,
    PeopleWorkflowMixin,
    RecoveryWorkflowMixin,
    PersistenceWorkflowMixin,
):
    def __init__(
        self,
        *,
        database_path: Path = DEFAULT_DATABASE_PATH,
        backup_dir: Path = DEFAULT_BACKUP_DIR,
        seed_path: Path | None = None,
        notification_smtp_policy: str | None = None,
        data_lifecycle_scope=None,
    ) -> None:
        self.database_path = database_path
        self.backup_dir = backup_dir
        self.seed_path = seed_path
        if notification_smtp_policy not in (None, "identity-notice-v1", "local-synthetic-smtp-v1"):
            raise ValueError("Choose an explicit versioned SMTP projection policy.")
        # Prospective projection only. This setting supplies no provider auth,
        # endpoint authority or permission to send. Default remains synthetic.
        self.notification_smtp_policy = notification_smtp_policy
        # A separate, explicit Head action. Never dispatch the historical outbox.
        self.roster_mail = None
        # Trusted host configuration, never an inventory-complete checkbox or
        # web-selected filesystem root. Missing scope makes disposal HOLD.
        self.data_lifecycle_scope = data_lifecycle_scope
        self.sessions: sessionmaker[Session] | None = None
        self.maintenance = maintenance_coordinator(database_path)
        self.backup_repair_error: str | None = None
        self.diagnostic_only = False
        # Display hints only. Restore/admission always verify actual snapshot bytes.
        self._backup_display_evidence = OrderedDict()
        self._backup_display_generation = 0
        self._backup_display_lock = Lock()
        self._backup_scan_lock = Lock()

    def maintenance_status(self) -> MaintenanceStatus:
        return self.maintenance.status()

    def _assert_business_write_admitted(
        self,
        operation_name: str,
        arguments: tuple[object, ...] = (),
        keyword_arguments: dict[str, object] | None = None,
    ) -> None:
        """Fail closed before starting a new business mutation.

        A verified recovery snapshot is the admission boundary for every new
        business write, not merely methods which happen to use the workflow
        decorator. Recovery reconciliation and security cleanup use explicit
        paths and intentionally do not call this guard.
        """

        if self.sessions is None or self.maintenance.status().recovery_required:
            raise WorkflowMaintenanceError(
                "The system is in recovery maintenance mode and cannot accept writes."
            )
        with self._session() as session:
            from nicegui_app.persistence.backup_policy import backup_policy_is_valid
            if not backup_policy_is_valid(session.connection().connection.driver_connection):
                raise WorkflowMaintenanceError("Command backup policy evidence is inconsistent; recovery review is required.")
        if self.pending_backup_obligation_count() == 0:
            return
        raise WorkflowMaintenanceError(
            "A committed operation still needs a verified recovery snapshot. "
            "The system is read-only until recovery repair succeeds."
        )


    def bootstrap(self) -> None:
        # Any pre-existing maintenance marker freezes the database exactly as
        # it is.  A still-live peer may be changing or replacing the database,
        # while a stale marker requires recovery review; neither state permits
        # Alembic or SQLite journal mutations during this process's startup.
        if self.maintenance.status().active:
            self.sessions = None
            self.diagnostic_only = True
            self.backup_repair_error = None
            return
        try:
            # The lease closes the race between the status sample above and
            # migration startup.  A peer which wins maintenance admission is
            # observed here; a bootstrap which wins first remains visible to
            # that peer until migration, seeding, and recovery repair finish.
            with self.maintenance.operation():
                self.sessions = create_session_factory(self.database_path)
                self.diagnostic_only = False
                with self._session() as session:
                    if self.seed_path is not None and session.scalar(select(func.count()).select_from(PrefectRecord)) == 0:
                        self._seed_prefects(session)
                        self._audit(session, "prefects_seeded", None, {"source": str(self.seed_path)})
                        session.commit()
                try:
                    self.repair_pending_backup_obligations()
                    self.backup_repair_error = None
                except Exception as error:  # keep read-only diagnostics available
                    self.backup_repair_error = type(error).__name__
                # Serialized startup reconciliation never resends a previous
                # SMTP claim, even if its lease has not yet expired.
                from nicegui_app.services.notification_delivery_recovery import reconcile_smtp_startup
                reconcile_smtp_startup(self)
        except MaintenanceModeError:
            self.sessions = None
            self.diagnostic_only = True
            self.backup_repair_error = None
