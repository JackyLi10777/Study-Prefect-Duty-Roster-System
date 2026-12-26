"""Focused RosterWorkflow behavior extracted without changing its public API."""

from __future__ import annotations

from roster_core.command_identity import CommandIdentityError, normalize_command_id, operation_fingerprint

from nicegui_app.services.workflow_dependencies import (
    AuditEventRecord,
    BackupObligationRecord,
    FairnessDiscrepancy,
    FairnessLedgerRecord,
    FairnessReconciliationReport,
    Iterable,
    LeaveDeclarationRecord,
    MaintenanceModeError,
    OperationCommandRecord,
    Path,
    Prefect,
    PrefectAvailabilityRecord,
    PrefectInput,
    PrefectRecord,
    PrefectRole,
    ROLE_CODES,
    SchoolDay,
    Session,
    WorkflowConflictError,
    WorkflowError,
    WorkflowMaintenanceError,
    contextmanager,
    current_operation_actor,
    date,
    datetime,
    defaultdict,
    delete,
    func,
    is_chinese_display_name,
    json,
    parse_prefect_role,
    select,
    timezone,
    uuid4,
)


class PersistenceWorkflowMixin:
    @staticmethod
    def _new_command_backup_policy_version():
        """Fixed application policy; synthetic legacy fixtures may patch this seam."""
        return 2

    def _command_backup_version(self, session, command_id):
        from roster_core.command_backup_policy import policy_version
        command = session.get(OperationCommandRecord, command_id)
        if command is None:
            raise WorkflowError("The command backup policy was not found.")
        try:
            version = policy_version(command.backup_policy_version)
        except ValueError as error:
            raise WorkflowError(str(error)) from error
        if command.status not in ("pending", "committed"):
            raise WorkflowError("The command state is invalid.")
        obligation = session.scalar(select(BackupObligationRecord).where(BackupObligationRecord.command_id == command_id))
        if command.status == "committed" and ((version == 1 and (obligation is None or obligation.operation_type != command.operation_type))
                or (version == 2 and obligation is not None)):
            raise WorkflowError("The recorded command backup policy and obligation do not reconcile.")
        return version

    def _command_backup_fields(self, command_id, status="pending"):
        from roster_core.command_backup_policy import receipt_fields
        with self._session() as session:
            version = self._command_backup_version(session, command_id)
        return receipt_fields(version, "not_required" if version == 2 else status)

    def _settle_command_backup(self, command_id):
        from roster_core.command_backup_policy import BackupDisposition
        with self._session() as session:
            if session.get(OperationCommandRecord, command_id) is None or session.get(OperationCommandRecord, command_id).status != "committed":
                raise WorkflowError("Cannot settle a command before authoritative commit.")
            version = self._command_backup_version(session, command_id)
        if version == 2:
            return BackupDisposition(2, "not_required")
        return BackupDisposition(1, "verified", self._fulfill_backup_obligation(command_id))

    def _read_command_backup(self, command_id):
        from roster_core.command_backup_policy import BackupDisposition
        with self._session() as session:
            if session.get(OperationCommandRecord, command_id) is None or session.get(OperationCommandRecord, command_id).status != "committed":
                raise WorkflowError("Cannot report a command before authoritative commit.")
            version = self._command_backup_version(session, command_id)
            if version == 2:
                return BackupDisposition(2, "not_required")
            row = session.scalar(select(BackupObligationRecord).where(BackupObligationRecord.command_id == command_id))
            path = Path(row.backup_path) if row.status == "completed" and row.backup_path else None
        if path and path.is_file() and self.verify_backup(path).get("valid") is True:
            return BackupDisposition(1, "verified", path)
        return BackupDisposition(1, "pending")

    def _settle_child_backups(self, disposition, command_ids):
        with self._session() as session:
            versions = {self._command_backup_version(session, command) for command in command_ids}
        if not versions:
            return
        if versions != {disposition.version}:
            raise WorkflowError("Parent and child command backup policies differ.")
        if disposition.version == 1:
            if disposition.path is None:
                raise WorkflowError("Legacy children require an actual verified snapshot.")
            self._complete_backup_obligations_with_snapshot(disposition.path, command_ids=tuple(command_ids))

    def _seed_prefects(self, session: Session) -> None:
        from nicegui_app.services.directory_identity import school_year_fields
        raw_data = json.loads(self.seed_path.read_text(encoding="utf-8"))
        now = self._now()
        for raw in raw_data["prefects"]:
            role = parse_prefect_role(raw.get("roleCode", raw.get("role")))
            history_weight = float(raw.get("historyWeight", 0))
            history_duties = int(raw.get("historyDuties", 0))
            record = PrefectRecord(
                **school_year_fields(now.date()),
                id=raw["id"],
                name_zh=raw["name"],
                form=raw["form"],
                class_name=raw["class"],
                role_code=role.value,
                history_weight=history_weight,
                history_duties=history_duties,
                history_weight_anchor=history_weight,
                history_duties_anchor=history_duties,
                needs_mentoring=bool(raw.get("needsMentoring", False)),
                fixed_general_duty=raw.get("fixedGeneralDuty", "NONE"),
                remarks=raw.get("remarks", ""),
                active=True,
                created_at=now,
                updated_at=now,
            )
            session.add(record)
            session.flush()
            for day in raw.get("availableDays", []):
                session.add(PrefectAvailabilityRecord(prefect_id=record.id, membership_id=record.membership_id, day=day))

    def _new_prefect_record(self, session: Session, prefect_input: PrefectInput) -> PrefectRecord:
        from nicegui_app.services.directory_identity import school_year_fields
        from nicegui_app.services.member_authorization import member_business_time
        clock = member_business_time(session)
        now = clock.utc_now
        return PrefectRecord(
            **school_year_fields(clock.membership_date, prefect_input.year_start),
            id=f"prefect-{uuid4().hex[:12]}",
            name_zh=prefect_input.name_zh.strip(),
            name_en=prefect_input.name_en.strip() if prefect_input.name_en else None,
            form=prefect_input.form,
            class_name=prefect_input.class_name.strip(),
            role_code=prefect_input.role_code,
            history_weight=prefect_input.history_weight,
            history_duties=prefect_input.history_duties,
            history_weight_anchor=prefect_input.history_weight,
            history_duties_anchor=prefect_input.history_duties,
            needs_mentoring=prefect_input.needs_mentoring,
            fixed_general_duty=prefect_input.fixed_general_duty,
            remarks=prefect_input.remarks.strip(),
            version=1,
            active=True,
            created_at=now,
            updated_at=now,
        )

    def _replace_availability(self, session: Session, prefect_id: str, available_days: Iterable[str], *, reduction_id: str | None = None, touched_days=(), command_id=None, membership_id=None) -> None:
        from nicegui_app.services.member_directory_guard import require_reviewed_reduction
        available_days = tuple(available_days)
        membership_id = membership_id or session.get(PrefectRecord, prefect_id).membership_id
        from nicegui_app.services.questionnaire_availability import reject_recurring_write
        reject_recurring_write(session, membership_id, None if touched_days else available_days)
        changed = require_reviewed_reduction(session, prefect_id, available_days, reduction_id=reduction_id, membership_id=membership_id)
        from nicegui_app.services.effective_availability import record_baseline
        record_baseline(session, prefect_id, available_days, now=self._now(), request_id=reduction_id,
                        touched_days=touched_days, command_id=command_id, membership_id=membership_id)
        if changed:
            from nicegui_app.persistence.member_exchanges import mark_recheck_people
            mark_recheck_people(session, (prefect_id,))
        session.execute(delete(PrefectAvailabilityRecord).where(PrefectAvailabilityRecord.membership_id == membership_id))
        session.flush()
        for day in available_days:
            session.add(PrefectAvailabilityRecord(prefect_id=prefect_id, membership_id=membership_id, day=day))
        session.flush()

    @staticmethod
    def _begin_serialized_write(session: Session) -> None:
        """Reserve SQLite's writer slot before reading compare-and-set state."""
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")

    @staticmethod
    def _begin_consistent_read(session: Session) -> None:
        """Pin one SQLite snapshot before the first SELECT in a fresh session."""
        # sqlite3 legacy transaction control does not BEGIN on SELECT. A
        # deferred WAL read transaction keeps successive queries consistent
        # while allowing another connection's writer to commit.
        session.connection().exec_driver_sql("BEGIN DEFERRED")

    def _operation_command_id(self, operation_type: str, command_id: str | None) -> str:
        actor = current_operation_actor()
        candidate = command_id
        if candidate is None:
            candidate = (actor.command_id if actor else None) or f"{operation_type}:{uuid4().hex}"
        try:
            return normalize_command_id(candidate)
        except CommandIdentityError as error:
            raise WorkflowError("Operation command ID is invalid.") from error

    @staticmethod
    def _operation_fingerprint(operation_type: str, payload: dict[str, object]) -> str:
        return operation_fingerprint(operation_type, payload)

    @staticmethod
    def _decode_operation_receipt(raw: str) -> dict[str, object]:
        """One strict reader for lookup and replay of durable command results."""
        def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate operation receipt field.")
                result[key] = value
            return result

        def reject_constant(_value: str) -> None:
            raise ValueError("Non-JSON operation receipt constant.")

        try:
            if type(raw) is not str:
                raise ValueError("Receipt must be stored JSON text.")
            result = json.loads(raw, object_pairs_hook=unique_fields, parse_constant=reject_constant)
            if type(result) is not dict:
                raise ValueError("Receipt must contain an object.")
            return result
        except (ValueError, TypeError) as error:
            raise WorkflowError("The saved operation receipt is invalid.") from error

    def _claim_operation_command(
        self,
        session: Session,
        *,
        operation_type: str,
        command_id: str,
        payload: dict[str, object],
    ) -> tuple[OperationCommandRecord, dict[str, object] | None]:
        from nicegui_app.services.operation_context import head_roster_scope
        scope = head_roster_scope(self)
        if scope is not None:
            if operation_type not in scope[3]:
                actor = current_operation_actor()
                parent = session.get(OperationCommandRecord, actor.command_id)
                exact_child = (operation_type == 'member_exchange_action'
                    and scope[5].get(command_id) == (operation_type, payload)
                    and payload.get('parentPublicationCommand') == actor.command_id
                    and parent is not None and parent.status == 'pending'
                    and parent.operation_type == 'publication_published'
                    and parent.operation_type in scope[3]
                    and session.info.get('head_roster_parent_command') == actor.command_id)
                if not exact_child:
                    raise PermissionError('This Head entry does not permit that workflow operation.')
            authority = scope[1](session)
            payload = {**payload, 'headActor': current_operation_actor().subject}
            if scope[4] is not None:
                payload = {**payload, 'headRegistration': scope[4]}
        fingerprint = self._operation_fingerprint(operation_type, payload)
        existing = session.get(OperationCommandRecord, command_id)
        if scope is not None and scope[4] is not None and existing is None:
            from nicegui_app.services.publication_transfer import validate_head_registration
            validate_head_registration(self, session, scope[4])
        if existing is not None:
            self._command_backup_version(session, command_id)
            if (
                existing.operation_type != operation_type
                or existing.request_fingerprint != fingerprint
            ):
                raise WorkflowConflictError(
                    "This command ID was already used for different work. Start the action again."
                )
            if existing.status != "committed":
                raise WorkflowConflictError(
                    "This command is still being recovered. Refresh after the system is ready."
                )
            if scope is not None and current_operation_actor().command_id == command_id:
                audit = session.scalar(select(AuditEventRecord).where(AuditEventRecord.command_id == command_id,
                    AuditEventRecord.event_type == operation_type))
                prior = json.loads(audit.metadata_json).get("headAuthority", {}) if audit else {}
                authority_key = "globalGrantVersion" if authority["role"] == "system_administrator" else "membershipId"
                if any(prior.get(key) != authority[key] for key in ("role", "teamId", "yearStart", "accountId", "identityId", authority_key)):
                    raise PermissionError("The original command belongs to a different Study authority.")
            return existing, self._decode_operation_receipt(existing.result_json)

        now = self._now()
        record = OperationCommandRecord(
            command_id=command_id,
            operation_type=operation_type,
            request_fingerprint=fingerprint,
            status="pending",
            result_json="{}",
            created_at=now,
            completed_at=None,
            backup_policy_version=self._new_command_backup_policy_version(),
        )
        session.add(record)
        session.flush()
        if scope is not None and operation_type == 'publication_published':
            # Return applications are children of this newly claimed parent in
            # this exact transaction, before the parent's final commit receipt.
            session.info['head_roster_parent_command'] = command_id
        return record, None

    def _commit_operation_command(
        self,
        session: Session,
        *,
        record: OperationCommandRecord,
        result: dict[str, object],
        roster_week_id: int | None,
    ) -> None:
        now = self._now()
        record.status = "committed"
        record.result_json = json.dumps(
            result,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        record.completed_at = now
        from nicegui_app.persistence.notification_outbox import register
        register(session, record.command_id)
        from roster_core.command_backup_policy import policy_version
        if policy_version(record.backup_policy_version) == 2:
            return
        session.add(
            BackupObligationRecord(
                command_id=record.command_id,
                operation_type=record.operation_type,
                roster_week_id=roster_week_id,
                status="pending",
                backup_path=None,
                error=None,
                created_at=now,
                completed_at=None,
            )
        )

    def _fulfill_backup_obligation(self, command_id: str) -> Path:
        """Create or replay the verified snapshot owed by one committed command."""

        with self.maintenance.serialized_operation():
            with self._session() as session:
                obligation = session.scalar(
                    select(BackupObligationRecord).where(
                        BackupObligationRecord.command_id == command_id
                    )
                )
                if obligation is None:
                    raise WorkflowError("The operation backup obligation was not found.")
                if obligation.status == "completed" and obligation.backup_path:
                    path = Path(obligation.backup_path)
                    if path.is_file() and self.verify_backup(path).get("valid"):
                        return path
                operation_type = obligation.operation_type
                roster_week_id = obligation.roster_week_id
                reopen_obligation = obligation.status == "completed"

            if reopen_obligation:
                # A previously verified file can disappear or become invalid.
                # Reopen the obligation before creating its replacement so both
                # the snapshot and live receipt refer to the new recovery point.
                # Otherwise completion skips the already-completed row and leaves
                # a successful retry pointing at the unusable old file forever.
                with self._session() as session:
                    self._begin_serialized_write(session)
                    obligation = session.scalar(select(BackupObligationRecord).where(
                        BackupObligationRecord.command_id == command_id,
                    ))
                    if obligation is None:
                        raise WorkflowError("The operation backup obligation was not found.")
                    obligation.status = "pending"
                    obligation.backup_path = None
                    obligation.error = None
                    obligation.completed_at = None
                    session.commit()

            backup = self._create_and_record_backup(operation_type, roster_week_id, _legacy_command_id=command_id)
            if backup.success and backup.path is not None:
                self._complete_backup_obligations_with_snapshot(
                    backup.path,
                    command_ids=(command_id,),
                )
                return backup.path
            with self._session() as session:
                self._begin_serialized_write(session)
                obligation = session.scalar(
                    select(BackupObligationRecord).where(
                        BackupObligationRecord.command_id == command_id
                    )
                )
                if obligation is None:
                    raise WorkflowError("The operation backup obligation was not found.")
                obligation.status = "failed"
                obligation.backup_path = str(backup.path) if backup.path else None
                obligation.error = backup.error_message
                obligation.completed_at = None
                session.commit()
            return self._require_backup(backup, committed_event=operation_type)

    def _complete_backup_obligations_with_snapshot(
        self,
        backup_path: Path,
        *,
        command_ids: tuple[str, ...] | None = None,
    ) -> int:
        """Settle live obligations covered by one already-verified recovery point."""

        with self._session() as session:
            self._begin_serialized_write(session)
            statement = select(BackupObligationRecord).where(
                BackupObligationRecord.status != "completed"
            )
            if command_ids is not None:
                statement = statement.where(BackupObligationRecord.command_id.in_(command_ids))
            obligations = list(session.scalars(statement.order_by(BackupObligationRecord.id)).all())
            completed_at = self._now()
            for obligation in obligations:
                obligation.status = "completed"
                obligation.backup_path = str(backup_path)
                obligation.error = None
                obligation.completed_at = completed_at
            session.commit()
        return len(obligations)

    def pending_backup_obligation_count(self) -> int:
        with self._session() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(BackupObligationRecord)
                    .where(BackupObligationRecord.status != "completed")
                )
                or 0
            )

    def repair_pending_backup_obligations(self) -> int:
        """Attempt every pending repair, then fail closed if any repair failed."""

        with self._session() as session:
            command_ids = list(
                session.scalars(
                    select(BackupObligationRecord.command_id)
                    .where(BackupObligationRecord.status != "completed")
                    .order_by(BackupObligationRecord.id)
                ).all()
            )
        repaired = 0
        first_error: Exception | None = None
        for command_id in command_ids:
            try:
                self._fulfill_backup_obligation(str(command_id))
            except Exception as error:
                if first_error is None:
                    first_error = error
            else:
                repaired += 1
        if first_error is not None:
            raise first_error
        return repaired

    def _prefect_output(self, session: Session, record: PrefectRecord) -> dict[str, object]:
        days = session.scalars(
            select(PrefectAvailabilityRecord.day).where(PrefectAvailabilityRecord.membership_id == record.membership_id)
        ).all()
        return self._prefect_output_from_days(record, days)

    @staticmethod
    def _prefect_output_from_days(
        record: PrefectRecord,
        days: Iterable[str],
    ) -> dict[str, object]:
        """Render an already-loaded prefect without issuing another query."""
        return {
            "id": record.id,
            "membershipId": record.membership_id,
            "membershipVersion": record.membership_version,
            "teamId": record.team_id,
            "yearStart": record.year_start,
            "nameZh": record.name_zh,
            "nameEn": record.name_en,
            "form": record.form,
            "className": record.class_name,
            "roleCode": record.role_code,
            "historyWeight": record.history_weight,
            "historyDuties": record.history_duties,
            "availableDays": sorted(days, key=lambda day: int(SchoolDay[day])),
            "needsMentoring": record.needs_mentoring,
            "fixedGeneralDuty": record.fixed_general_duty,
            "remarks": record.remarks,
            "version": record.version,
            "active": record.active,
            "createdAt": record.created_at.isoformat(),
            "updatedAt": record.updated_at.isoformat(),
        }

    @staticmethod
    def _validate_prefect_input(prefect_input: PrefectInput) -> None:
        if not prefect_input.name_zh.strip():
            raise WorkflowError("Chinese name is required.")
        if not is_chinese_display_name(prefect_input.name_zh):
            raise WorkflowError("The authoritative prefect display name must be Chinese.")
        if prefect_input.form not in {"F.3", "F.4", "F.5", "F.6"}:
            raise WorkflowError("Form must be F.3, F.4, F.5, or F.6.")
        if not prefect_input.class_name.strip():
            raise WorkflowError("Class is required.")
        if prefect_input.role_code not in ROLE_CODES:
            raise WorkflowError("Role is not recognized.")
        # A verified membership can await the questionnaire without invented days.
        # Scheduling admission is a separate, date-scoped service decision.
        if any(day not in SchoolDay.__members__ for day in prefect_input.available_days):
            raise WorkflowError("Availability contains an invalid weekday.")
        if len(set(prefect_input.available_days)) != len(prefect_input.available_days):
            raise WorkflowError("Availability contains duplicate weekdays.")
        if prefect_input.fixed_general_duty != "NONE" and prefect_input.fixed_general_duty not in SchoolDay.__members__:
            raise WorkflowError("Fixed duty contains an invalid weekday.")
        if (
            prefect_input.role_code == PrefectRole.ASSISTANT_HEAD.value
            and prefect_input.fixed_general_duty != "NONE"
            and prefect_input.fixed_general_duty not in prefect_input.available_days
        ):
            raise WorkflowError("Fixed duty must also be an available weekday.")
        if prefect_input.history_weight < 0 or prefect_input.history_duties < 0:
            raise WorkflowError("History values cannot be negative.")

    @staticmethod
    def _assert_assist_fixed_day_available(
        session: Session,
        prefect_input: PrefectInput,
        *,
        exclude_prefect_id: str | None = None,
    ) -> None:
        """Reject two active Assistant Heads owning the same legacy weekday.

        Callers hold the workflow's serialized SQLite write transaction before
        reaching this query, so the validation and the following insert/update
        form one atomic decision rather than a check-then-write race.
        """

        if (
            prefect_input.role_code != PrefectRole.ASSISTANT_HEAD.value
            or prefect_input.fixed_general_duty == "NONE"
        ):
            return
        statement = select(PrefectRecord.id).where(
            PrefectRecord.active.is_(True),
            PrefectRecord.role_code == PrefectRole.ASSISTANT_HEAD.value,
            PrefectRecord.fixed_general_duty == prefect_input.fixed_general_duty,
        )
        if exclude_prefect_id is not None:
            statement = statement.where(PrefectRecord.id != exclude_prefect_id)
        if session.scalar(statement.limit(1)) is not None:
            raise WorkflowConflictError(
                "Another active Assistant Head Study Prefect already owns this fixed weekday."
            )


    def _active_prefects(self, session: Session, *, dates=None, membership_activity=None, exclude_paused=False) -> list[Prefect]:
        from nicegui_app.persistence.models import DatedPersonRecord
        from nicegui_app.services.directory_identity import school_year_fields
        if dates is None:
            records = self._active_prefect_records(session)
        else:
            years = {school_year_fields(day)["year_start"] for day in dates}
            if len(years) != 1:
                raise WorkflowError("A roster must use one explicit school-year membership profile.")
            statement = select(DatedPersonRecord).where(DatedPersonRecord.team_id == "study_prefects",
                DatedPersonRecord.year_start == next(iter(years)))
            if not membership_activity:
                statement = statement.where(DatedPersonRecord.active.is_(True))
            records = session.scalars(statement).all()
            records = [row for row in records if (membership_activity or {}).get(row.membership_id, row.active)]
        if exclude_paused:
            from nicegui_app.services.effective_availability import scheduling_states
            instructions = scheduling_states(session, (row.membership_id for row in records))
            records = [row for row in records if not instructions[row.membership_id]["paused"]]
        availability = defaultdict(set)
        for membership_id, day in session.execute(select(PrefectAvailabilityRecord.membership_id, PrefectAvailabilityRecord.day)
                .where(PrefectAvailabilityRecord.membership_id.in_([row.membership_id for row in records]))):
            availability[membership_id].add(SchoolDay[day])
        return [
            Prefect(
                id=record.id,
                name=record.name_zh,
                form=record.form,
                class_name=record.class_name,
                role=PrefectRole(record.role_code),
                available_days=frozenset(availability.get(record.membership_id, set())),
                history_weight=record.history_weight,
                history_duties=record.history_duties,
                needs_mentoring=record.needs_mentoring,
                fixed_general_duty=record.fixed_general_duty,
                remarks=record.remarks,
            )
            for record in records
        ]

    def _active_prefect_records(self, session: Session) -> list[PrefectRecord]:
        return session.scalars(select(PrefectRecord).where(PrefectRecord.active.is_(True))).all()

    def _availability_by_prefect(self, session: Session) -> dict[str, set[SchoolDay]]:
        availability: dict[str, set[SchoolDay]] = defaultdict(set)
        rows = session.execute(
            select(PrefectAvailabilityRecord.prefect_id, PrefectAvailabilityRecord.day)
            .join(PrefectRecord, PrefectRecord.membership_id == PrefectAvailabilityRecord.membership_id)
            .where(PrefectRecord.active.is_(True))
        ).all()
        for prefect_id, day in rows:
            availability[prefect_id].add(SchoolDay[day])
        return availability

    def _leave_days_for_week(self, session: Session, week_start: date) -> dict[str, set[SchoolDay]]:
        from nicegui_app.services.publication_types import leave_days_with_publications
        return leave_days_with_publications(self._declared_leave_days_for_week(session, week_start),
                                            week_start, self._current_publications(session))

    def _declared_leave_days_for_week(self, session: Session, week_start: date) -> dict[str, set[SchoolDay]]:
        leave_days: dict[str, set[SchoolDay]] = defaultdict(set)
        rows = session.scalars(
            select(LeaveDeclarationRecord).where(
                LeaveDeclarationRecord.week_start == week_start,
                LeaveDeclarationRecord.active.is_(True),
            )
        ).all()
        for row in rows:
            leave_days[row.prefect_id].add(SchoolDay[row.day])
        return leave_days


    @staticmethod
    def _leave_declaration_output(declaration: LeaveDeclarationRecord, prefect: PrefectRecord) -> dict[str, object]:
        return {
            "id": declaration.id,
            "weekStart": declaration.week_start,
            "prefectId": declaration.prefect_id,
            "prefectName": prefect.name_zh,
            "day": declaration.day,
            "reason": declaration.reason,
            "version": declaration.version,
            "createdAt": declaration.created_at,
            "updatedAt": declaration.updated_at,
        }


    def _audit(self, session: Session, event_type: str, roster_week_id: int | None, metadata: dict[str, object]) -> None:
        actor = current_operation_actor()
        from nicegui_app.services.operation_context import head_roster_scope
        scope = head_roster_scope(self)
        if scope is not None:
            metadata = {**metadata, 'headAuthority': scope[1](session)}
            if scope[4] is not None:
                metadata = {**metadata, 'headRegistration': scope[4]}
        session.add(
            AuditEventRecord(
                event_type=event_type,
                roster_week_id=roster_week_id,
                metadata_json=json.dumps(metadata, ensure_ascii=False, sort_keys=True),
                actor_subject=actor.subject if actor else None,
                actor_mode=actor.mode if actor else None,
                command_id=actor.command_id if actor else None,
                request_reference=actor.request_reference if actor and actor.request_reference else None,
                occurred_at=self._now(),
            )
        )

    @contextmanager
    def _session(self):
        if self.sessions is None:
            raise RuntimeError("Call bootstrap() before using the roster workflow.")
        try:
            with self.maintenance.operation():
                with self.sessions() as session:
                    session.info["business_date"] = self._now().date()
                    # Member authorization resolves this clock inside its own
                    # transaction; generic scheduling keeps its existing date.
                    session.info["member_utc_clock"] = self._now
                    session.info["synthetic_reader_reauthentication"] = getattr(self, "_synthetic_reader_reauthentication", None)
                    session.info["notification_smtp_policy"] = getattr(self, "notification_smtp_policy", None)
                    yield session
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

    def _dispose_database_connections(self) -> None:
        with self._backup_display_lock:
            self._backup_display_generation += 1
            self._backup_display_evidence.clear()
        if self.sessions is None:
            return
        engine = self.sessions.kw.get("bind")
        if engine is not None:
            engine.dispose()

    def _fairness_reconciliation(self, session: Session) -> FairnessReconciliationReport:
        session.flush()
        rows = session.execute(
            select(
                PrefectRecord,
                func.coalesce(func.sum(FairnessLedgerRecord.delta), 0.0),
                func.coalesce(func.sum(FairnessLedgerRecord.duty_delta), 0),
            )
            .outerjoin(
                FairnessLedgerRecord,
                FairnessLedgerRecord.prefect_id == PrefectRecord.id,
            )
            .group_by(PrefectRecord.id)
            .order_by(PrefectRecord.id)
        ).all()
        discrepancies: list[FairnessDiscrepancy] = []
        for record, ledger_weight, ledger_duties in rows:
            expected_weight = round(record.history_weight_anchor + float(ledger_weight), 4)
            expected_duties = record.history_duties_anchor + int(ledger_duties)
            if abs(expected_weight - record.history_weight) > 0.0001 or expected_duties != record.history_duties:
                discrepancies.append(
                    FairnessDiscrepancy(
                        prefect_id=record.id,
                        expected_weight=expected_weight,
                        actual_weight=record.history_weight,
                        expected_duties=expected_duties,
                        actual_duties=record.history_duties,
                    )
                )
        return FairnessReconciliationReport(len(rows), tuple(discrepancies))

    def _assert_fairness_reconciled(self, session: Session) -> None:
        if not self._fairness_reconciliation(session).balanced:
            raise WorkflowError("Fairness ledger reconciliation failed; the write was rolled back.")

    @staticmethod
    def _form_rank(form: str) -> int:
        return int(form.removeprefix("F."))

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc).replace(tzinfo=None)

    @staticmethod
    def _require_monday(week_start: date) -> None:
        if week_start.weekday() != 0:
            raise WorkflowError("A roster week must start on Monday.")
