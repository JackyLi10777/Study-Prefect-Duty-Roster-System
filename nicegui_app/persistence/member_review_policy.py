"""Proven review-policy overlays; the original proposal and non-review terms stay frozen."""
from dataclasses import replace
import hashlib
import json
from sqlalchemy import select
from roster_core.collaboration_policy import decode_policy
from nicegui_app.persistence.member_exchanges import encoded
from nicegui_app.persistence.member_authority import head_basis
from nicegui_app.persistence.models import CollaborationPolicyRecord, ExchangeEventRecord, OperationCommandRecord

REVIEW_FIELDS = ("general_review", "near_start", "waiver_review")


def review_overlay(original, target):
    return replace(original, **{key: getattr(target, key) for key in REVIEW_FIELDS})


def request_policy(session, request, document):
    origin = session.get(CollaborationPolicyRecord, document["policyRevision"])
    if origin is None:
        raise ValueError("The original policy evidence is unavailable.")
    revision = origin.revision
    digest = hashlib.sha256(encoded(document).encode()).hexdigest()
    events = session.scalars(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
        ExchangeEventRecord.action == "POLICY_MIGRATED").order_by(ExchangeEventRecord.version))
    for event in events:
        evidence = json.loads(event.evidence)
        migration = evidence.get("policyMigration", {})
        command = session.get(OperationCommandRecord, event.command_id)
        result = json.loads(command.result_json) if command and command.status == "committed" else {}
        target = migration.get("newRevision")
        if (migration.get("oldRevision") != revision or type(target) is not int or target <= revision
                or migration.get("fields") != list(REVIEW_FIELDS) or evidence.get("proposalDigest") != digest
                or event.actor_id is None
                or event.actor_basis != head_basis(event.actor_id, (request.applicant_id, request.recipient_id), "policy_migration") or command is None
                or command.operation_type != "member_exchange_action" or result.get("id") != request.id
                or result.get("version") != event.version or result.get("policyRevision") != target
                or result.get("policyMigration") != migration or result.get("proposalDigest") != digest):
            raise ValueError("The selected policy migration lacks its committed Head evidence.")
        revision = target
    if request.policy_revision != revision:
        raise ValueError("The request policy pointer differs from its migration history.")
    target = session.get(CollaborationPolicyRecord, revision)
    if target is None:
        raise ValueError("The selected policy revision is unavailable.")
    return review_overlay(decode_policy(origin.document), decode_policy(target.document))
