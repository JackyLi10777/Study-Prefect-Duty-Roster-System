"""Fresh bilateral binding to an existing duty; never a no-op publication."""
import json
from dataclasses import replace
from sqlalchemy import select
from roster_core.command_identity import normalize_command_id
from roster_core.dated_draft import edit_draft
from roster_core.exchange_time import window, service_instant
from roster_core.publication import PublicationId, encode_publication
from nicegui_app.persistence.member_exchanges import assignment, same_assignment, encoded, receiving_scopes
from nicegui_app.persistence.models import (ReciprocalObligationRecord, MemberExchangeRecord, MemberAccountRecord,
    ReciprocalEventRecord, OperationCommandRecord, ExchangeEventRecord)
from nicegui_app.persistence.reciprocal import transition
from nicegui_app.services.member_exchanges import digest, reason, utc
from nicegui_app.services.member_exchange_validation import active_party, regular_publication, seat, seat_value
from nicegui_app.services.member_reciprocal import MemberReciprocal
from nicegui_app.services.member_returns import return_disposition, terms_of
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.obligation_ownership import parties, require_proposal_parties, first_cover_assignment


def current_responsibility(workflow, session, obligation, *, previous=None):
    disposition = return_disposition(workflow, session, obligation, value=previous)
    value = disposition["currentResponsibility"]
    if disposition.get("blockers"):
        raise WorkflowConflictError("Multiple current duties need explicit responsibility attribution; no return was selected automatically.")
    if value is None:
        raise WorkflowConflictError("The previous provider has no duty on that date; propose a real replacement instead.")
    current = regular_publication(workflow, session, value["scheduleId"])
    return disposition["previousReturn"], current, value["assignment"]


def validate_confirmation(workflow, session, request, document, current):
    obligation = session.get(ReciprocalObligationRecord, document.get("obligationId"))
    first = session.get(MemberExchangeRecord, obligation.id) if obligation else None
    if (first is None or obligation.status not in {"RETURN_PROPOSED", "UNFULFILLED"}
            or obligation.return_request_id != request.id or obligation.version != document["pendingObligationVersion"]
            or document["originDigest"] != digest(json.loads(first.document))):
        raise WorkflowConflictError("The obligation changed; review the existing return again.")
    require_proposal_parties(session, first, request, document)
    previous, owning, actual = current_responsibility(workflow, session, obligation)
    if (previous != document["supersedesReturn"] or owning.identity != current.identity
            or not same_assignment(document["before"][0], actual)
            or document["returnTerms"] != json.loads(first.document)["returnTerms"]):
        raise WorkflowConflictError("The reviewed return responsibility or original terms changed.")
    first_publication = workflow._read_publication(session, PublicationId(first.schedule_id))
    original = first_cover_assignment(workflow, session, first)
    if not same_assignment(original, assignment(first_publication, seat(seat_value(original)))):
        raise WorkflowConflictError("The first cover changed; coordinate its source before confirming a return.")
    from nicegui_app.services.member_exchange_validation import committed_member_consents
    committed_member_consents(session, request, document)


def validate_existing_duty(workflow, session, current):
    from nicegui_app.services.ordinary_history import ordinary_history_arguments
    # Reuse core final-state validation without manufacturing a changed version.
    # Existing published retention/weekday consent remains scoped to its duty.
    people, leaves, occupied = workflow._publication_inputs(session, current.plan, exclude=current.identity)
    from roster_core.publication import continuing_questionnaire_people
    people = continuing_questionnaire_people(current, {}, people)
    from nicegui_app.persistence.member_retention import current_retentions
    plan = replace(current.plan, retained_weekdays=current_retentions(session, current))
    edit_draft(plan, {}, people=people, leaves=leaves, occupied=occupied,
        **ordinary_history_arguments(plan, workflow._current_publications(session), exclude=current.identity, session=session))


def record_confirmation(session, request, current, *, actor_id, command_id, now, policy):
    document = json.loads(request.document)
    obligation = session.get(ReciprocalObligationRecord, document["obligationId"])
    value = {"requestId": request.id, "scheduleId": current.identity.value, "version": current.version,
        "assignment": assignment(current, seat(seat_value(document["before"][0]))), "timezone": policy.timezone,
        "commandId": command_id, "proposalDigest": digest(document), "basis": "reconfirmed_existing_duty"}
    obligation.return_document = encoded(value)
    obligation.due_at = service_instant(value["assignment"], value["timezone"], "serviceEnd")
    transition(session, obligation, "UNFULFILLED" if obligation.exception_version else "RETURN_EFFECTIVE", "RETURN_RECONFIRMED",
        actor_id=actor_id, basis="bilateral_existing_duty", command_id=command_id, now=now, evidence=value)
    return {"obligationId": obligation.id, "confirmedPublication": {"scheduleId": current.identity.value, "version": current.version}}


def verified_confirmation(workflow, session, obligation, value):
    from nicegui_app.services.member_exchange_validation import committed_member_consents
    from nicegui_app.persistence.member_authority import head_basis
    request = session.get(MemberExchangeRecord, value.get("requestId"))
    document = json.loads(request.document) if request else {}
    command = session.get(OperationCommandRecord, value.get("commandId"))
    receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
    event = session.scalar(select(ReciprocalEventRecord).where(ReciprocalEventRecord.obligation_id == obligation.id,
        ReciprocalEventRecord.action == "RETURN_RECONFIRMED", ReciprocalEventRecord.command_id == value.get("commandId")))
    if (request is None or request.status != "APPLIED" or document.get("kind") != "RECIPROCAL_RECONFIRM"
            or value.get("basis") != "reconfirmed_existing_duty" or document.get("obligationId") != obligation.id
            or value["proposalDigest"] != digest(document) or not same_assignment(document["before"][0], value["assignment"])
            or receipt.get("id") != request.id or receipt.get("status") != "APPLIED" or receipt.get("obligationId") != obligation.id
            or command.operation_type != "member_exchange_action" or receipt.get("publications") != []
            or receipt.get("confirmedPublication") != {"scheduleId": value["scheduleId"], "version": value["version"]}
            or event is None or json.loads(event.evidence) != value):
        raise WorkflowConflictError("The reconfirmed return lacks its exact committed binding evidence.")
    receiving_scopes(document)
    committed_member_consents(session, request, document)
    applied = session.scalar(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
        ExchangeEventRecord.command_id == value["commandId"]))
    if applied is None or json.loads(applied.evidence).get("application") != "APPLIED":
        raise WorkflowConflictError("Existing-duty confirmation lacks its application decision.")
    if json.loads(applied.evidence).get("reviewPolicy") == "HEAD_REQUIRED":
        approvals = session.scalars(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
            ExchangeEventRecord.action.in_(("APPROVED", "APPROVED_EMERGENCY")))).all()
        if not approvals:
            raise WorkflowConflictError("Existing-duty confirmation lacks required Head review.")
        for approval in approvals:
            decision = session.get(OperationCommandRecord, approval.command_id)
            result = json.loads(decision.result_json) if decision and decision.status == "committed" else {}
            if (approval.actor_id is None
                    or approval.actor_basis != head_basis(approval.actor_id, (request.applicant_id, request.recipient_id))
                    or result.get("id") != request.id or result.get("version") != approval.version
                    or result.get("proposalDigest") != digest(document)):
                raise WorkflowConflictError("Existing-duty Head decision needs recovery review.")
    history = workflow._read_publication(session, PublicationId(value["scheduleId"]), value["version"])
    if not same_assignment(value["assignment"], assignment(history, seat(seat_value(value["assignment"])))):
        raise WorkflowConflictError("Existing-duty confirmation differs from its immutable publication.")
    return value


class MemberReturnConfirmation(MemberReciprocal):
    def _preview(self, session, identity, expected_version):
        account, first = self._obligation_request(session, identity)
        obligation = session.get(ReciprocalObligationRecord, identity)
        if (obligation is None or type(expected_version) is not int or obligation.version != expected_version
                or obligation.status not in {"NEEDS_COORDINATION", "UNFULFILLED"} or not obligation.return_document):
            raise WorkflowConflictError("Review the current outstanding return coordination first.")
        state = self._obligation_output(session, obligation, first, account)
        previous, current, actual = current_responsibility(self.workflow, session, obligation, previous=state["returnArrangement"])
        if obligation.return_request_id and obligation.return_request_id != previous["requestId"]:
            raise WorkflowConflictError("This obligation already has a pending return proposal.")
        if same_assignment(previous["assignment"], actual):
            raise WorkflowConflictError("The original exact return is unchanged; no new confirmation is needed.")
        original = json.loads(first.document)
        original_current = self.workflow._read_publication(session, PublicationId(first.schedule_id))
        if not same_assignment(first_cover_assignment(self.workflow, session, first), assignment(original_current, seat(seat_value(original["after"][0])))):
            raise WorkflowConflictError("The first cover changed; coordinate its source first.")
        ownership = parties(session, first)
        recipient = session.get(MemberAccountRecord, ownership["accounts"][1] if account.id == ownership["accounts"][0] else ownership["accounts"][0])
        if recipient is None:
            raise WorkflowConflictError("The current counterpart needs a verified account before consent.")
        for party in (account, recipient):
            active_party(session, party.prefect_id, expected_id=party.id)
        revision, policy = self.portal._policy(session)
        if policy.missing_for("reciprocal"):
            raise ValueError("NOT_CONFIGURED: " + ", ".join(policy.missing_for("reciprocal")))
        timing = window([actual], policy, self.workflow._now())
        if timing["closed"]:
            raise WorkflowConflictError("The return confirmation cutoff passed; do not backdate consent.")
        validate_existing_duty(self.workflow, session, current)
        value = {"kind": "RECIPROCAL_RECONFIRM", "scheduleId": current.identity.value, "publicationVersion": current.version,
            "before": [actual], "after": [actual], "parties": [account.prefect_id, recipient.prefect_id], "oneOffRequested": [],
            "obligationId": identity, "obligationVersion": obligation.version, "pendingObligationVersion": obligation.version+1,
            "ownershipVersion": ownership["version"],
            "originDigest": digest(original), "supersedesReturn": previous, "returnTerms": original["returnTerms"],
            "withinBounds": terms_of(original).permits(actual), "obligationException": state["exception"],
            "policyRevision": revision, "initialEmergency": timing["emergency"], "review": timing["review"],
            "applicationMode": policy.application_mode, "finalCutoff": utc(timing["finalCutoff"]),
            "ordinaryCutoff": utc(timing["ordinaryCutoff"]),
            "replyTimeoutSeconds": policy.reply_timeout_seconds if policy.reply_timeout_enabled else None}
        from roster_core.member_workload import with_workload, assignment_weight
        value = with_workload(value, weight_for_assignment=lambda item: assignment_weight(current.plan, item))
        return {**value, "fingerprint": digest([value, encode_publication(current)])}, account, recipient

    def preview(self, identity, *, expected_version):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, identity, expected_version)[0]

    def submit(self, identity, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id):
        self.portal._guard()
        command_id, explanation = normalize_command_id(command_id), reason(request_reason)
        if confirmed is not True:
            raise ValueError("Explicitly confirm this existing duty as the same obligation's return.")
        def perform(session):
            preview, account, recipient = self._preview(session, identity, expected_version)
            if preview_fingerprint != preview["fingerprint"]:
                raise WorkflowConflictError("The existing return or policy changed; review and consent again.")
            result = self._record_submission(session, account, recipient, preview, explanation, command_id)
            obligation = session.get(ReciprocalObligationRecord, identity)
            obligation.return_request_id = result["id"]
            transition(session, obligation, "UNFULFILLED" if obligation.exception_version else "RETURN_PROPOSED", "RETURN_CONFIRMATION_PROPOSED",
                actor_id=account.id, basis="member_consent", command_id=command_id, now=self.workflow._now(),
                evidence={"returnRequestId": result["id"], "previousRequestId": preview["supersedesReturn"]["requestId"]})
            return result
        return self.portal._observed_command("member_exchange_submitted", command_id,
            {"kind": "RECIPROCAL_RECONFIRM", "obligationId": identity, "expectedVersion": expected_version,
                "preview": preview_fingerprint, "reason": explanation, "confirmed": confirmed}, perform)
