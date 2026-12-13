"""Independent templates over existing identity, transaction and backup owners."""
from dataclasses import dataclass, replace
import hashlib
import re
from sqlalchemy import select, func

from roster_core.command_identity import normalize_command_id
from roster_core.custom_template import capture_template, encode_template, decode_template, CustomTemplate
from nicegui_app.persistence.models import CustomTemplateRevisionRecord, OperationCommandRecord
from nicegui_app.services.dated_draft_types import draft_identity, draft_version
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError, WorkflowMaintenanceError
from nicegui_app.services.maintenance import MaintenanceModeError


@dataclass(frozen=True)
class TemplateSnapshot:
    identity: str
    version: int
    settings: CustomTemplate
    active: bool


@dataclass(frozen=True)
class TemplateResult:
    command_id: str
    snapshot: TemplateSnapshot
    backup_status: str
    replayed: bool = False
    backup_policy_version: int | None = None


@dataclass(frozen=True)
class TemplateFormSeed:
    policy_ref: object
    custom: object
    schedule: object
    exceptions: object
    assist_mode: object
    history_multiplier: float


def template_form_seed(settings):
    from roster_core.cp_draft import CpPolicyRevision
    from roster_core.policy_settings import PolicyRevision
    from roster_policy.configurable import CpPolicy, ScheduleExceptions
    from roster_policy.custom import compile_custom
    if not isinstance(settings, CustomTemplate):
        raise ValueError("Use reviewed template settings.")
    reference = (CpPolicyRevision if isinstance(settings.policy, CpPolicy) else PolicyRevision)(settings.year_start, 1, settings.policy)
    exceptions = ScheduleExceptions(closed_dates=settings.closed_dates)
    return TemplateFormSeed(reference, settings.custom,
        compile_custom(settings.policy, settings.custom, year_start=settings.year_start, exceptions=exceptions),
        exceptions, settings.assist_mode, settings.history_multiplier)


def template_identity(value):
    if type(value) is not str or re.fullmatch(r"TPL-[0-9a-f]{32}", value) is None:
        raise ValueError("Choose an existing template.")
    return value


def template_update(previous, *, name=None, active=None, post_display=None):
    if (name is None and active is None and post_display is None) or (active is not None and type(active) is not bool):
        raise ValueError("Choose an explicit template change.")
    settings = previous.settings
    if post_display is not None:
        from nicegui_app.services.policy_form import seat_display_rows, parse_workload_weight, eligibility_from_document

        posts = settings.policy.businesses
        if type(post_display) is not dict or set(post_display) != {post.business.value for post in posts}:
            raise ValueError("Use the template's existing post identities.")
        updated = []
        for post in posts:
            row = post_display[post.business.value]
            if (type(row) is not dict or set(row) - {'name_zh', 'workload_weight', 'eligibility'} != {"name", "room", "seats"}
                    or any(type(value) is not str for value in row.values()) or len(row["room"]) > 80):
                raise ValueError("Use explicit post names, locations and numbered seat display settings.")
            updated.append(replace(post, display_name=row["name"], display_name_zh=row.get('name_zh', post.display_name_zh),
                workload_weight=parse_workload_weight(row['workload_weight']) if 'workload_weight' in row else post.workload_weight,
                eligibility=eligibility_from_document(row['eligibility'], allow_members=False) if 'eligibility' in row else post.eligibility,
                room=row["room"].strip() or None,
                location_id=post.location_id if row["room"].strip() == (post.room or "") else None,
                seat_display=seat_display_rows(row["seats"])))
        settings = replace(settings, policy=replace(settings.policy, businesses=tuple(updated)))
    if name is not None:
        settings = replace(settings, name=name)
    return TemplateSnapshot(previous.identity, previous.version + 1, settings,
        previous.active if active is None else active)


def list_arguments(page, archived):
    if type(page) is not int or not 1 <= page <= 100000 or type(archived) is not bool:
        raise ValueError("Choose a template page and archive view.")


class CustomTemplateWorkflowMixin:
    def _template_snapshot(self, session, identity, version=None):
        template_identity(identity)
        if version is not None:
            draft_version(version)
        query = select(CustomTemplateRevisionRecord).where(CustomTemplateRevisionRecord.template_id == identity)
        query = query.where(CustomTemplateRevisionRecord.version == version) if version is not None else query.order_by(CustomTemplateRevisionRecord.version.desc()).limit(1)
        row = session.scalar(query)
        if row is None:
            raise WorkflowError("Template revision was not found.")
        return TemplateSnapshot(row.template_id, row.version, decode_template(row.document), row.active)

    def custom_template(self, identity, *, version=None):
        self._require_policy_actor()
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            return self._template_snapshot(session, identity, version)

    def custom_templates(self, *, page=1, archived=False):
        self._require_policy_actor()
        list_arguments(page, archived)
        row = CustomTemplateRevisionRecord
        latest = select(row.template_id, func.max(row.version).label("version")).group_by(row.template_id).subquery()
        query = select(row).join(latest, (row.template_id == latest.c.template_id) & (row.version == latest.c.version))
        query = query.where(row.active.is_(not archived)).order_by(row.template_id).offset((page - 1) * 20).limit(20)
        with self._session() as session:
            self._begin_consistent_read(session)
            self._require_policy_actor(session=session)
            from nicegui_app.services.operation_context import head_roster_scope
            scope = head_roster_scope(self)
            if scope is not None:
                year = scope[1](session)['yearStart']
                start = func.json_extract(row.document, '$.custom.period[0]')
                query = query.where(start >= f'{year:04d}-09-01', start < f'{year+1:04d}-09-01')
            return tuple(TemplateSnapshot(item.template_id, item.version, decode_template(item.document), item.active)
                for item in session.scalars(query))

    def save_custom_template(self, schedule_id, *, expected_draft_version, name, command_id):
        draft_identity(schedule_id)
        draft_version(expected_draft_version)
        identity = "TPL-" + hashlib.sha256(normalize_command_id(command_id).encode()).hexdigest()[:32]
        payload = dict(schedule_id=schedule_id, draft_version=expected_draft_version, name=name)
        def save(session):
            draft = self._read_dated_draft(session, schedule_id)
            if draft.version != expected_draft_version:
                raise WorkflowConflictError("The source draft changed; review its settings again.")
            return TemplateSnapshot(identity, 1, capture_template(draft.draft, name), True)
        return self._run_template_command("custom_template_saved", command_id, payload, save)

    def update_custom_template(self, identity, *, expected_version, command_id, name=None, active=None, post_display=None):
        template_identity(identity)
        draft_version(expected_version)
        payload = dict(identity=identity, expected_version=expected_version, name=name, active=active)
        if post_display is not None:
            payload["post_display"] = post_display
        def update(session):
            previous = self._template_snapshot(session, identity)
            if previous.version != expected_version:
                raise WorkflowConflictError("The template changed; reload before editing.")
            return template_update(previous, name=name, active=active, post_display=post_display)
        return self._run_template_command("custom_template_updated", command_id, payload, update)

    def _run_template_command(self, operation, command_id, payload, action):
        command_id = normalize_command_id(command_id)
        self._require_policy_actor(command_id)
        try:
            with self.maintenance.serialized_operation():
                with self._session() as session:
                    self._begin_serialized_write(session)
                    if session.get(OperationCommandRecord, command_id) is None:
                        self._assert_business_write_admitted(operation)
                    command, receipt = self._claim_operation_command(session, operation_type=operation, command_id=command_id, payload=payload)
                    if receipt is not None:
                        if set(receipt) != {"identity", "version"}:
                            raise WorkflowError("Invalid template receipt.")
                        result = self._template_snapshot(session, receipt["identity"], receipt["version"])
                        row = session.get(CustomTemplateRevisionRecord, (result.identity, result.version))
                        if row.command_id != command_id:
                            raise WorkflowError("Template receipt belongs to another command.")
                    else:
                        result = action(session)
                        session.add(CustomTemplateRevisionRecord(template_id=result.identity, version=result.version,
                            document=encode_template(result.settings), active=result.active, command_id=command_id))
                        self._audit(session, operation, None, {"templateVersion": result.version})
                        self._commit_operation_command(session, record=command,
                            result={"identity": result.identity, "version": result.version}, roster_week_id=None)
                    session.commit()
                try:
                    disposition = self._settle_command_backup(command_id)
                except Exception:
                    if self._command_backup_fields(command_id).get("backupPolicyVersion") == 2:
                        raise
                    return TemplateResult(command_id, result, "pending", receipt is not None)
                return TemplateResult(command_id, result, disposition.status, receipt is not None,
                    2 if disposition.version == 2 else None)
        except MaintenanceModeError as error:
            raise WorkflowMaintenanceError(str(error)) from error
