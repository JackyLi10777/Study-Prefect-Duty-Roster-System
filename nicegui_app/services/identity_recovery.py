"""Preserve the live security frontier when restoring older business data.

The existing maintenance fence supplies exclusivity. Missing person/command
provenance is a review blocker; restore must never reconstruct an identity by name.
"""
import json
from sqlalchemy import select, text
from nicegui_app.services.effective_availability import SCHEDULING_CHANGE
from nicegui_app.persistence.backup_policy import validate_backup_frontier
from nicegui_app.persistence.models import (MemberAccountRecord, LoginIdentityRecord, GlobalGrantRecord,
    IdentitySecurityEventRecord, PersonNoticeRecord, OperationCommandRecord, PersonRecord, AuditEventRecord,
    PersonCorrectionRecord, PersonMergeRecord, LoginTransferRecord, MemberEmailRecord,
    TeacherReaderRecord, TeacherReaderRevisionRecord, BackupObligationRecord, TeamMembershipRecord)
from nicegui_app.services.workflow_types import WorkflowError
from nicegui_app.persistence.notification_delivery_models import NotificationOutboxRecord, NotificationAttemptRecord

SECURITY_MODELS = (MemberEmailRecord, MemberAccountRecord, LoginIdentityRecord, LoginTransferRecord, GlobalGrantRecord,
                   IdentitySecurityEventRecord, PersonCorrectionRecord, PersonMergeRecord,
                   TeacherReaderRecord, TeacherReaderRevisionRecord)


def _validate_readers(session):
    from nicegui_app.persistence.teacher_readers import validate_reader_history
    try:
        validate_reader_history(lambda statement: session.execute(text(statement)))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as error:
        raise WorkflowError('Reader authority history needs recovery review.') from error


def _data(model, record):
    return {column.name: getattr(record, column.name) for column in model.__table__.columns}


def _key(model, row):
    return tuple(row[column.name] for column in model.__table__.primary_key)


def _backup_frontier_contract(commands, obligations):
    """Keep the current security command's own frozen policy and obligation."""
    try:
        return validate_backup_frontier(commands, obligations)
    except ValueError as error:
        raise WorkflowError(str(error)) from error


def _head_terms(session, accounts, day):
    # Current account rows are carried forward separately. Compare against those
    # same accounts before restoring any older term that could revive authority.
    people = {row["prefect_id"] for row in accounts if row["authority"] == "head" and row["account_kind"] == "member"}
    if not people:
        return []
    member = TeamMembershipRecord
    return [tuple(row) for row in session.execute(select(member.person_id, member.membership_id,
        member.starts_on, member.ends_before).where(member.person_id.in_(people),
        member.team_id == "study_prefects", member.active.is_(True), member.role_code == "head",
        member.ends_before > day).order_by(member.membership_id))]


def capture_security(session):
    _validate_readers(session)
    from nicegui_app.services.notification_delivery_recovery import capture_delivery_policy
    snapshot = {"delivery_policy": capture_delivery_policy(session)}
    # A restore cannot unsend mail. Carry the irreversible intent and result
    # together with the existing security frontier, even for an older roster.
    commands = set(session.scalars(select(OperationCommandRecord.command_id).where(
        OperationCommandRecord.operation_type.in_(('roster_mail_intent', 'roster_mail_result', SCHEDULING_CHANGE)))))
    # Keep the original Head authority and the pause/resume receipt together.
    approvals = [_data(AuditEventRecord, row) for row in session.scalars(select(AuditEventRecord).where(
        AuditEventRecord.event_type == SCHEDULING_CHANGE).order_by(AuditEventRecord.id))]
    if approvals:
        snapshot["scheduling_audits"] = approvals
    for model in SECURITY_MODELS:
        rows = [{column.name: getattr(record, column.name) for column in model.__table__.columns}
                for record in session.scalars(select(model)).all()]
        snapshot[model.__tablename__] = rows
        commands.update(row["command_id"] for row in rows)
    from nicegui_app.services.member_authorization import member_business_time
    clock = member_business_time(session)
    snapshot["head_day"] = clock.membership_date
    snapshot["head_utc"] = clock.utc_now
    snapshot["head_terms"] = _head_terms(session, snapshot["member_accounts"], snapshot["head_day"])
    snapshot["commands"] = [{column.name: getattr(record, column.name) for column in OperationCommandRecord.__table__.columns}
        for record in session.scalars(select(OperationCommandRecord).where(OperationCommandRecord.command_id.in_(commands)))]
    if len(snapshot["commands"]) != len(commands) or any(row["status"] != "committed" for row in snapshot["commands"]):
        raise WorkflowError("Current security command evidence is incomplete; recovery review is required.")
    protected_commands = {row['command_id']: row for row in snapshot['commands']}
    protected_commands.update({row['command_id']: row for row in snapshot['delivery_policy']['commands']})
    snapshot['command_backups'] = [_data(BackupObligationRecord, row) for row in session.scalars(
        select(BackupObligationRecord).where(BackupObligationRecord.command_id.in_(protected_commands)))]
    _backup_frontier_contract(list(protected_commands.values()), snapshot['command_backups'])
    # Only security-linked notices follow the security frontier. A newer source
    # intake or roster notice must not resurrect a business event being restored.
    snapshot["security_notices"] = [_data(PersonNoticeRecord, row) for row in session.scalars(
        select(PersonNoticeRecord).where(PersonNoticeRecord.command_id.in_(commands)))]
    snapshot["delivery"] = [_data(NotificationOutboxRecord, row) for row in session.scalars(select(NotificationOutboxRecord))]
    snapshot["delivery_attempts"] = [_data(NotificationAttemptRecord, row) for row in session.scalars(select(NotificationAttemptRecord))]
    from nicegui_app.services.notification_delivery_recovery import freeze_smtp_restore
    freeze_smtp_restore(snapshot["delivery"], snapshot["delivery_attempts"], session.info["member_utc_clock"]())
    return snapshot


def _preserve_scheduling(session, snapshot):
    """Restore only this membership's Head instructions, never re-run the action."""
    commands = {row["command_id"]: row for row in snapshot["commands"] if row["operation_type"] == SCHEDULING_CHANGE}
    previous = set(session.scalars(select(OperationCommandRecord.command_id).where(
        OperationCommandRecord.operation_type == SCHEDULING_CHANGE)))
    audits = snapshot.get("scheduling_audits", ())
    by_command = {row["command_id"]: row for row in audits}
    if not previous <= commands.keys() or commands.keys() != by_command.keys() or len(audits) != len(commands):
        raise WorkflowError("Scheduling instructions differ from their Head approvals. Review the backup.")
    for row in session.scalars(select(AuditEventRecord).where(AuditEventRecord.event_type == SCHEDULING_CHANGE)):
        if _data(AuditEventRecord, row) != by_command.get(row.command_id):
            raise WorkflowError("The backup has conflicting scheduling approvals.")

    changed = set()
    for command, audit in by_command.items():
        result = json.loads(commands[command]["result_json"])
        authority = json.loads(audit["metadata_json"])["headAuthority"]
        member = session.get(TeamMembershipRecord, result["scheduling"]["membershipId"])
        if (member is None or member.person_id != result["personId"] or member.team_id != authority["teamId"]
                or member.year_start != authority["yearStart"]):
            raise WorkflowError("Review the school-year membership before restoring scheduling instructions.")
        existing = session.get(AuditEventRecord, audit["id"])
        if existing is None:
            session.add(AuditEventRecord(**audit))
        elif _data(AuditEventRecord, existing) != audit:
            raise WorkflowError("The backup has a conflicting scheduling audit entry.")
        if command not in previous:
            changed.add(member.person_id)
    if changed:
        from nicegui_app.persistence.member_exchanges import mark_recheck_people
        mark_recheck_people(session, changed)


def preserve_security(session, snapshot):
    if snapshot is None or "delivery_policy" not in snapshot or 'command_backups' not in snapshot:
        raise WorkflowError("Current security/exclusion authority is missing; restore remains closed.")
    from nicegui_app.persistence.notification_smtp_state import validate_smtp_rows
    try:
        validate_smtp_rows(snapshot["delivery"], snapshot["delivery_attempts"])
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise WorkflowError("Current SMTP frontier is incomplete; restore remains closed.") from error
    protected_commands = {row['command_id']: row for row in snapshot['commands']}
    protected_commands.update({row['command_id']: row for row in snapshot['delivery_policy']['commands']})
    obligations = _backup_frontier_contract(list(protected_commands.values()), snapshot['command_backups'])
    if any(model.__tablename__ not in snapshot for model in (TeacherReaderRecord, TeacherReaderRevisionRecord)):
        raise WorkflowError('Current reader authority frontier is missing.')
    person_ids = set(session.scalars(select(PersonRecord.id)))
    if any(row["prefect_id"] not in person_ids for row in snapshot["member_accounts"] + snapshot["member_emails"]):
        raise WorkflowError("The backup predates a current account's person. Resolve identity recovery before restoring.")
    if any(row['person_id'] not in person_ids for row in snapshot['teacher_reader_current']):
        raise WorkflowError('The backup predates a prepared reader person; recovery review is required.')
    if "head_utc" not in snapshot or "head_day" not in snapshot or snapshot.get("head_terms") != _head_terms(
            session, snapshot["member_accounts"], snapshot["head_day"]):
        raise WorkflowError("The backup changes Head appointments. Review the handover before restoring.")
    for model in SECURITY_MODELS:
        live = {_key(model, row): row for row in snapshot[model.__tablename__]}
        if model in {PersonCorrectionRecord, PersonMergeRecord}:
            restored = {_key(model, {column.name: getattr(row, column.name) for column in model.__table__.columns}): row
                        for row in session.scalars(select(model))}
            for key, current in live.items():
                row = restored.get(key)
                if row is None or any(getattr(row, column.name) != current[column.name] for column in model.__table__.columns):
                    raise WorkflowError("The backup predates or conflicts with an identity correction; recovery review is required.")
        for previous in session.scalars(select(model)).all():
            data = {column.name: getattr(previous, column.name) for column in model.__table__.columns}
            current = live.get(_key(model, data))
            if current is None or data.get("version", 0) > current.get("version", 0):
                raise WorkflowError("Security history diverges from this backup; recovery review is required.")
            if "version" in data and data["version"] == current["version"] and data != current:
                raise WorkflowError("Equal security versions disagree; recovery review is required.")
            if model in {IdentitySecurityEventRecord, PersonCorrectionRecord, TeacherReaderRevisionRecord} and data != current:
                raise WorkflowError("Immutable security evidence disagrees; recovery review is required.")
    _preserve_scheduling(session, snapshot)
    for row in snapshot["commands"]:
        existing = session.get(OperationCommandRecord, row["command_id"])
        if existing is not None and (existing.operation_type != row['operation_type'] or existing.status != row['status'] or
                                    existing.request_fingerprint != row["request_fingerprint"] or
                                    existing.result_json != row["result_json"] or
                                    existing.backup_policy_version != row["backup_policy_version"]):
            raise WorkflowError("Security command history conflicts with the backup.")
        session.merge(OperationCommandRecord(**row))
    session.flush()
    for model in SECURITY_MODELS:
        for row in snapshot[model.__tablename__]:
            session.merge(model(**row))
        session.flush()
    # Live accounts and login states have now been merged into the isolated candidate.
    from nicegui_app.services.member_authorization import collaboration_policy
    from nicegui_app.services.member_directory_guard import preserve_head_timezone
    preserve_head_timezone(session, snapshot["head_utc"], snapshot["head_day"], collaboration_policy(session)[1].timezone)
    for row in snapshot["security_notices"]:
        existing = session.get(PersonNoticeRecord, (row["event_id"], row["person_id"]))
        presentation = {'read_at', 'archived_at', 'state_version'}
        if existing is not None and any(getattr(existing, key) != value for key, value in row.items() if key not in presentation):
            raise WorkflowError("Security notification evidence differs from the backup.")
        # Security facts are monotonic; inbox personalization is restored with
        # its exact command/history snapshot. Never copy half of a later state
        # command that may also select ordinary, now-restored business notices.
        if existing is None:
            session.add(PersonNoticeRecord(**{**row, 'read_at': None, 'archived_at': None, 'state_version': 0}))
    session.flush()
    security_commands = {row["command_id"] for row in snapshot["commands"]}
    preserved = set()
    for row in snapshot["delivery"]:
        existing = session.get(NotificationOutboxRecord, row["id"])
        if existing is None and row["command_id"] not in security_commands:
            if row["channel"] == "smtp" and (row["status"] in ("accepted", "unknown", "rejected") or row["attempts"]):
                raise WorkflowError("The backup predates an attempted SMTP event; do not forget its external-result frontier.")
            continue  # Restoring business facts does not recreate a newer event.
        if existing is not None and (any(getattr(existing, field) != row[field] for field in ("command_id", "person_id", "channel", "payload", "creation_policy"))
                or existing.attempts > row["attempts"] or existing.status == "accepted" and row["status"] != "accepted"):
            raise WorkflowError("Notification delivery history diverges; recovery review is required.")
        if (existing is not None and row["channel"] == "smtp" and existing.status in ("accepted", "unknown", "rejected")
                and existing.status != row["status"]):
            raise WorkflowError("A protected SMTP result would be downgraded or contradicted.")
        session.merge(NotificationOutboxRecord(**row))
        preserved.add(row["id"])
    session.flush()
    for row in snapshot["delivery_attempts"]:
        if row["outbox_id"] in preserved:
            owner = session.get(NotificationOutboxRecord, row["outbox_id"])
            previous = session.get(NotificationAttemptRecord, (row["outbox_id"],row["attempt"]))
            if owner.channel == "smtp" and previous is not None:
                from nicegui_app.services.notification_delivery_recovery import smtp_attempt_prefix
                if not smtp_attempt_prefix(_data(NotificationAttemptRecord,previous), row):
                    raise WorkflowError("SMTP attempt evidence diverges from the current result frontier.")
            session.merge(NotificationAttemptRecord(**row))
    session.flush()
    from nicegui_app.services.notification_delivery_recovery import preserve_delivery_policy
    preserve_delivery_policy(session, snapshot["delivery_policy"])
    # Security/exclusion facts survive business restore. Their genuine v1
    # obligations must survive with them; v2 never receives a synthetic one.
    # The surrogate obligation PK is not a business identity and may collide
    # with a restored business row. Reconcile by the unique command identity.
    for command, row in obligations.items():
        existing = session.scalar(select(BackupObligationRecord).where(BackupObligationRecord.command_id == command))
        if existing is not None and existing.operation_type != row['operation_type']:
            raise WorkflowError('Restored security obligation belongs to another operation.')
        payload = {key: value for key, value in row.items() if key != 'id'}
        if existing is None:
            session.add(BackupObligationRecord(**payload))
        else:
            for key, value in payload.items(): setattr(existing, key, value)
    session.flush()
    from nicegui_app.persistence.backup_policy import backup_policy_is_valid
    if not backup_policy_is_valid(session.connection().connection.driver_connection):
        raise WorkflowError('Restored command backup policies do not reconcile with current authority.')
    from nicegui_app.persistence.notification_state import validate_history
    _validate_readers(session)
    try:
        validate_history(lambda statement: session.execute(text(statement)))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as error:
        raise WorkflowError('Restored personal notification evidence needs recovery review.') from error
