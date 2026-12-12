"""Delivery policy frontier used only within the existing restore maintenance fence."""
from sqlalchemy import select, text
import json
from nicegui_app.persistence.models import OperationCommandRecord, AuditEventRecord
from nicegui_app.persistence.notification_delivery_models import (
    NotificationOutboxRecord, NotificationAttemptRecord, NotificationDeliveryPolicyRecord, NotificationDeliveryPolicyHistoryRecord)
from nicegui_app.persistence.notification_delivery_exclusions import validate_history
from nicegui_app.services.workflow_types import WorkflowError
from roster_core.notification_delivery_policy import OPERATION, POLICY_AUDIT, decode


def hold_smtp_claims(session, now, *, expired_only=False):
    """Caller owns the serialized fence; no resend or business command replay."""
    statement = select(NotificationOutboxRecord).where(
        NotificationOutboxRecord.channel == "smtp", NotificationOutboxRecord.status == "leased")
    if expired_only:
        statement = statement.where(NotificationOutboxRecord.lease_until <= now)
    held = []
    for row in session.scalars(statement):
        attempt = session.get(NotificationAttemptRecord, (row.id,row.attempts))
        if attempt is None:
            raise WorkflowError("SMTP claim has no attempt; recovery remains closed.")
        evidence = decode(attempt.receipt)
        evidence["failureCode"] = "smtp_expired_claim_unknown" if expired_only else "smtp_startup_claim_unknown"
        row.status, row.lease_id, row.lease_until = "unknown", None, None
        attempt.outcome, attempt.finished_at = "unknown", now
        attempt.receipt = json.dumps(evidence, sort_keys=True)
        held.append(row.id)
    session.flush()
    return held


def reconcile_smtp_startup(workflow):
    # Any live sender holds this same serialized fence through final settlement.
    # Once acquired, a remaining lease is abandoned, even before its old expiry.
    with workflow.maintenance.serialized_operation(), workflow._session() as session:
        workflow._begin_serialized_write(session)
        _validate(session)
        hold_smtp_claims(session, workflow._now())
        _validate(session)
        session.commit()


def freeze_smtp_restore(rows, attempts, now):
    """Normalize detached restore evidence; never change live source rows here."""
    from nicegui_app.persistence.notification_smtp_state import validate_smtp_rows
    validate_smtp_rows(rows, attempts)
    claims = {row["id"]:row for row in rows if row["channel"] == "smtp" and row["status"] == "leased"}
    for attempt in attempts:
        row = claims.get(attempt["outbox_id"])
        if row is not None and attempt["attempt"] == row["attempts"]:
            evidence = decode(attempt["receipt"])
            evidence["failureCode"] = "smtp_restore_result_unknown"
            attempt["outcome"], attempt["finished_at"] = "unknown", now
            attempt["receipt"] = json.dumps(evidence, sort_keys=True)
            row["status"], row["lease_id"], row["lease_until"] = "unknown", None, None
    validate_smtp_rows(rows, attempts)


def smtp_attempt_prefix(previous, current):
    """A restored open attempt may precede later settlement, never replace it."""
    for name in ("outbox_id", "attempt", "started_at"):
        if previous[name] != current[name]:
            return False
    if previous["outcome"] != "leased" and (previous["outcome"] != current["outcome"]
            or previous["finished_at"] != current["finished_at"]):
        return False
    if previous["outcome"] == "leased" and previous["finished_at"] is not None:
        return False
    left, right = decode(previous["receipt"]), decode(current["receipt"])
    return type(left) is dict and type(right) is dict and all(right.get(key) == value for key,value in left.items())


def _data(model, row):
    return {column.name:getattr(row,column.name) for column in model.__table__.columns}


def _validate(session):
    session.flush()
    try:
        validate_history(lambda statement:session.execute(text(statement)))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as error:
        raise WorkflowError("Delivery exclusion frontier is not trustworthy; restore remains closed.") from error


def capture_delivery_policy(session):
    _validate(session)
    return {"schema":"service-weave.delivery-frontier/1",
        "policy":[_data(NotificationDeliveryPolicyRecord,row) for row in session.scalars(select(NotificationDeliveryPolicyRecord).order_by(NotificationDeliveryPolicyRecord.outbox_id))],
        "history":[_data(NotificationDeliveryPolicyHistoryRecord,row) for row in session.scalars(select(NotificationDeliveryPolicyHistoryRecord).order_by(NotificationDeliveryPolicyHistoryRecord.outbox_id,NotificationDeliveryPolicyHistoryRecord.sequence))],
        "commands":[_data(OperationCommandRecord,row) for row in session.scalars(select(OperationCommandRecord).where(
            OperationCommandRecord.operation_type == OPERATION,OperationCommandRecord.status == "committed").order_by(OperationCommandRecord.command_id))],
        "audits":[_data(AuditEventRecord,row) for row in session.scalars(select(AuditEventRecord).where(
            AuditEventRecord.event_type.in_((OPERATION,POLICY_AUDIT))).order_by(AuditEventRecord.id))]}


def preserve_delivery_policy(session, snapshot):
    if (type(snapshot) is not dict or set(snapshot) != {"schema","policy","history","commands","audits"}
            or snapshot["schema"] != "service-weave.delivery-frontier/1"):
        raise WorkflowError("The current exclusion frontier is missing; restore remains closed.")
    # The original candidate was verified before any security/delivery overlay.
    # Now exact prefix comparison rejects stronger/divergent target history.
    policies = {row["outbox_id"]:row for row in snapshot["policy"]}
    history = {(row["outbox_id"],row["sequence"]):row for row in snapshot["history"]}
    if len(policies) != len(snapshot["policy"]) or len(history) != len(snapshot["history"]):
        raise WorkflowError("Duplicate exclusion frontier rows.")
    present = set(session.scalars(select(NotificationOutboxRecord.id)))
    if any(row["excluded"] and identity not in present for identity,row in policies.items()):
        raise WorkflowError("The backup predates an excluded business event; restore needs review, not event reconstruction.")
    for previous in session.scalars(select(NotificationDeliveryPolicyHistoryRecord)):
        if history.get((previous.outbox_id,previous.sequence)) != _data(NotificationDeliveryPolicyHistoryRecord,previous):
            raise WorkflowError("Delivery exclusion history diverges from the current frontier.")
    for previous in session.scalars(select(NotificationDeliveryPolicyRecord)):
        live = policies.get(previous.outbox_id)
        if live is None or previous.sequence > live["sequence"] or previous.excluded and not live["excluded"]:
            raise WorkflowError("Delivery exclusion pointer would move backwards.")
    for row in snapshot["commands"]:
        existing = session.get(OperationCommandRecord,row["command_id"])
        if existing is not None and any(getattr(existing,key) != row[key] for key in ("operation_type","request_fingerprint","status","result_json","backup_policy_version")):
            raise WorkflowError("Exclusion command conflicts with restored history.")
        session.merge(OperationCommandRecord(**row))
    session.flush()
    allowed_audits = []
    for row in snapshot["audits"]:
        if row["event_type"] == POLICY_AUDIT and decode(row["metadata_json"])["outboxId"] not in present:
            continue  # A missing nonexcluded business event is not resurrected.
        existing = session.get(AuditEventRecord,row["id"])
        if existing is not None and _data(AuditEventRecord,existing) != row:
            raise WorkflowError("Exclusion audit identity conflicts with the backup.")
        allowed_audits.append(row)
    allowed = {row["id"] for row in allowed_audits}
    for previous in session.scalars(select(AuditEventRecord).where(AuditEventRecord.event_type.in_((OPERATION,POLICY_AUDIT)))):
        if previous.id not in allowed:
            raise WorkflowError("Target has untrusted exclusion audit evidence.")
    for row in allowed_audits:
        session.merge(AuditEventRecord(**row))
    for row in snapshot["history"]:
        if row["outbox_id"] in present:
            session.merge(NotificationDeliveryPolicyHistoryRecord(**row))
    session.flush()
    for row in snapshot["policy"]:
        if row["outbox_id"] in present:
            session.merge(NotificationDeliveryPolicyRecord(**row))
    _validate(session)
