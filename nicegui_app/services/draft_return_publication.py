"""Operator publication composes approved returns in the existing single transaction."""
import hashlib
import json

from sqlalchemy import delete, select
from roster_core.publication import DraftReturnTransfer, DraftSource
from nicegui_app.persistence.member_exchanges import ACTIVE, event, reservation_key
from nicegui_app.persistence.models import BackupObligationRecord, DraftExchangeReservationRecord, ExchangeEventRecord, MemberExchangeRecord
from nicegui_app.services.member_draft_returns import live_draft_return
from nicegui_app.services.member_exchanges import digest
from nicegui_app.services.member_returns import record_effective_return
from nicegui_app.services.member_availability_coordination import publication_receipts
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.member_exchange_timing import pending_transition


class DraftReturnBoundaryConflict(WorkflowConflictError):
    """Publication must roll back before the independently durable routing command."""
    def __init__(self, draft_id, code):
        self.draft_id, self.code = draft_id, code
        super().__init__("Draft return timing changed; refresh the required review before publication (" + code + ").")


def preflight(workflow, draft_id):
    from nicegui_app.services.member_exchange_jobs import reconcile_exchanges
    from nicegui_app.services.operation_context import (
        bind_operation_actor, current_operation_actor, head_roster_scope, independent_roster_automation,
    )
    scope = head_roster_scope(workflow)
    check_caller = None
    if scope is not None:
        caller = current_operation_actor()

        def check_caller(session):
            # Recheck the originating Head and draft in the reconciler's transaction.
            # Its own automation identity resumes before it changes any record.
            with bind_operation_actor(caller):
                scope[1](session)
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        if check_caller is not None:
            check_caller(session)
        # A second review may have nothing left to route. Keep showing the
        # committed command for this draft until its own backup is repaired.
        pending = session.scalar(select(BackupObligationRecord.command_id)
            .join(ExchangeEventRecord, ExchangeEventRecord.command_id == BackupObligationRecord.command_id)
            .join(MemberExchangeRecord, MemberExchangeRecord.id == ExchangeEventRecord.request_id)
            .where(MemberExchangeRecord.draft_id == draft_id,
                   BackupObligationRecord.operation_type == "exchange_requests_reconciled",
                   BackupObligationRecord.status != "completed")
            .order_by(BackupObligationRecord.id).limit(1))
        if pending is not None:
            return {"processed": 0, "commandId": pending, "backupStatus": "pending"}
    # This existing bounded automation has its own actor and never grants a
    # Head the power to consent, approve or run arbitrary exchange commands.
    with independent_roster_automation():
        return reconcile_exchanges(workflow, draft_id=draft_id, check_caller=check_caller)


def republish_preflight(workflow, identity):
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        draft_id = workflow._read_publication(session, identity).source.identity
    return preflight(workflow, draft_id)


def selections(values):
    if type(values) not in (tuple, list) or len(values) > 20:
        raise ValueError("Select up to 20 exact approved draft-return requests.")
    result = []
    for item in values:
        if (type(item) is not dict or set(item) != {"id", "version", "proposalDigest"}
                or type(item["id"]) is not str or type(item["version"]) is not int or item["version"] < 1
                or type(item["proposalDigest"]) is not str or item["id"] in {v["id"] for v in result}):
            raise ValueError("Each selected return must bind its reviewed request version and proposal.")
        result.append(dict(item))
    return sorted(result, key=lambda item: item["id"])


def prepare(workflow, session, source, selected, *, people=None):
    requests = session.scalars(select(MemberExchangeRecord).where(MemberExchangeRecord.draft_id == source.schedule_id,
        MemberExchangeRecord.status.in_(ACTIVE)).order_by(MemberExchangeRecord.id)).all()
    if {item["id"] for item in selected} != {request.id for request in requests}:
        raise WorkflowConflictError("Review all pending return requests before publishing this draft; none can be silently ignored.")
    prepared = []
    from nicegui_app.services.member_exchange_validation import seat, seat_value, check_reviewed_exceptions
    for request, choice in zip(requests, selected):
        document = json.loads(request.document)
        if (request.status != "AWAITING_PUBLICATION" or request.version != choice["version"]
                or digest(document) != choice["proposalDigest"]):
            raise WorkflowConflictError("The selected return is unapproved or changed; obtain the required consent/review first.")
        _, current, policy, timing = live_draft_return(workflow, session, request, document)
        if current.version != source.version:
            raise WorkflowConflictError("The draft version changed.")
        if document["oneOffRequested"]:
            if people is None:  # Review-only path. Publication passes the inputs from its own transaction.
                people, _, _ = workflow._publication_inputs(session, source.draft)
            check_reviewed_exceptions(document, people, session=session, request_id=request.id)
        transition = pending_transition(session, request, document, policy, timing)
        if timing["closed"] or transition:
            raise DraftReturnBoundaryConflict(source.schedule_id, "FINAL_CUTOFF" if timing["closed"] else transition)
        claim = session.get(DraftExchangeReservationRecord, reservation_key(request, document["before"][0]))
        if claim is None or claim.request_id != request.id:
            raise WorkflowConflictError("The selected draft reservation changed.")
        evidence = DraftReturnTransfer(DraftSource(request.draft_id, document["draftVersion"], document["draftDigest"]),
            request.id, request.version, digest(document), document["obligationId"], seat(seat_value(document["before"][0])),
            document["before"][0]["personId"], document["after"][0]["personId"], bool(document["oneOffRequested"]))
        prepared.append((request, document, policy, evidence))
    return tuple(prepared)


def child_command(parent, request_id):
    return "draft-return:" + hashlib.sha256((parent+"\0"+request_id).encode()).hexdigest()[:40]


def record_applications(workflow, session, prepared, value):
    for request, document, policy, evidence in prepared:
        command_id = child_command(value.command_id, request.id)
        record, replay = workflow._claim_operation_command(session, operation_type="member_exchange_action", command_id=command_id,
            payload={"parentPublicationCommand": value.command_id, "id": request.id,
                "version": evidence.request_version, "proposalDigest": evidence.proposal_digest})
        if replay is not None:
            raise WorkflowConflictError("The draft application already has a result without this publication.")
        request.status, request.version = "APPLIED", evidence.request_version+1
        request.updated_at, request.needs_recheck = workflow._now(), False
        session.execute(delete(DraftExchangeReservationRecord).where(DraftExchangeReservationRecord.request_id == request.id))
        event(session, request, "APPLIED", membership_date=member_business_time(session).membership_date, actor_id=None, basis="operator_publication", command_id=command_id, now=workflow._now(),
            evidence={"proposalDigest": evidence.proposal_digest, "application": "APPLIED",
                "publicationVersion": value.version, "parentPublicationCommand": value.command_id})
        record_effective_return(workflow, session, request, value, actor_id=None, command_id=command_id, now=workflow._now(), policy=policy)
        receipt = {"id": request.id, "version": request.version, "status": request.status,
            "proposalDigest": evidence.proposal_digest, "obligationId": evidence.obligation_id,
            "publications": publication_receipts(((None, value),)), "parentPublicationCommand": value.command_id}
        workflow._commit_operation_command(session, record=record, result=receipt, roster_week_id=None)
        workflow._audit(session, "member_exchange_action", None, {"parentPublicationCommand": value.command_id, "requestId": request.id})


def backup_children(value):
    return [child_command(value.command_id, item.request_id) for item in value.draft_returns]
