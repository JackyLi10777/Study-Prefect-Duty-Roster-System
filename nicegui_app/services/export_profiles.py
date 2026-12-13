"""Role-checked, versioned presentation profiles for the existing export workflow."""

from dataclasses import dataclass, replace
import hashlib

from sqlalchemy import func, select

from nicegui_app.persistence.export_profile_models import ExportProfileDefaultRecord, ExportProfileRevisionRecord
from nicegui_app.persistence.export_profiles import DEFAULT_OPERATION, OPERATIONS, profile_receipt
from nicegui_app.persistence.models import OperationCommandRecord
from nicegui_app.services.maintenance import MaintenanceModeError
from nicegui_app.services.operation_context import current_operation_actor
from nicegui_app.roster_export_profile import (
    BUILT_INS, ExportProfileCatalogSnapshot, ExportProfileRevision, RosterExportProfile,
    builtin_export_profile, decode_profile, encode_profile, profile_id, profile_number,
)
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError, WorkflowMaintenanceError
from roster_core.command_identity import normalize_command_id


@dataclass(frozen=True)
class ExportProfileResult:
    command_id: str
    profile_revision: ExportProfileRevision
    default_id: str
    default_revision: int
    backup_status: str
    replayed: bool = False
    backup_policy_version: int | None = None


class ExportProfileWorkflowMixin:
    def _require_export_profile_manager(self, command_id=None, *, session=None):
        actor = current_operation_actor()
        if actor is None or actor.mode not in {"admin", "local_maintenance"}:
            raise PermissionError("Administration is required to manage export profiles.")
        self._require_policy_actor(command_id, session=session)

    def _export_profile_snapshot(self, session, identity, version=None):
        identity = profile_id(identity)
        if version is not None:
            profile_number(version)
        if identity in BUILT_INS and version == 1:
            return builtin_export_profile(identity)
        model = ExportProfileRevisionRecord
        query = select(model).where(model.profile_id == identity)
        query = (query.where(model.version == version) if version is not None
                 else query.order_by(model.version.desc()).limit(1))
        record = session.scalar(query)
        if record is None:
            if identity in BUILT_INS and version is None:
                return builtin_export_profile(identity)
            raise WorkflowError("The export profile version was not found.")
        return ExportProfileRevision(decode_profile(record.document), record.version, record.archived)

    def _export_profile_default(self, session, version=None):
        if version == 0:
            return BUILT_INS[0], 0
        query = select(ExportProfileDefaultRecord)
        query = (query.where(ExportProfileDefaultRecord.revision == version) if version is not None
                 else query.order_by(ExportProfileDefaultRecord.revision.desc()).limit(1))
        row = session.scalar(query)
        if row is None:
            if version is not None:
                raise WorkflowError("The default profile version was not found.")
            return BUILT_INS[0], 0
        return row.profile_id, row.revision

    def export_profiles(self, *, include_archived=False):
        if type(include_archived) is not bool:
            raise ValueError("Choose the active or archived profile list.")
        authorize = self._require_export_profile_manager if include_archived else self._require_policy_actor
        authorize()
        with self._session() as session:
            self._begin_consistent_read(session)
            authorize(session=session)
            defaults = self._export_profile_default(session)
            model = ExportProfileRevisionRecord
            latest = (select(model.profile_id, func.max(model.version).label("version"))
                      .group_by(model.profile_id).subquery())
            rows = session.scalars(select(model).join(latest, (model.profile_id == latest.c.profile_id)
                                                      & (model.version == latest.c.version)))
            profiles = {key: builtin_export_profile(key) for key in BUILT_INS}
            for row in rows:
                profiles[row.profile_id] = ExportProfileRevision(decode_profile(row.document), row.version, row.archived)
            values = tuple(item for item in profiles.values() if include_archived or not item.archived)
            return ExportProfileCatalogSnapshot(tuple(sorted(values, key=lambda item: (
                not item.built_in, item.profile.name.casefold(), item.profile.profile_id))), *defaults)

    def export_profile(self, profile_id=None, *, version=None):
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            identity = self._export_profile_default(session)[0] if profile_id is None else profile_id
            value = self._export_profile_snapshot(session, identity, version)
            if value.archived and version is None:
                raise WorkflowError("Choose an active export profile or its exact earlier version.")
            return value

    def export_profile_history(self, identity):
        identity = profile_id(identity)
        self._require_export_profile_manager()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_export_profile_manager(session=session)
            model = ExportProfileRevisionRecord
            rows = session.scalars(select(model).where(model.profile_id == identity).order_by(model.version.desc()))
            versions = tuple(ExportProfileRevision(decode_profile(row.document), row.version, row.archived) for row in rows)
            if identity in BUILT_INS:
                return (*versions, builtin_export_profile(identity))
            if not versions:
                raise WorkflowError("The export profile version was not found.")
            return versions

    def create_export_profile(self, profile, *, command_id):
        self._require_export_profile_manager(command_id)
        identity = _new_identity(command_id)
        profile = replace(_validated(profile), profile_id=identity)
        return self._run_export_profile_command("export_profile_created", command_id,
            {"profile": encode_profile(profile)}, lambda _: ExportProfileRevision(profile, 1))

    def duplicate_export_profile(self, identity, *, version, name, command_id):
        self._require_export_profile_manager(command_id)
        source_id, version, name = profile_id(identity), profile_number(version), _profile_name(name)
        identity = _new_identity(command_id)

        def duplicate(session):
            original = self._export_profile_snapshot(session, source_id, version)
            profile = replace(original.profile, profile_id=identity, name=name)
            return ExportProfileRevision(profile, 1)

        return self._run_export_profile_command("export_profile_duplicated", command_id,
            {"sourceId": source_id, "sourceVersion": version, "name": name}, duplicate)

    def update_export_profile(self, profile, *, expected_version, command_id):
        self._require_export_profile_manager(command_id)
        profile = _validated(profile)
        identity, expected_version = profile_id(profile.profile_id), profile_number(expected_version)

        def update(session):
            current = self._editable_export_profile(session, identity, expected_version)
            if current.built_in and profile.name != current.profile.name:
                raise ValueError("Duplicate the built-in profile to give it another name.")
            return ExportProfileRevision(profile, current.version + 1)

        return self._run_export_profile_command("export_profile_updated", command_id,
            {"profile": encode_profile(profile), "expectedVersion": expected_version}, update)

    def archive_export_profile(self, identity, *, expected_version, command_id):
        self._require_export_profile_manager(command_id)
        identity, expected_version = profile_id(identity), profile_number(expected_version)
        if identity in BUILT_INS:
            raise ValueError("Built-in export profiles cannot be archived.")

        def archive(session):
            current = self._editable_export_profile(session, identity, expected_version)
            if self._export_profile_default(session)[0] == identity:
                raise WorkflowConflictError("Select a different default profile before archiving this one.")
            return replace(current, version=current.version + 1, archived=True)

        return self._run_export_profile_command("export_profile_archived", command_id,
            {"profileId": identity, "expectedVersion": expected_version}, archive)

    def restore_builtin_export_profile(self, identity, *, expected_version, command_id):
        self._require_export_profile_manager(command_id)
        identity, expected_version = profile_id(identity), profile_number(expected_version)
        if identity not in BUILT_INS:
            raise ValueError("Select a built-in export profile to restore.")

        def restore(session):
            current = self._editable_export_profile(session, identity, expected_version)
            return replace(builtin_export_profile(identity), version=current.version + 1)

        return self._run_export_profile_command("export_profile_restored", command_id,
            {"profileId": identity, "expectedVersion": expected_version}, restore)

    def set_default_export_profile(self, identity, *, expected_default_revision, command_id):
        self._require_export_profile_manager(command_id)
        identity = profile_id(identity)
        expected_default_revision = profile_number(expected_default_revision, zero=True)

        def select_default(session):
            if self._export_profile_default(session)[1] != expected_default_revision:
                raise WorkflowConflictError("The default changed. Review the current default and try again.")
            current = self._export_profile_snapshot(session, identity)
            if current.archived:
                raise WorkflowConflictError("Choose an active export profile for the default.")
            return current

        return self._run_export_profile_command(DEFAULT_OPERATION, command_id,
            {"profileId": identity, "expectedDefaultRevision": expected_default_revision}, select_default)

    def _editable_export_profile(self, session, identity, expected_version):
        current = self._export_profile_snapshot(session, identity)
        if current.version != expected_version or current.archived:
            raise WorkflowConflictError("The export profile changed or is archived. Refresh before saving.")
        return current

    def _run_export_profile_command(self, operation, command_id, payload, action):
        command_id = normalize_command_id(command_id)
        try:
            with self.maintenance.serialized_operation():
                with self._session() as session:
                    self._begin_serialized_write(session)
                    self._require_export_profile_manager(command_id, session=session)
                    if session.get(OperationCommandRecord, command_id) is None:
                        self._assert_business_write_admitted(operation)
                    command, receipt = self._claim_operation_command(session, operation_type=operation,
                        command_id=command_id, payload=payload)
                    replayed = receipt is not None
                    if replayed:
                        current, defaults = self._replay_export_profile(session, operation, command_id, receipt)
                    else:
                        current = action(session)
                        identity = current.profile.profile_id
                        raw = encode_profile(current.profile)
                        defaults = self._export_profile_default(session)
                        if operation == DEFAULT_OPERATION:
                            defaults = (identity, defaults[1] + 1)
                            session.add(ExportProfileDefaultRecord(revision=defaults[1], profile_id=identity,
                                profile_version=current.version, command_id=command_id))
                        else:
                            session.add(ExportProfileRevisionRecord(profile_id=identity, version=current.version,
                                document=raw, archived=current.archived, command_id=command_id))
                        result = profile_receipt(identity, current.version, raw, current.archived, *defaults)
                        self._audit(session, operation, None, result)
                        self._commit_operation_command(session, record=command, result=result, roster_week_id=None)
                    session.commit()
                try:
                    disposition = self._settle_command_backup(command_id)
                except Exception:
                    if self._command_backup_fields(command_id).get("backupPolicyVersion") == 2:
                        raise
                    return ExportProfileResult(command_id, current, *defaults, "pending", replayed)
                return ExportProfileResult(command_id, current, *defaults, disposition.status, replayed,
                                           2 if disposition.version == 2 else None)
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error

    def _replay_export_profile(self, session, operation, command_id, receipt):
        try:
            identity, version = profile_id(receipt["profileId"]), profile_number(receipt["profileVersion"])
            default_revision = profile_number(receipt["defaultRevision"], zero=True)
            current = self._export_profile_snapshot(session, identity, version)
            defaults = self._export_profile_default(session, default_revision)
            if operation == DEFAULT_OPERATION:
                row = session.get(ExportProfileDefaultRecord, default_revision)
                owns_revision = row is not None and (row.profile_id, row.profile_version) == (identity, version)
            else:
                row = session.get(ExportProfileRevisionRecord, (identity, version))
                owns_revision = row is not None
            if (not owns_revision or row.command_id != command_id or type(receipt["archived"]) is not bool
                    or receipt != profile_receipt(
                    identity, version, encode_profile(current.profile), current.archived, *defaults)):
                raise ValueError("The command does not own this profile version.")
            return current, defaults
        except (ValueError, KeyError, TypeError, WorkflowError) as error:
            raise WorkflowError("The saved export profile receipt is invalid.") from error

    def export_profile_command_result(self, *, command_id):
        command_id = normalize_command_id(command_id)
        self._require_export_profile_manager(command_id)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_export_profile_manager(command_id, session=session)
            command = session.get(OperationCommandRecord, command_id)
            if command is None or command.operation_type not in OPERATIONS:
                return None
            if command.status != "committed":
                raise WorkflowError("The profile command has no committed result.")
            receipt = self._decode_operation_receipt(command.result_json)
            current, defaults = self._replay_export_profile(session, command.operation_type, command_id, receipt)
        disposition = self._read_command_backup(command_id)
        return ExportProfileResult(command_id, current, *defaults, disposition.status, True,
                                   2 if disposition.version == 2 else None)


def _new_identity(command_id):
    return "custom-" + hashlib.sha256(normalize_command_id(command_id).encode("utf-8")).hexdigest()[:32]


def _profile_name(name):
    if type(name) is not str or not 1 <= len(name.strip()) <= 80 or any(ord(char) < 32 for char in name):
        raise ValueError("Enter a single-line export profile name of up to 80 characters.")
    return name.strip()


def _validated(profile):
    # Round trip before writes so the renderer and repository use one contract.
    profile = decode_profile(encode_profile(profile))
    return replace(profile, name=_profile_name(profile.name))
