"""Focused RosterWorkflow behavior extracted without changing its public API."""

from __future__ import annotations

from collections.abc import Mapping
import os
import re


from nicegui_app.persistence.database import current_migration_heads, policy_storage_is_valid, roster_history_readiness
from nicegui_app.persistence.dated_drafts import DATED_DRAFT_TABLES, dated_drafts_are_valid
from nicegui_app.persistence.publications import PUBLICATION_TABLES, publications_are_valid
from nicegui_app.persistence.models import (
    DatedDraftCurrentRecord,
    ExternalShareOutboxRecord,
    PublicationRevisionRecord,
)
from nicegui_app.persistence.member_sessions import active_revocations, merge_revocations
from nicegui_app.services.workflow_dependencies import (
    BackupResult,
    BackupRunRecord,
    BytesIO,
    CommittedWriteBackupError,
    HandoverBackupPackage,
    MaintenanceModeError,
    Path,
    PrefectRecord,
    Session,
    WorkflowError,
    WorkflowMaintenanceError,
    ZIP_DEFLATED,
    ZipFile,
    create_session_factory,
    datetime,
    defaultdict,
    func,
    hashlib,
    json,
    required_database_tables,
    select,
    sessionmaker,
    sqlite3,
    timezone,
    uuid4,
)
from nicegui_app.services.workflow_fencing import fenced_workflow_write
from nicegui_app.services.maintenance_protection import protection_fields, protection_is_valid


_REQUIRED_DATABASE_TABLES = required_database_tables()
# Old rehearsal databases remain paired with their old release bundles.
# The fresh baseline does not migrate historical schemas during restore.
_RESTORABLE_CORE_TABLES = _REQUIRED_DATABASE_TABLES
_POLICY_TABLES = frozenset({"school_year_policy_revisions", "school_year_policy_current"})
_REQUIRED_TABLES_BY_REVISION = {head: _REQUIRED_DATABASE_TABLES for head in current_migration_heads()}


def _restorable_migration_revisions() -> frozenset[str]:
    return current_migration_heads()


class RecoveryWorkflowMixin:
    def handover_readiness(self) -> dict[str, object]:
        """Return non-sensitive, practical checks for a successor's local handover."""
        return self.backup_overview(limit=1)["readiness"]

    def backup_overview(self, limit: int = 12, *, refresh: bool = False) -> dict[str, object]:
        """Build one time-stamped backup view without repeating integrity checks."""
        inventory = self.backup_inventory(limit=limit, recheck=refresh)
        verified_by_path = {
            Path(item["path"]).resolve(): item["verification"]
            for item in inventory["items"]
            if isinstance(item, dict) and item.get("path") is not None
        }
        with self._session() as session:
            self._begin_consistent_read(session)
            latest = session.scalar(
                select(BackupRunRecord)
                .order_by(BackupRunRecord.created_at.desc(), BackupRunRecord.id.desc())
                .limit(1)
            )
            prefect_count = session.scalar(
                select(func.count()).select_from(PrefectRecord).where(PrefectRecord.active.is_(True))
            ) or 0
            roster_count = session.scalar(select(func.count()).select_from(DatedDraftCurrentRecord)) or 0
        latest_path = Path(latest.backup_path) if latest and latest.backup_path else None
        latest_verification = None
        if latest_path is not None:
            latest_verification = verified_by_path.get(latest_path.resolve())
            if latest_verification is None:
                latest_verification = self.verify_backup(latest_path) if refresh else self._recorded_backup_verification(latest_path)
        policy_version = self._new_command_backup_policy_version()
        status = {
            "databasePath": self.database_path,
            "backupDirectory": self.backup_dir,
            "latestSuccess": latest.success if latest else None,
            "latestPath": latest_path,
            "latestCreatedAt": latest.created_at if latest else None,
            "latestVerification": latest_verification,
            "verificationScope": "fresh" if refresh else "last_observed",
            # Presentation evidence only; the creation API independently
            # enforces the adopted policy and any legacy obligation.
            "manualSnapshotSupported": type(policy_version) is int and policy_version == 1,
        }
        readiness = {
            "activePrefectCount": prefect_count,
            "rosterCount": roster_count,
            "verifiedBackup": bool(latest_verification and latest_verification.get("valid")),
            "backupPath": latest_path,
        }
        return {
            "status": status,
            "inventory": inventory,
            "readiness": readiness,
            "evidenceGeneratedAt": datetime.now(timezone.utc),
        }

    def backup_status(self) -> dict[str, object]:
        with self._session() as session:
            latest = session.scalar(
                select(BackupRunRecord)
                .order_by(BackupRunRecord.created_at.desc(), BackupRunRecord.id.desc())
                .limit(1)
            )
            latest_path = Path(latest.backup_path) if latest and latest.backup_path else None
            return {
                "databasePath": self.database_path,
                "backupDirectory": self.backup_dir,
                "latestSuccess": latest.success if latest else None,
                "latestPath": latest_path,
                "latestCreatedAt": latest.created_at if latest else None,
                "latestVerification": self.verify_backup(latest_path) if latest_path else None,
            }

    def verify_backup(self, backup_path: Path) -> dict[str, object]:
        """Always inspect bytes; retain a bounded display-only result afterwards."""
        with self._backup_display_lock:
            generation = self._backup_display_generation
        before = self._backup_display_stamp(backup_path)
        result = self._verify_backup_contents(backup_path)
        after = self._backup_display_stamp(backup_path)
        if before == after:
            key = str(backup_path.resolve())
            with self._backup_display_lock:
                if generation != self._backup_display_generation:
                    return result
                self._backup_display_evidence[key] = (after, {**result, "checkedAt": datetime.now(timezone.utc)})
                self._backup_display_evidence.move_to_end(key)
                while len(self._backup_display_evidence) > 24:
                    self._backup_display_evidence.popitem(last=False)
        return result

    @staticmethod
    def _backup_display_stamp(path: Path) -> tuple[object, ...]:
        result = []
        for candidate in (path, path.with_suffix(".manifest.json"), *RecoveryWorkflowMixin._sqlite_sidecar_paths(path)):
            try:
                stat = candidate.stat()
                result.append((stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
            except OSError:
                result.append(None)
        return tuple(result)

    def _recorded_backup_verification(self, path: Path) -> dict[str, object]:
        stamp = self._backup_display_stamp(path)
        with self._backup_display_lock:
            recorded = self._backup_display_evidence.get(str(path.resolve()))
            if recorded is not None and recorded[0] == stamp:
                return {**recorded[1], "evidenceScope": "last_observed"}
        # Unknown is not corrupt, and not permission to restore without preflight.
        return {"valid": False, "reasonCode": "not_rechecked", "checkedAt": None, "evidenceScope": "unknown"}

    def _verify_backup_contents(self, backup_path: Path) -> dict[str, object]:
        """Validate a current or supported legacy snapshot without mutating it."""
        if not backup_path.exists() or not backup_path.is_file():
            return {"valid": False, "reasonCode": "missing_file", "error": "Backup file was not found."}
        if backup_path.suffix != ".sqlite3":
            return {"valid": False, "reasonCode": "invalid_extension", "error": "Backup file must use the .sqlite3 extension."}

        sqlite_sidecars = [sidecar for sidecar in self._sqlite_sidecar_paths(backup_path) if sidecar.exists()]
        if sqlite_sidecars:
            return {
                "valid": False,
                "reasonCode": "snapshot_sidecar_present",
                "error": "Backup is not self-contained because SQLite journal sidecars are present.",
            }

        try:
            connection = sqlite3.connect(
                f"file:{backup_path.resolve().as_posix()}?mode=ro&immutable=1",
                uri=True,
            )
            try:
                integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
                from nicegui_app.persistence.backup_policy import backup_policy_is_valid
                if not backup_policy_is_valid(connection):
                    return {"valid": False, "reasonCode": "backup_policy_invalid",
                            "error": "Command backup policy and recovery evidence do not reconcile."}
                table_rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
                table_names = {str(row[0]) for row in table_rows}
                revision_rows = (
                    connection.execute("SELECT version_num FROM alembic_version").fetchall()
                    if "alembic_version" in table_names
                    else []
                )
                pending_obligations = (
                    int(
                        connection.execute(
                            "SELECT COUNT(*) FROM backup_obligations WHERE status <> 'completed'"
                        ).fetchone()[0]
                    )
                    if "backup_obligations" in table_names
                    else 0
                )
                history = roster_history_readiness(connection) if _REQUIRED_DATABASE_TABLES <= table_names else None
                policy_valid = policy_storage_is_valid(connection) if _POLICY_TABLES <= table_names else None
                dated_drafts_valid = dated_drafts_are_valid(connection) if DATED_DRAFT_TABLES <= table_names else None
                publications_valid = publications_are_valid(connection) if PUBLICATION_TABLES <= table_names else None
                from nicegui_app.persistence.availability_collections import collection_records_are_valid
                collections_valid = collection_records_are_valid(connection)
                from nicegui_app.persistence.data_lifecycle import lifecycle_storage_is_valid
                lifecycle_valid = lifecycle_storage_is_valid(connection)
                from nicegui_app.persistence.member_profile_settings import profile_settings_are_valid
                profile_settings_valid = profile_settings_are_valid(connection)
                from nicegui_app.persistence.notification_state import notification_state_is_valid
                notification_state_valid = notification_state_is_valid(connection)
                from nicegui_app.persistence.teacher_readers import teacher_readers_are_valid
                teacher_readers_valid = teacher_readers_are_valid(connection)
                from nicegui_app.persistence.attendance_proofs import attendance_storage_is_valid
                attendance_valid = attendance_storage_is_valid(connection)
                from nicegui_app.persistence.notification_delivery_exclusions import delivery_exclusions_are_valid
                delivery_policy_valid = delivery_exclusions_are_valid(connection)
                from nicegui_app.persistence.coordination_proofs import coordination_is_valid
                if {"coordination_sources", "coordination_events"} <= table_names and not coordination_is_valid(connection):
                    return {"valid": False, "reasonCode": "coordination_invalid", "error": "External source/event proofs do not reconcile."}
                from nicegui_app.persistence.departure_proofs import departures_are_valid
                if "membership_departures" in table_names and not departures_are_valid(connection):
                    return {"valid": False, "reasonCode": "departure_invalid", "error": "Membership termination proofs do not reconcile."}
            finally:
                connection.close()
        except sqlite3.Error as error:
            return {"valid": False, "reasonCode": "sqlite_unreadable", "error": f"SQLite could not open the backup: {error}"}

        try:
            checksum = self._sha256(backup_path)
        except OSError as error:
            return {
                "valid": False,
                "reasonCode": "missing_file",
                "integrity": integrity,
                "error": f"Backup file could not be read for checksum verification: {error}",
            }
        manifest_path = backup_path.with_suffix(".manifest.json")
        if not manifest_path.exists() or not manifest_path.is_file():
            return {
                "valid": False,
                "reasonCode": "manifest_missing",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Backup is missing its checksum manifest.",
            }
        try:
            manifest_bytes = manifest_path.read_bytes()
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            return {
                "valid": False,
                "reasonCode": "manifest_unreadable",
                "integrity": integrity,
                "sha256": checksum,
                "error": f"Backup manifest could not be read: {error}",
            }
        if not isinstance(manifest, Mapping):
            return {
                "valid": False,
                "reasonCode": "manifest_invalid",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Backup manifest must contain a JSON object.",
            }
        if not protection_is_valid(manifest):
            return {
                "valid": False,
                "reasonCode": "maintenance_protection_invalid",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Maintenance recovery purpose/version does not reconcile.",
            }
        manifest_checksum = manifest.get("sha256")
        if not isinstance(manifest_checksum, str) or manifest_checksum != checksum:
            return {
                "valid": False,
                "reasonCode": "checksum_mismatch",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Backup checksum does not match its manifest.",
            }
        if integrity != "ok":
            return {
                "valid": False,
                "reasonCode": "integrity_failed",
                "integrity": integrity,
                "sha256": checksum,
                "error": "SQLite integrity check failed.",
            }
        missing_core_tables = sorted(_RESTORABLE_CORE_TABLES - table_names)
        if missing_core_tables:
            return {
                "valid": False,
                "reasonCode": "schema_incomplete",
                "integrity": integrity,
                "sha256": checksum,
                "error": f"Backup is missing required core tables: {', '.join(missing_core_tables)}.",
            }
        revisions = {str(row[0]) for row in revision_rows}
        if len(revisions) != 1 or not revisions.issubset(_restorable_migration_revisions()):
            return {
                "valid": False,
                "reasonCode": "migration_unsupported",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Backup migration revision is missing, unknown, or newer than this release.",
            }
        schema_revision = next(iter(revisions))
        required_revision_tables = _REQUIRED_TABLES_BY_REVISION.get(schema_revision)
        if required_revision_tables is None:
            return {
                "valid": False,
                "reasonCode": "migration_unsupported",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Backup migration revision has no reviewed schema contract.",
            }
        missing_revision_tables = sorted(required_revision_tables - table_names)
        if missing_revision_tables:
            return {
                "valid": False,
                "reasonCode": "schema_incomplete",
                "integrity": integrity,
                "sha256": checksum,
                "error": (
                    f"Backup revision {schema_revision} is missing required tables: "
                    f"{', '.join(missing_revision_tables)}."
                ),
            }
        migration_required = revisions != current_migration_heads()
        if not lifecycle_valid:
            return {'valid':False,'reasonCode':'data_lifecycle_invalid','sha256':checksum,
                    'error':'Lifecycle policy, holds, tombstones or command/audit anchors do not reconcile.'}
        if not attendance_valid:
            return {'valid': False, 'reasonCode': 'attendance_invalid', 'sha256': checksum,
                    'error': 'Attendance policy, revisions or grant command anchors do not reconcile.'}
        if not teacher_readers_valid:
            return {'valid': False, 'reasonCode': 'teacher_reader_invalid', 'sha256': checksum,
                    'error': 'Reader authority, activation and commands do not reconcile.'}
        if not delivery_policy_valid:
            return {"valid": False, "reasonCode": "notification_delivery_policy_invalid", "sha256": checksum,
                    "error": "Delivery policy, command and audit evidence do not reconcile."}
        if not notification_state_valid:
            return {'valid': False, 'reasonCode': 'notification_state_invalid', 'sha256': checksum,
                    'error': 'Personal notification state, history and commands do not reconcile.'}
        if not profile_settings_valid:
            return {"valid": False, "reasonCode": "member_profile_settings_invalid", "sha256": checksum,
                    "error": "Contact or classification history and commands do not reconcile."}
        if not collections_valid:
            return {"valid": False, "reasonCode": "availability_collection_invalid", "sha256": checksum,
                    "error": "Questionnaire history, pointers or command evidence do not reconcile."}
        if (_POLICY_TABLES & table_names and policy_valid is not True):
            return {
                "valid": False,
                "reasonCode": "policy_invalid",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Backup policy history or its current pointers are invalid.",
            }
        if history and history != "ok":
            return {"valid": False, "reasonCode": history, "sha256": checksum,
                    "error": ("Fairness totals do not reconcile with the ledger." if history == "fairness_unreconciled"
                              else "Stored roster settings do not reconcile with their committed revisions.")}
        if DATED_DRAFT_TABLES & table_names and dated_drafts_valid is not True:
            return {"valid": False, "reasonCode": "dated_draft_invalid", "sha256": checksum,
                    "error": "Backup dated drafts or their immutable policy references are invalid."}
        if pending_obligations:
            return {
                "valid": False,
                "reasonCode": "backup_obligations_pending",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Backup contains committed writes without a settled recovery snapshot.",
            }
        if publications_valid is not True:
            return {
                "valid": False,
                "reasonCode": "publication_invalid",
                "integrity": integrity,
                "sha256": checksum,
                "error": "Backup publication history, rebuild proofs or current occupancy are invalid.",
            }
        return {
            "valid": True,
            "reasonCode": "verified_migration_required" if migration_required else "verified",
            "integrity": integrity,
            "sha256": checksum,
            "manifestSha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "tableCount": len(table_names),
            "schemaRevision": schema_revision,
            "migrationRequired": migration_required,
        }

    def restore_backup(self, backup_path: Path, *, expected_sha256: str | None = None) -> dict[str, object]:
        """Preflight a snapshot in isolation, then restore with automatic rollback."""
        if expected_sha256 is not None and (
            type(expected_sha256) is not str or re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None
        ):
            raise WorkflowError("The reviewed backup checksum is invalid. Review the backup again.")
        # Capture current disposal authority before entering destructive
        # maintenance, then require an exact recheck after ordinary writers drain.
        from nicegui_app.persistence.data_lifecycle import capture_frontier
        from nicegui_app.data_lifecycle_contract import digest as lifecycle_digest
        try:
            with self._session() as session:
                self._begin_consistent_read(session)
                lifecycle_frontier = capture_frontier(session)
        except Exception as error:
            raise WorkflowError('Current disposal authority is unavailable; restore stopped before maintenance.') from error
        try:
            with self.maintenance.restore_scope():
                with self._session() as session:
                    self._begin_consistent_read(session)
                    try:
                        current_frontier = capture_frontier(session)
                    except ValueError as error:
                        raise WorkflowError(str(error)) from error
                    if lifecycle_digest(current_frontier) != lifecycle_digest(lifecycle_frontier):
                        raise WorkflowError('Disposal authority changed during restore admission; review again.')
                managed_directory = self.backup_dir.resolve()
                requested_path = backup_path.resolve()
                try:
                    requested_path.relative_to(managed_directory)
                except ValueError as error:
                    raise WorkflowError("Only snapshots in the managed backup directory can be restored.") from error

                staged_path: Path | None = None
                prepared_path: Path | None = None
                rollback_path: Path | None = None
                restore_error: BaseException | None = None
                try:
                    staged_path, verification = self._stage_restore_source(requested_path)
                    if expected_sha256 is not None and verification["sha256"] != expected_sha256:
                        raise WorkflowError("The selected backup changed after review. Review and confirm it again.")
                    try:
                        with self._session() as session:
                            member_revocations = active_revocations(session, now=int(datetime.now(timezone.utc).timestamp()))
                            from nicegui_app.services.identity_recovery import capture_security
                            identity_security = capture_security(session)
                    except Exception as error:
                        raise WorkflowError(
                            "Current member session revocation evidence is unavailable; restore was stopped before installation."
                        ) from error
                    with self._session() as session:
                        external_shares = self._external_share_restore_evidence(session)
                    prepared_path = self._prepare_restore_candidate(
                        staged_path,
                        expected_sha256=str(verification["sha256"]),
                        member_revocations=member_revocations,
                        identity_security=identity_security,
                        external_shares=external_shares,
                        lifecycle_frontier=lifecycle_frontier,
                    )
                    # The prepared candidate is independent of this source copy.
                    # Refuse before replacing live data if the copy cannot be removed.
                    try:
                        self._cleanup_restore_staging(
                            (staged_path, staged_path.with_suffix(".manifest.json")), None,
                        )
                    except OSError as error:
                        raise WorkflowError(
                            "Restore staging cleanup failed before the live database was replaced."
                        ) from error
                    staged_path = None
                    protection = ({"_maintenance_purpose": "restore"}
                                  if self._new_command_backup_policy_version() == 2 else {})
                    pre_restore = self._create_and_record_backup(
                        "pre_restore", None, **protection)
                    pre_restore_path = self._require_backup(pre_restore)
                    try:
                        self._install_prepared_database(prepared_path)
                        with self._session() as session:
                            self._audit(
                                session,
                                "backup_restored",
                                None,
                                {
                                    "restoredFrom": str(requested_path),
                                    "preRestoreBackup": str(pre_restore_path),
                                    "sha256": verification["sha256"],
                                    "sourceSchemaRevision": verification["schemaRevision"],
                                    "memberSessionRevocationsPreserved": len(member_revocations),
                                },
                            )
                            self._assert_fairness_reconciled(session)
                            session.commit()
                        restored_backup = self._create_and_record_backup(
                            "backup_restored", None, **protection)
                        restored_backup_path = self._require_backup(restored_backup, committed_event="backup_restored")
                    except Exception as error:
                        try:
                            rollback_verification = self.verify_backup(pre_restore_path)
                            if not rollback_verification.get("valid"):
                                raise WorkflowError("The pre-restore recovery snapshot is no longer valid.")
                            rollback_path = self._prepare_restore_candidate(
                                pre_restore_path,
                                expected_sha256=str(rollback_verification["sha256"]),
                                member_revocations=member_revocations,
                                identity_security=identity_security,
                                lifecycle_frontier=lifecycle_frontier,
                            )
                            self._install_prepared_database(rollback_path)
                        except Exception as rollback_error:
                            self.maintenance.require_recovery_review(reason_code="restore_rollback_failed")
                            raise WorkflowError(
                                "Backup restore failed and automatic rollback could not be verified. "
                                "The system remains locked for recovery review."
                            ) from rollback_error
                        raise WorkflowError(
                            "Backup restore was not completed; the original database was restored automatically."
                        ) from error
                    # A successful replacement consumed the prepared path.
                    prepared_path = None
                    return {
                        "restoredFrom": backup_path,
                        "preRestoreBackup": pre_restore_path,
                        "restoredBackup": restored_backup_path,
                        "memberSessionRevocationsPreserved": len(member_revocations),
                    }
                except BaseException as error:
                    restore_error = error
                    raise
                finally:
                    self._cleanup_restore_staging(
                        (prepared_path, rollback_path, staged_path,
                         staged_path.with_suffix(".manifest.json") if staged_path is not None else None),
                        restore_error,
                    )
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

    @staticmethod
    def _cleanup_restore_staging(paths: tuple[Path | None, ...], restore_error: BaseException | None) -> None:
        cleanup_error = None
        for path in paths:
            if path is None:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                if restore_error is not None:
                    restore_error.add_note(f"Restore staging cleanup failed for {path.name}: {error}")
                elif cleanup_error is None:
                    cleanup_error = error
        if cleanup_error is not None:
            raise cleanup_error

    def _stage_restore_source(self, source_path: Path) -> tuple[Path, dict[str, object]]:
        """Copy one immutable source pair, then verify exactly the bytes used for restore."""

        if any(sidecar.exists() for sidecar in self._sqlite_sidecar_paths(source_path)):
            raise WorkflowError(
                "Backup verification failed: SQLite journal sidecars are not part of a managed snapshot."
            )
        staged_path = self.database_path.with_name(
            f".{self.database_path.name}.restore-source-{uuid4().hex}.sqlite3"
        )
        staged_manifest_path = staged_path.with_suffix(".manifest.json")
        try:
            self._copy_file_bytes(source_path, staged_path)
            self._copy_file_bytes(source_path.with_suffix(".manifest.json"), staged_manifest_path)
            verification = self.verify_backup(staged_path)
            if not verification.get("valid"):
                raise WorkflowError(
                    f"Backup verification failed: {verification.get('error', 'unknown error')}"
                )
            return staged_path, verification
        except Exception:
            staged_path.unlink(missing_ok=True)
            staged_manifest_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _external_share_restore_evidence(session: Session) -> dict[str, tuple]:
        """Capture only identity/provenance, never a delivery envelope or key."""
        result = {}
        for row in session.scalars(select(ExternalShareOutboxRecord)):
            if row.status == "revoked":
                continue
            if (row.status not in {"pending", "delivering", "delivered", "revocation_pending"}
                    or not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", row.share_id)):
                raise WorkflowError("Public share delivery evidence is invalid; restore was stopped before installation.")
            revision = session.get(PublicationRevisionRecord, (row.publication_id, row.roster_version)) if row.publication_id else None
            source_digest = hashlib.sha256(revision.document.encode("utf-8")).hexdigest() if revision else None
            result[row.share_id] = (
                (row.command_id, row.publication_id, row.roster_week_id, row.roster_version, row.content_digest),
                row.status,
                source_digest,
            )
        return result

    def _assert_restore_preserves_external_shares(self, session: Session, live_shares: Mapping) -> None:
        """Refuse loss of external capability ownership before replacing SQLite."""
        candidate = self._external_share_restore_evidence(session)
        for share_id, (identity, status, source_digest) in live_shares.items():
            target = session.scalar(select(ExternalShareOutboxRecord).where(ExternalShareOutboxRecord.share_id == share_id))
            target_identity = None if target is None else (
                target.command_id, target.publication_id, target.roster_week_id, target.roster_version, target.content_digest
            )
            preserved = target_identity == identity
            if preserved and target.status == "revoked":
                revision = session.get(PublicationRevisionRecord, (target.publication_id, target.roster_version)) if target.publication_id else None
                target_digest = hashlib.sha256(revision.document.encode("utf-8")).hexdigest() if revision else None
                preserved = target_digest == source_digest
            if preserved and target.status != "revoked":
                target_state = candidate.get(share_id)
                preserved = target_state is not None and (
                    target.status == "revocation_pending"
                    or (
                        status != "revocation_pending"
                        and source_digest is not None
                        and target_state[2] == source_digest
                        and self._share_is_current(session, target)
                    )
                )
            if not preserved:
                raise WorkflowError(
                    "Restore stopped before installation because it would discard unsettled public-share work "
                    f"(link ending {share_id[-8:]}). "
                    "In Access Control, revoke the affected active links and complete pending revocation retries; "
                    "after acknowledgment, review and retry this backup. The current database and selected backup were not replaced."
                )

    def _prepare_restore_candidate(self, source_path: Path, *, expected_sha256: str, member_revocations=(), identity_security=None, external_shares=None, lifecycle_frontier=None) -> Path:
        """Clone, migrate and reconcile a candidate without touching live data."""
        prepared_path = self.database_path.with_name(
            f".{self.database_path.name}.restore-{uuid4().hex}.tmp.sqlite3"
        )
        sessions: sessionmaker[Session] | None = None
        try:
            self._copy_file_bytes(source_path, prepared_path)
            if self._sha256(prepared_path) != expected_sha256:
                raise WorkflowError(
                    "Backup source changed after verification; restore was stopped before migration."
                )
            try:
                sessions = create_session_factory(prepared_path)
            except RuntimeError as exc:
                if "fairness_unreconciled" in str(exc):
                    raise WorkflowError(
                        "Fairness reconciliation failed: backup candidate does not match its ledger."
                    ) from exc
                raise WorkflowError(
                    "Backup preflight failed while opening the isolated restore candidate."
                ) from exc
            with sessions() as session:
                table_rows = session.connection().exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
                missing_tables = sorted(_REQUIRED_DATABASE_TABLES - {row[0] for row in table_rows})
                if missing_tables:
                    raise WorkflowError(
                        "Backup preflight failed: required schema tables are missing: "
                        f"{', '.join(missing_tables)}."
                    )
                revisions = {
                    str(row[0])
                    for row in session.connection().exec_driver_sql(
                        "SELECT version_num FROM alembic_version"
                    ).fetchall()
                }
                if revisions != current_migration_heads():
                    raise WorkflowError("Backup preflight failed: migration did not reach the current schema.")
                foreign_key_errors = session.connection().exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if foreign_key_errors:
                    raise WorkflowError("Backup preflight failed: foreign-key integrity is not valid.")
                pending_obligations = int(
                    session.connection().exec_driver_sql(
                        "SELECT COUNT(*) FROM backup_obligations WHERE status <> 'completed'"
                    ).scalar_one()
                )
                if pending_obligations:
                    raise WorkflowError(
                        "Backup preflight failed: recovery snapshot obligations are not settled."
                    )
                from nicegui_app.persistence.backup_policy import backup_policy_is_valid
                if not backup_policy_is_valid(session.connection().connection.driver_connection):
                    raise WorkflowError("Backup preflight failed: command backup policy evidence is invalid.")
                self._assert_fairness_reconciled(session)
                if external_shares is not None:
                    self._assert_restore_preserves_external_shares(session, external_shares)
                active_revocations(session, now=int(datetime.now(timezone.utc).timestamp()))
                merge_revocations(session, member_revocations)
                from nicegui_app.services.identity_recovery import preserve_security
                preserve_security(session, identity_security)
                from nicegui_app.persistence.data_lifecycle import preserve_frontier
                try:
                    preserve_frontier(session,lifecycle_frontier)
                except ValueError as error:
                    raise WorkflowError(str(error)) from error
                session.commit()
            # The composed security/disposal overlay must pass the ordinary
            # full read-only validators before it can replace the live path.
            from nicegui_app.persistence.database import database_readiness
            if database_readiness(prepared_path) != "ok":
                raise WorkflowError("Restored candidate evidence failed final readiness validation.")
            return prepared_path
        except Exception:
            if sessions is not None:
                engine = sessions.kw.get("bind")
                if engine is not None:
                    engine.dispose()
                sessions = None
            self._remove_sqlite_sidecars(prepared_path)
            prepared_path.unlink(missing_ok=True)
            raise
        finally:
            if sessions is not None:
                engine = sessions.kw.get("bind")
                if engine is not None:
                    engine.dispose()
            self._remove_sqlite_sidecars(prepared_path)

    def _install_prepared_database(self, prepared_path: Path) -> None:
        self._dispose_database_connections()
        self._remove_sqlite_sidecars(self.database_path)
        prepared_path.replace(self.database_path)
        self.sessions = create_session_factory(self.database_path)

    @staticmethod
    def _copy_file_bytes(source_path: Path, destination_path: Path) -> None:
        """Copy an immutable file through one open handle without reopening its path."""

        destination_path.unlink(missing_ok=True)
        with source_path.open("rb") as source, destination_path.open("xb") as destination:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                destination.write(block)

    @staticmethod
    def _remove_sqlite_sidecars(database_path: Path) -> None:
        for sidecar in RecoveryWorkflowMixin._sqlite_sidecar_paths(database_path):
            sidecar.unlink(missing_ok=True)

    @staticmethod
    def _sqlite_sidecar_paths(database_path: Path) -> tuple[Path, Path, Path]:
        return (
            Path(f"{database_path}-wal"),
            Path(f"{database_path}-shm"),
            Path(f"{database_path}-journal"),
        )

    def backups(self, limit: int = 12, *, recheck: bool = True) -> list[dict[str, object]]:
        """List recent managed snapshots with current verification evidence."""
        if limit < 1:
            return []
        selected = self._managed_backup_candidates(limit=limit)
        if not selected:
            return []
        if recheck:
            if not self._backup_scan_lock.acquire(blocking=False):
                raise WorkflowError("Backup verification is already running; wait for it to finish.")
            try:
                # One scan at a time; moving work off the UI thread does not lower CPU.
                verifications = [self.verify_backup(path) for path, _modified_at in selected]
            finally:
                self._backup_scan_lock.release()
        else:
            verifications = [self._recorded_backup_verification(path) for path, _modified_at in selected]
        return [
            {
                "path": path,
                "createdAt": datetime.fromtimestamp(modified_at),
                "verification": verification,
            }
            for (path, modified_at), verification in zip(selected, verifications, strict=True)
        ]

    def _managed_backup_candidates(self, *, limit: int | None = None) -> list[tuple[Path, float]]:
        """Return managed snapshots newest-first without performing expensive verification."""
        candidates: list[tuple[Path, float]] = []
        for path in self.backup_dir.glob("*.sqlite3"):
            try:
                modified_at = path.stat().st_mtime
            except OSError:
                continue
            candidates.append((path, modified_at))
        candidates.sort(key=lambda item: item[1], reverse=True)
        return candidates if limit is None else candidates[:limit]

    def backup_inventory(self, limit: int = 12, *, recheck: bool = True) -> dict[str, object]:
        """Summarize recent snapshot trust without exposing raw verification errors."""
        items = self.backups(limit=limit, recheck=recheck)
        reason_counts: dict[str, int] = defaultdict(int)
        verified_count = 0
        unchecked_count = 0
        for item in items:
            verification = item["verification"]
            if not isinstance(verification, dict):
                reason_counts["unknown"] += 1
                continue
            if verification.get("valid"):
                verified_count += 1
                continue
            if verification.get("reasonCode") == "not_rechecked":
                unchecked_count += 1
                continue
            reason_code = str(verification.get("reasonCode") or "unknown")
            reason_counts[reason_code] += 1
        return {
            "items": items,
            "checkedCount": len(items) - unchecked_count,
            "verifiedCount": verified_count,
            "invalidCount": len(items) - verified_count - unchecked_count,
            "uncheckedCount": unchecked_count,
            "invalidReasonCounts": dict(sorted(reason_counts.items())),
        }

    def create_verified_backup(self) -> Path:
        """Create an operator-requested recovery snapshot without changing roster data."""
        with self.maintenance.serialized_operation():
            backup = self._create_and_record_backup("manual_verified_backup", None)
            backup_path = self._require_backup(backup)
            self._complete_backup_obligations_with_snapshot(backup_path)
            return backup_path

    def create_verified_maintenance_backup(self, *, purpose: str) -> Path:
        """Protect an explicit maintenance/export request; never a command receipt.

        No route or environment flag invokes this method. Ordinary v2 writes and
        the general manual-backup API keep their existing no-snapshot policy.
        """
        if type(purpose) is not str or purpose not in (
                "release_update", "candidate_readiness", "offsite_export"):
            raise WorkflowMaintenanceError("Unsupported maintenance recovery purpose.")
        with self.maintenance.serialized_operation():
            backup = self._create_and_record_backup(
                "maintenance_" + purpose, None, _maintenance_purpose=purpose)
            backup_path = self._require_backup(backup)
            self._complete_backup_obligations_with_snapshot(backup_path)
            return backup_path

    def build_verified_handover_package(self) -> HandoverBackupPackage:
        """Package the latest verified managed snapshot for an operator-controlled handover copy."""
        source_backup_path: Path | None = None
        for candidate_path, _modified_at in self._managed_backup_candidates():
            if self.verify_backup(candidate_path).get("valid"):
                source_backup_path = candidate_path
                break
        if source_backup_path is None:
            raise WorkflowError("No verified backup is available for a handover package.")
        verification = self.verify_backup(source_backup_path)
        if not verification.get("valid"):
            raise WorkflowError(f"Backup verification failed: {verification.get('error', 'unknown error')}")
        staged_path: Path | None = None
        try:
            staged_path, verification = self._stage_restore_source(source_backup_path)
            staged_manifest_path = staged_path.with_suffix(".manifest.json")
            database_content = staged_path.read_bytes()
            manifest_content = staged_manifest_path.read_bytes()
            if hashlib.sha256(database_content).hexdigest() != verification["sha256"]:
                raise WorkflowError("Backup source changed after verification; handover packaging was stopped.")
            if hashlib.sha256(manifest_content).hexdigest() != verification["manifestSha256"]:
                raise WorkflowError("Backup manifest changed after verification; handover packaging was stopped.")

            manifest_name = source_backup_path.with_suffix(".manifest.json").name
            package = BytesIO()
            with ZipFile(package, mode="w", compression=ZIP_DEFLATED) as archive:
                archive.writestr(source_backup_path.name, database_content)
                archive.writestr(manifest_name, manifest_content)
                archive.writestr("README.txt", self._handover_package_readme(source_backup_path.name))
        finally:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)
                staged_path.with_suffix(".manifest.json").unlink(missing_ok=True)
        stamp = self._now().strftime("%Y%m%d-%H%M")
        return HandoverBackupPackage(
            filename=f"SYSS_Handover_Backup_{stamp}.zip",
            content=package.getvalue(),
            source_backup_path=source_backup_path,
        )

    @fenced_workflow_write(internal_backup=True)
    def _create_and_record_backup(self, event_type: str, roster_week_id: int | None, *,
                                _legacy_command_id=None, _maintenance_purpose=None) -> BackupResult:
        protection = {}
        if _maintenance_purpose is not None:
            if roster_week_id is not None:
                raise WorkflowMaintenanceError("Maintenance protection cannot describe a roster command.")
            try:
                protection = protection_fields(event_type, _maintenance_purpose)
            except ValueError as error:
                raise WorkflowMaintenanceError(str(error)) from error
        policy_version = self._new_command_backup_policy_version()
        if type(policy_version) is not int or policy_version not in (1, 2):
            raise WorkflowMaintenanceError("Unknown command backup policy cannot authorize recovery protection.")
        if policy_version != 1 and not protection:
            with self._session() as session:
                if _legacy_command_id is None or self._command_backup_version(session, _legacy_command_id) != 1:
                    raise WorkflowMaintenanceError("The current policy does not create additional recovery snapshots.")
        backup_path: Path | None = None
        published_backup = False
        try:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = self._now().strftime("%Y%m%d-%H%M%S-%f")
            # The maintenance manifest carries the exact event and purpose.
            # Keep the basename compact for snapshots under a Demo workspace.
            label = "m" if protection else event_type
            backup_path = self.backup_dir / f"{stamp}-{label}-{uuid4().hex}.sqlite3"
            # Do not repeat the published name in the staging path. Demo
            # backups already sit below the boot and workspace directories.
            temporary_path = self.backup_dir / f".stage-{uuid4().hex}.tmp"
            # Reserve only this attempt's staging file. Never open an existing
            # snapshot/staging file through SQLite or replace a published pair.
            with temporary_path.open("xb"):
                pass
            owned_sidecars = False
            try:
                if any(sidecar.exists() for sidecar in self._sqlite_sidecar_paths(temporary_path)):
                    raise FileExistsError("Backup staging sidecar already exists.")
                owned_sidecars = True
                source = sqlite3.connect(str(self.database_path))
                try:
                    destination = sqlite3.connect(str(temporary_path))
                    try:
                        source.backup(destination)
                    finally:
                        destination.close()
                finally:
                    source.close()
                self._settle_snapshot_backup_obligations(temporary_path, backup_path)
                # Exclusive creation is portable and refuses UUID/path collisions.
                # The manifest is published last; incomplete output never counts
                # as a verified snapshot and is retained for failure diagnosis.
                with backup_path.open("xb") as destination:
                    published_backup = True
                    with temporary_path.open("rb") as source:
                        while chunk := source.read(1024 * 1024):
                            destination.write(chunk)
                    destination.flush()
                    os.fsync(destination.fileno())
                manifest_path = backup_path.with_suffix(".manifest.json")
                with manifest_path.open("xb") as manifest:
                    manifest.write(json.dumps(
                        {
                            "eventType": event_type,
                            "rosterWeekId": roster_week_id,
                            "createdAt": self._now().isoformat(),
                            "database": self.database_path.name,
                            "sha256": self._sha256(backup_path),
                            **protection,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8"))
                    manifest.flush()
                    os.fsync(manifest.fileno())
                verification = self.verify_backup(backup_path)
                if not verification.get("valid"):
                    result = BackupResult(
                        False,
                        backup_path,
                        f"Snapshot verification failed: {verification.get('error', 'unknown error')}",
                    )
                else:
                    result = BackupResult(True, backup_path)
            finally:
                # Only this exclusively reserved staging file and sidecars
                # created after its empty-sidecar check belong to this attempt.
                try:
                    if owned_sidecars:
                        self._remove_sqlite_sidecars(temporary_path)
                finally:
                    temporary_path.unlink(missing_ok=True)
        except Exception as error:  # pragma: no cover - exercised by filesystem failures
            result = BackupResult(False, backup_path if published_backup else None, str(error))
        try:
            self._record_backup_result(event_type, roster_week_id, result)
        except Exception as error:  # pragma: no cover - forced through a deterministic test seam
            return BackupResult(
                False,
                result.path,
                f"Backup evidence recording failed: {type(error).__name__}",
            )
        return result

    def _settle_snapshot_backup_obligations(self, snapshot_path: Path, recovery_path: Path) -> None:
        """Make a recovery snapshot independently write-ready without changing live state."""

        connection = sqlite3.connect(str(snapshot_path))
        normalized = False
        try:
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "backup_obligations" in tables:
                completed_at = self._now().strftime("%Y-%m-%d %H:%M:%S.%f")
                connection.execute(
                    """
                    UPDATE backup_obligations
                    SET status = 'completed', backup_path = ?, error = NULL, completed_at = ?
                    WHERE status <> 'completed'
                    """,
                    (str(recovery_path), completed_at),
                )
            connection.commit()
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            journal_mode = connection.execute("PRAGMA journal_mode = DELETE").fetchone()
            if journal_mode is None or str(journal_mode[0]).lower() != "delete":
                raise sqlite3.OperationalError(
                    "Recovery snapshot could not be finalized in DELETE journal mode."
                )
            connection.commit()
            normalized = True
        finally:
            connection.close()
        if normalized:
            self._remove_sqlite_sidecars(snapshot_path)

    def _record_backup_result(self, event_type: str, roster_week_id: int | None, result: BackupResult) -> None:
        """Persist snapshot evidence without allowing this secondary write to hide committed roster state."""
        with self._session() as session:
            session.add(
                BackupRunRecord(
                    event_type=event_type,
                    roster_week_id=roster_week_id,
                    backup_path=str(result.path) if result.path else None,
                    success=result.success,
                    error_message=result.error_message,
                    created_at=self._now(),
                )
            )
            session.commit()

    @staticmethod
    def _handover_package_readme(snapshot_name: str) -> str:
        return (
            "Sing Yin Study Prefect Duty Roster System — verified handover backup\n"
            "\n"
            "此封包只供學校批准的加密離機保存及交接使用，內含一份已驗證 SQLite 快照及其 SHA-256 manifest。"
            "請勿電郵、公開上載或傳送至未經批准的平台。\n"
            "\n"
            "還原方法：把此封包解壓至受控位置，將 SQLite 檔案及同名 manifest 放回系統的 data/backups/ 目錄，"
            "然後在「系統設定」選擇顯示為「已驗證」的快照。還原前系統會先建立安全快照。\n"
            "\n"
            "This package is for school-approved encrypted offline storage and handover only. It contains one verified SQLite snapshot and its SHA-256 manifest. Do not email, publicly upload, or share it through an unapproved service.\n"
            "\n"
            "Restore: extract both files to a controlled location, return the SQLite file and its matching manifest to data/backups/, then select a Verified snapshot in Settings. The system creates a safety snapshot before restore.\n"
            f"\nSnapshot included: {snapshot_name}\n"
        )

    @staticmethod
    def _require_backup(backup: BackupResult, *, committed_event: str | None = None) -> Path:
        if not backup.success or backup.path is None:
            if committed_event is not None:
                raise CommittedWriteBackupError(committed_event, backup.error_message)
            raise WorkflowError(f"Data was saved, but automatic backup failed: {backup.error_message or 'unknown error'}")
        return backup.path

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
