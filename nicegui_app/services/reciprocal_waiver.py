"""Bilateral forgiveness of one obligation, never an implicit roster correction."""
import json
from sqlalchemy import select
from roster_core.collaboration_policy import decode_policy
from roster_core.command_identity import normalize_command_id
from nicegui_app.persistence.models import (ReciprocalObligationRecord, ReciprocalEventRecord, MemberExchangeRecord,
    MemberAccountRecord, CollaborationPolicyRecord, ExchangeEventRecord, OperationCommandRecord)
from nicegui_app.persistence.member_exchanges import ACTIVE, receiving_scopes, event, finish
from nicegui_app.persistence.reciprocal import transition
from nicegui_app.services.member_reciprocal import MemberReciprocal, verified_first_cover
from nicegui_app.services.member_exchange_validation import active_party
from nicegui_app.services.member_exchanges import digest, reason, utc
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.persistence.member_authority import head_basis
from nicegui_app.services.obligation_ownership import parties, require_proposal_parties

OUTSTANDING = {"WAITING_RETURN", "RETURN_PROPOSED", "RETURN_EFFECTIVE", "UNFULFILLED", "NEEDS_COORDINATION"}


def review_mode(policy):
    return "HEAD_REQUIRED" if policy.waiver_review == "HEAD_REQUIRED" else policy.general_review


def committed_consents(session, request, document, expected):
    decisions = session.scalars(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
        ExchangeEventRecord.action != "POLICY_MIGRATED").order_by(ExchangeEventRecord.version)).all()
    if [item.action for item in decisions] != expected:
        raise WorkflowConflictError("The waiver requires original bilateral consent and its bound review route.")
    for index, item in enumerate(decisions):
        command = session.get(OperationCommandRecord, item.command_id)
        value = json.loads(command.result_json) if command and command.status == "committed" else {}
        member = index < 2
        if (command is None or command.operation_type != ("member_exchange_submitted" if index == 0 else "member_exchange_action")
                or item.actor_basis != ("member_consent" if member else head_basis(item.actor_id, (request.applicant_id, request.recipient_id))) or item.actor_id is None
                or (member and item.actor_id != (request.applicant_id, request.recipient_id)[index])
                or value.get("id") != request.id or value.get("version") != item.version
                or value.get("proposalDigest") != digest(document)
                or json.loads(item.evidence).get("proposalDigest") != digest(document)):
            raise WorkflowConflictError("The waiver consent or review provenance is incomplete.")
    return decisions


def live_waiver(workflow, session, request, document, *, policy_override=None):
    obligation = session.get(ReciprocalObligationRecord, document.get("obligationId"))
    if (obligation is None or obligation.status not in OUTSTANDING or obligation.waiver_request_id != request.id
            or obligation.version != document["obligationVersion"] or request.final_deadline is not None):
        raise WorkflowConflictError("The reviewed obligation changed or is no longer outstanding.")
    first = session.get(MemberExchangeRecord, obligation.id)
    original, _, _ = verified_first_cover(workflow, session, obligation, first)
    if document["originDigest"] != digest(original) or request.schedule_id != first.schedule_id:
        raise WorkflowConflictError("A waiver must bind this original obligation and its two parties.")
    require_proposal_parties(session, first, request, document)
    people, _ = receiving_scopes(document)
    for person, account_id in zip(people, (request.applicant_id, request.recipient_id)):
        active_party(session, person, expected_id=account_id)
    record = session.get(CollaborationPolicyRecord, document["policyRevision"])
    if record is None:
        raise WorkflowConflictError("The waiver policy revision is unavailable.")
    original = decode_policy(record.document)
    from nicegui_app.persistence.member_review_policy import request_policy
    policy = request_policy(session, request, document)
    if policy_override is not None:
        policy = policy_override
    if (policy.missing_for("waiver") or document["review"] != review_mode(original)
            or document["applicationMode"] != "OBLIGATION_ONLY" or document["finalCutoff"] is not None):
        raise WorkflowConflictError("The waiver policy evidence changed.")
    committed_consents(session, request, document, ["SUBMITTED"] if request.status == "WAITING_RECIPIENT" else ["SUBMITTED", "ACCEPTED"])
    return policy


def advance_waiver(workflow, session, request, account, document, policy, *, action, command_id, now, decision_reason, migration=None):
    if action not in {"accept", "approve", "migrate_policy"}:
        raise ValueError("A waiver has no roster-publication or implied-consent action.")
    if migration is None:
        live_waiver(workflow, session, request, document)
    head = action == "approve"
    request.version += 1
    request.updated_at, request.needs_recheck = now, False
    request.status = "WAITING_HEAD" if not head and review_mode(policy) == "HEAD_REQUIRED" else "APPLIED"
    event(session, request, "POLICY_MIGRATED" if migration else "APPROVED" if head else "ACCEPTED", membership_date=member_business_time(session).membership_date, actor_id=account.id,
        basis=head_basis(account.id, (request.applicant_id, request.recipient_id), "policy_migration") if migration else head_basis(account.id, (request.applicant_id, request.recipient_id)) if head else "member_consent", command_id=command_id, now=now,
        evidence={"proposalDigest": digest(document), "reason": decision_reason, "application": request.status,
            **({"policyMigration": migration} if migration else {}),
            "reviewPolicy": review_mode(policy), "routingBasis": "head_required" if review_mode(policy) == "HEAD_REQUIRED" else "policy_no_manual_review"})
    obligation = session.get(ReciprocalObligationRecord, document["obligationId"])
    if request.status == "APPLIED":
        obligation.waiver_request_id = None
        pending = session.get(MemberExchangeRecord, obligation.return_request_id) if obligation.return_request_id else None
        if pending is not None and pending.status in ACTIVE:
            finish(session, pending, "INVALIDATED", actor_id=None, basis="obligation_waived", command_id=command_id, now=now,
                evidence={"cause": "linked_obligation_waived"})
        transition(session, obligation, "WAIVED", "OBLIGATION_WAIVED", actor_id=account.id,
            basis=head_basis(account.id, (request.applicant_id, request.recipient_id)) if head else "policy_no_manual_review", command_id=command_id, now=now,
            evidence={"requestId": request.id, "proposalDigest": digest(document),
                "reviewedObligationVersion": document["obligationVersion"], "policyRevision": request.policy_revision,
                "reason": document["reason"], "reviewReason": decision_reason})
    return {**MemberReciprocal._output(request, account), "obligationId": obligation.id,
        "obligationVersion": obligation.version, "publications": [], **({"policyMigration": migration} if migration else {})}


def verified_waiver(session, obligation):
    applied = session.scalar(select(ReciprocalEventRecord).where(ReciprocalEventRecord.obligation_id == obligation.id,
        ReciprocalEventRecord.action.in_(("OBLIGATION_WAIVED", "SYSTEM_OBLIGATION_WAIVED", "DEPARTURE_OBLIGATION_WAIVED"))).order_by(ReciprocalEventRecord.version.desc()).limit(1))
    if applied is None:
        if obligation.status == "WAIVED":
            raise WorkflowConflictError("The waiver lacks its immutable decision evidence.")
        return None
    if applied.action == "SYSTEM_OBLIGATION_WAIVED":
        from nicegui_app.services.system_obligations import verified_system_waiver
        return verified_system_waiver(session, obligation, applied)
    if applied.action == "DEPARTURE_OBLIGATION_WAIVED":
        from nicegui_app.services.member_departures import verified_departure_waiver
        return verified_departure_waiver(session, obligation, applied)
    evidence = json.loads(applied.evidence)
    request = session.get(MemberExchangeRecord, evidence["requestId"])
    document = json.loads(request.document) if request else {}
    record = session.get(OperationCommandRecord, applied.command_id)
    receipt = json.loads(record.result_json) if record and record.status == "committed" else {}
    if (request is None or request.status != "APPLIED" or document.get("kind") != "RECIPROCAL_WAIVER"
            or document.get("obligationId") != obligation.id or evidence["proposalDigest"] != digest(document)
            or receipt.get("id") != request.id or receipt.get("status") != "APPLIED"
            or receipt.get("obligationId") != obligation.id or receipt.get("obligationVersion") != applied.version
            or receipt.get("publications") != [] or record.operation_type != "member_exchange_action"):
        raise WorkflowConflictError("The waiver differs from its committed obligation-only receipt.")
    from nicegui_app.persistence.member_review_policy import request_policy
    review = review_mode(request_policy(session, request, document))
    expected = ["SUBMITTED", "ACCEPTED"] + (["APPROVED"] if review == "HEAD_REQUIRED" else [])
    committed_consents(session, request, document, expected)
    final_event = session.scalar(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
        ExchangeEventRecord.command_id == applied.command_id))
    if (final_event is None or applied.actor_id != final_event.actor_id or evidence["reason"] != document["reason"]
            or evidence["policyRevision"] != request.policy_revision
            or applied.actor_basis != (head_basis(applied.actor_id, (request.applicant_id, request.recipient_id)) if review == "HEAD_REQUIRED" else "policy_no_manual_review")):
        raise WorkflowConflictError("The recorded waiver decision differs from its approved request.")
    return {"version": applied.version, "basis": applied.actor_basis, "createdAt": utc(applied.created_at), "evidence": evidence}


class ReciprocalWaivers(MemberReciprocal):
    def _preview(self, session, identity, expected_version):
        account, first = self._obligation_request(session, identity)
        obligation = session.get(ReciprocalObligationRecord, identity)
        if obligation is None or type(expected_version) is not int or obligation.version != expected_version:
            raise WorkflowConflictError("Review the current obligation before proposing waiver.")
        state = self._obligation_output(session, obligation, first, account)
        if obligation.status not in OUTSTANDING or obligation.waiver_request_id is not None:
            raise WorkflowConflictError("This obligation is closed or already has a waiver proposal.")
        ownership = parties(session, first)
        recipient_id = ownership["accounts"][1] if ownership["accounts"][0] == account.id else ownership["accounts"][0]
        recipient = session.get(MemberAccountRecord, recipient_id)
        if recipient is None:
            raise WorkflowConflictError("The current counterpart needs an active verified account before personal consent.")
        for party in (account, recipient):
            active_party(session, party.prefect_id, expected_id=party.id)
        revision, policy = self.portal._policy(session)
        if policy.missing_for("waiver"):
            raise ValueError("NOT_CONFIGURED: " + ", ".join(policy.missing_for("waiver")))
        value = {"kind": "RECIPROCAL_WAIVER", "scheduleId": first.schedule_id,
            "publicationVersion": obligation.first_publication_version, "before": [], "after": [], "oneOffRequested": [],
            "parties": [account.prefect_id, recipient.prefect_id], "obligationId": identity, "obligationVersion": obligation.version,
            "originDigest": digest(json.loads(first.document)), "obligationStatus": obligation.status,
            "ownershipVersion": ownership["version"],
            "obligationException": {"version": state["exception"]["version"], "reason": state["exception"]["evidence"]["reason"]} if state["exception"] else None,
            "firstCover": state["firstCover"], "returnArrangement": state["returnArrangement"],
            "policyRevision": revision, "review": review_mode(policy), "applicationMode": "OBLIGATION_ONLY", "finalCutoff": None,
            "replyTimeoutSeconds": policy.reply_timeout_seconds if policy.reply_timeout_enabled else None}
        from roster_core.member_workload import with_workload
        value = with_workload(value)
        return {**value, "fingerprint": digest(value)}, account, recipient

    def preview(self, identity, *, expected_version):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, identity, expected_version)[0]

    def submit(self, identity, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id):
        self.portal._guard()
        command_id, explanation = normalize_command_id(command_id), reason(request_reason)
        if confirmed is not True:
            raise ValueError("Explicitly confirm waiver of this obligation only.")
        def perform(session):
            preview, account, recipient = self._preview(session, identity, expected_version)
            if preview_fingerprint != preview["fingerprint"]:
                raise WorkflowConflictError("The reviewed obligation or waiver policy changed.")
            result = self._record_submission(session, account, recipient, preview, explanation, command_id)
            session.get(ReciprocalObligationRecord, identity).waiver_request_id = result["id"]
            return result
        return self.portal._observed_command("member_exchange_submitted", command_id,
            {"kind": "RECIPROCAL_WAIVER", "obligationId": identity, "expectedVersion": expected_version,
                "preview": preview_fingerprint, "reason": explanation, "confirmed": confirmed}, perform)
