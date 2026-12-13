"""Committed bilateral proof shared by draft requests and Head migration."""
import json
from sqlalchemy import select
from nicegui_app.persistence.models import ExchangeEventRecord, OperationCommandRecord
from nicegui_app.services.member_exchanges import digest
from nicegui_app.services.member_exchange_validation import committed_member_consents
from nicegui_app.services.workflow_types import WorkflowConflictError


def committed_exchange_consents(workflow, session, request, document):
    bound = session.scalar(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
        ExchangeEventRecord.action == "ACCEPTED_BY_BOUNDS"))
    if bound is None:
        committed_member_consents(session, request, document)
        events = session.scalars(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
            ExchangeEventRecord.action.in_(("SUBMITTED", "ACCEPTED"))))
        for event in events:
            party = "applicant" if event.action == "SUBMITTED" else "recipient"
            expected = [item for item in document.get("oneOffRequested", []) if item["party"] == party]
            if json.loads(event.evidence).get("oneOffConsent", []) != expected:
                raise WorkflowConflictError("Each exact one-off duty requires its receiving member's consent.")
        return
    from nicegui_app.services.member_returns import validate_bound_consent
    validate_bound_consent(workflow, session, request, document)
    submitted = session.scalar(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
        ExchangeEventRecord.action == "SUBMITTED"))
    command = session.get(OperationCommandRecord, bound.command_id)
    result = json.loads(command.result_json) if command and command.status == "committed" else {}
    if (submitted is None or submitted.command_id != bound.command_id or submitted.actor_id != request.applicant_id
            or submitted.actor_basis != "member_consent" or bound.actor_id is not None or bound.actor_basis != "prior_bilateral_bounds"
            or command is None or command.operation_type != "member_exchange_submitted"
            or result.get("id") != request.id or result.get("version") != bound.version
            or result.get("proposalDigest") != digest(document)
            or any(json.loads(event.evidence).get("proposalDigest") != digest(document) for event in (submitted, bound))):
        raise WorkflowConflictError("The prior-bounds acceptance lacks its committed evidence.")
