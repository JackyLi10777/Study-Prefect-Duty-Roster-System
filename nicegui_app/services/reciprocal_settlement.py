"""Automatic deemed responsibility and explicit Head exceptions, never attendance."""
import json
from uuid import uuid4
from sqlalchemy import select
from roster_core.command_identity import normalize_command_id
from roster_core.exchange_time import service_instant
from roster_core.publication import PublicationId, PublicationError
from nicegui_app.persistence.models import (ReciprocalObligationRecord, ReciprocalEventRecord, MemberExchangeRecord,
    OperationCommandRecord)
from nicegui_app.persistence.member_review_policy import request_policy
from nicegui_app.persistence.member_exchanges import assignment, same_assignment
from nicegui_app.persistence.reciprocal import transition
from nicegui_app.services.member_exchange_validation import seat, seat_value
from nicegui_app.services.member_exchanges import reason, utc
from nicegui_app.services.member_reciprocal import MemberReciprocal, verified_first_cover
from nicegui_app.services.member_returns import verified_return
from nicegui_app.services.operation_context import OperationActor, bind_operation_actor
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.persistence.member_authority import head_basis


def live_return(workflow, session, obligation):
    """Recheck historical proof, frozen policy/end and BOTH current linked scopes."""
    value = verified_return(workflow, session, obligation)
    request = session.get(MemberExchangeRecord, value["requestId"])
    policy = request_policy(session, request, json.loads(request.document))
    due = service_instant(value["assignment"], value["timezone"], "serviceEnd")
    if (policy.timezone != value["timezone"] or policy.fulfilment != "AUTO_DEEMED_WITH_HEAD_EXCEPTION"
            or due != obligation.due_at or obligation.return_request_id != request.id):
        raise WorkflowConflictError("The return settlement binding needs recovery review.")
    first = session.get(MemberExchangeRecord, obligation.id)
    verified_first_cover(workflow, session, obligation, first)
    from nicegui_app.services.obligation_ownership import parties, first_cover_assignment
    ownership = parties(session, first)
    if (json.loads(request.document).get("ownershipVersion", 0) != ownership["version"]
            or value["assignment"]["personId"] != ownership["people"][0]):
        raise WorkflowConflictError("The new owner must explicitly reconfirm current return responsibility.")
    scopes = ((first.schedule_id, first_cover_assignment(workflow, session, first)), (value["scheduleId"], value["assignment"]))
    current_version = None
    for schedule, expected in scopes:
        current = workflow._read_publication(session, PublicationId(schedule))
        if not same_assignment(expected, assignment(current, seat(seat_value(expected)))):
            raise WorkflowConflictError("A linked effective arrangement changed; coordinate it before settlement.")
        current_version = current.version
    return {"returnArrangement": value, "effectiveVersion": current_version, "evaluatedEnd": utc(due)}


def decision_value(session, event):
    if event is None:
        return None
    command = session.get(OperationCommandRecord, event.command_id)
    receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
    if event.action == "AUTOMATIC_FULFILMENT":
        valid = (command is not None and command.operation_type == "reciprocal_reconciled" and event.actor_id is None
            and event.actor_basis == "automatic_schedule_presumption"
            and {"id": event.obligation_id, "version": event.version, "status": "FULFILLED"} in receipt.get("outcomes", []))
    else:
        first = session.get(MemberExchangeRecord, event.obligation_id)
        valid = (command is not None and command.operation_type == "reciprocal_head_corrected" and event.actor_id is not None
            and first is not None and event.actor_basis == head_basis(event.actor_id, (first.applicant_id, first.recipient_id), "exception") and event.action == "HEAD_NON_FULFILMENT"
            and receipt.get("id") == event.obligation_id and receipt.get("version") == event.version
            and receipt.get("status") == "UNFULFILLED")
    if not valid:
        raise WorkflowConflictError("The obligation decision lacks its committed provenance.")
    return {"version": event.version, "basis": event.actor_basis, "createdAt": utc(event.created_at),
        "evidence": json.loads(event.evidence)}


def outcome_values(session, obligation):
    last = session.scalar(select(ReciprocalEventRecord).where(ReciprocalEventRecord.obligation_id == obligation.id,
        ReciprocalEventRecord.action == "AUTOMATIC_FULFILMENT").order_by(ReciprocalEventRecord.version.desc()).limit(1))
    exception = session.get(ReciprocalEventRecord, (obligation.id, obligation.exception_version)) if obligation.exception_version else None
    settlement_value, exception_value = decision_value(session, last), decision_value(session, exception)
    if ((obligation.exception_version and exception_value is None) or (obligation.status == "UNFULFILLED" and exception_value is None)
            or (obligation.status == "FULFILLED" and (settlement_value is None or exception_value is not None))):
        raise WorkflowConflictError("The obligation status differs from its decision evidence.")
    return {"settlement": settlement_value, "exception": exception_value, "dueAt": utc(obligation.due_at)}


class ReciprocalSettlement(MemberReciprocal):
    def correct(self, identity, *, expected_version, action, reason_text, confirmed, command_id):
        self.portal._guard()
        command_id = normalize_command_id(command_id)
        if confirmed is not True or action not in {"record_non_fulfilment", "correct_exception"}:
            raise ValueError("Choose and explicitly confirm one Head exception action.")
        explanation = reason(reason_text, required=False)
        def perform(session):
            account, first = self._obligation_request(session, identity, head=True)
            obligation = session.get(ReciprocalObligationRecord, identity)
            if obligation is None or type(expected_version) is not int or obligation.version != expected_version:
                raise WorkflowConflictError("Review the latest obligation before recording a correction.")
            self._obligation_output(session, obligation, first, account, head=True)
            if obligation.status in {"WAIVED", "CANCELLED"}:
                raise WorkflowConflictError("A closed obligation requires its separately governed restoration process.")
            evidence = {"reason": explanation, "previousStatus": obligation.status, "previousVersion": obligation.version}
            if action == "record_non_fulfilment":
                evidence["previousExceptionVersion"] = obligation.exception_version
                obligation.exception_version = obligation.version + 1
                status, event = "UNFULFILLED", "HEAD_NON_FULFILMENT"
            else:
                if not obligation.exception_version:
                    raise WorkflowConflictError("There is no active Head exception to correct.")
                evidence["correctsExceptionVersion"] = obligation.exception_version
                obligation.exception_version = None
                status = "WAITING_RETURN"
                if obligation.return_document:
                    try:
                        live_return(self.workflow, session, obligation)
                    except (ValueError, WorkflowConflictError, PublicationError):
                        status = "NEEDS_COORDINATION"
                    else:
                        status = "RETURN_EFFECTIVE"
                elif obligation.return_request_id:
                    status = "RETURN_PROPOSED"
                event = "HEAD_EXCEPTION_CORRECTED"
            transition(session, obligation, status, event, actor_id=account.id, basis=head_basis(account.id, (first.applicant_id, first.recipient_id), "exception"),
                command_id=command_id, now=self.workflow._now(), evidence=evidence)
            return {"id": obligation.id, "version": obligation.version, "status": status}
        return self.portal._observed_command("reciprocal_head_corrected", command_id,
            {"id": identity, "expectedVersion": expected_version, "action": action, "reason": explanation, "confirmed": confirmed},
            perform, study_head=True, authorize_before_claim=lambda session: self._obligation_request(session, identity, head=True))


def _due(now):
    return (ReciprocalObligationRecord.status == "RETURN_EFFECTIVE") & (ReciprocalObligationRecord.due_at <= now) & ReciprocalObligationRecord.exception_version.is_(None)


def reconcile_reciprocal(workflow):
    """Bounded restart-safe batch, serialized with Head/publication commands."""
    if workflow.sessions is None:
        return {"processed": 0}
    with workflow._session() as session:
        if session.scalar(select(ReciprocalObligationRecord.id).where(_due(workflow._now())).limit(1)) is None:
            return {"processed": 0}
    command_id = "reciprocal-reconcile:"+uuid4().hex
    actor = OperationActor("collaboration_automation", "reciprocal-reconciler", "internal", command_id)
    with bind_operation_actor(actor), workflow.maintenance.serialized_operation():
        with workflow._session() as session:
            workflow._begin_serialized_write(session)
            now = workflow._now()
            obligations = session.scalars(select(ReciprocalObligationRecord).where(_due(now)).order_by(
                ReciprocalObligationRecord.due_at, ReciprocalObligationRecord.id).limit(20)).all()
            if not obligations:
                return {"processed": 0}
            workflow._assert_business_write_admitted("reciprocal_reconciled")
            command, _ = workflow._claim_operation_command(session, operation_type="reciprocal_reconciled", command_id=command_id,
                payload={"obligations": [[item.id, item.version] for item in obligations]})
            outcomes, settled = [], 0
            for obligation in obligations:
                try:
                    evidence = live_return(workflow, session, obligation)
                except (ValueError, WorkflowConflictError, PublicationError):
                    status, action, basis = "NEEDS_COORDINATION", "SETTLEMENT_RECHECK_FAILED", "live_revalidation"
                    evidence = {"cause": "linked_publication_or_evidence_changed"}
                else:
                    status, action, basis = "FULFILLED", "AUTOMATIC_FULFILMENT", "automatic_schedule_presumption"
                    settled += 1
                transition(session, obligation, status, action, actor_id=None, basis=basis, command_id=command_id,
                    now=now, evidence={**evidence, "processedAt": utc(now)})
                outcomes.append({"id": obligation.id, "version": obligation.version, "status": status})
            receipt = {"processed": len(obligations), "settled": settled, "outcomes": outcomes}
            workflow._audit(session, "reciprocal_reconciled", None, {"processed": len(obligations), "settled": settled})
            workflow._commit_operation_command(session, record=command, result=receipt, roster_week_id=None)
            session.commit()
        try:
            disposition = workflow._settle_command_backup(command_id)
            backup = disposition.status
        except Exception:
            if workflow._command_backup_fields(command_id).get("backupPolicyVersion") == 2:
                raise
            backup = "pending"
        return {**receipt, "commandId": command_id, **workflow._command_backup_fields(command_id, backup)}
