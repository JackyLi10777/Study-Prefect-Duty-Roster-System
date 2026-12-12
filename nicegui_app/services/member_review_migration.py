"""Head-selected review migration; each request has its own atomic truthful receipt."""
import json
import logging
from sqlalchemy import func, select
from roster_core.command_identity import normalize_command_id
from roster_core.publication import PublicationError
from nicegui_app.persistence.member_exchanges import reservation_key, reservation_model
from nicegui_app.persistence.member_review_policy import REVIEW_FIELDS, review_overlay
from nicegui_app.persistence.models import MemberExchangeRecord
from nicegui_app.services.member_exchanges import MemberExchanges, digest, reason, utc, publications, exchange_year_scope
from nicegui_app.services.member_exchange_validation import live_exchange, proposed_correction
from nicegui_app.services.workflow_types import WorkflowConflictError


def selections(items):
    if type(items) is not list or not 1 <= len(items) <= 20:
        raise ValueError("Select 1–20 reviewed requests per batch.")
    result = []
    for item in items:
        if (type(item) is not dict or type(item.get("id")) is not str or type(item.get("version")) is not int
                or item["version"] < 1 or item["id"] in {row["id"] for row in result}):
            raise ValueError("Use distinct request identities and reviewed versions.")
        result.append({"id": item["id"], "version": item["version"]})
    return result


class MemberReviewMigration(MemberExchanges):
    def _target(self, session, expected):
        revision, policy = self.portal._policy(session)
        if type(expected) is not int or expected < 1 or revision != expected:
            raise WorkflowConflictError("Review the current target policy revision.")
        return policy

    def page(self, *, page=1):
        self.portal._guard()
        if type(page) is not int or not 1 <= page <= 2**31-1:
            raise ValueError("Choose a positive page.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            actor, year = self.portal._study_head(session)
            revision, _ = self.portal._policy(session)
            query = select(MemberExchangeRecord).where(MemberExchangeRecord.status == "WAITING_HEAD",
                MemberExchangeRecord.policy_revision < revision, exchange_year_scope(year))
            total = session.scalar(select(func.count()).select_from(query.subquery()))
            pages = max(1, (total+19)//20)
            page = min(page, pages)
            rows = session.scalars(query.order_by(MemberExchangeRecord.created_at, MemberExchangeRecord.id).limit(20).offset((page-1)*20))
            return {"revision": revision, "page": page, "pages": pages, "total": total,
                "items": [self._output(row, actor.account) for row in rows]}

    def _consents(self, session, request, document):
        from nicegui_app.services.member_consent_evidence import committed_exchange_consents
        committed_exchange_consents(self.workflow, session, request, document)

    def _one(self, session, selected, target, revision, *, command_id):
        account, request = self._request(session, selected["id"], head=True, expected_version=selected["version"])
        base = {**selected, "eligible": False, "oldRevision": request.policy_revision, "newRevision": revision,
            "proposal": json.loads(request.document), "blockedReason": None}
        if request.status != "WAITING_HEAD":
            return {**base, "blockedReason": "not_waiting_head"}, None
        if request.policy_revision >= revision:
            return {**base, "blockedReason": "not_newer_policy"}, None
        try:
            document, current, original, before_time = self._live(session, request)
            self._consents(session, request, document)
            for item in document["before"]:
                claim = session.get(reservation_model(request), reservation_key(request, item))
                if claim is None or claim.request_id != request.id:
                    raise WorkflowConflictError("The expected assignment reservation changed.")
            policy = review_overlay(original, target)
            _, _, _, timing = live_exchange(self.workflow, session, request, policy_override=policy)
            if timing["closed"]:
                return {**base, "blockedReason": "cutoff"}, None
            if timing["emergency"] and not document["initialEmergency"] and policy.pending_boundary == "STOP_FOR_RECONFIRMATION":
                return {**base, "blockedReason": "renewed_confirmation_required"}, None
            proposed = proposed_correction(self.workflow, session, request, current, document,
                command_id=command_id if request.draft_id or document.get("kind") == "REVERSAL" else publications.child_command(command_id, request.schedule_id))
        except (ValueError, WorkflowConflictError, PublicationError):
            return {**base, "blockedReason": "source_consent_or_eligibility_changed"}, None
        changes = {key: {"before": getattr(original, key), "after": getattr(policy, key)}
            for key in REVIEW_FIELDS if getattr(original, key) != getattr(policy, key)}
        if not changes:
            return {**base, "blockedReason": "review_unchanged"}, None
        status = "WAITING_HEAD" if timing["review"] == "HEAD_REQUIRED" else (
            "AWAITING_PUBLICATION" if request.draft_id or (policy.application_mode == "AWAITING_PUBLICATION" and document.get("kind") != "RECIPROCAL_WAIVER") else "APPLIED")
        sources = () if current is None or request.draft_id else current if isinstance(current, tuple) else (current,)
        value = {**base, "eligible": True, "changes": changes, "oldReview": before_time["review"], "newReview": timing["review"],
            "nextStatus": status, "applicationMode": document["applicationMode"], "proposalDigest": digest(document),
            "publications": [{"scheduleId": source.identity.value, "version": source.version} for source in sources],
            "finalCutoff": utc(timing.get("finalCutoff")), "emergency": timing["emergency"]}
        return {**value, "fingerprint": digest(value)}, (account, request, document, current, proposed, policy, timing)

    def preview(self, items, *, expected_revision):
        self.portal._guard()
        selected = selections(items)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self.portal._study_head(session)
            target = self._target(session, expected_revision)
            return {"revision": expected_revision, "items": [self._one(session, item, target, expected_revision,
                command_id="policy-migration-preview")[0] for item in selected]}

    def apply(self, items, *, expected_revision, migration_reason, confirmed, command_id):
        self.portal._guard()
        selected = selections(items)
        command_id, migration_reason = normalize_command_id(command_id), reason(migration_reason, required=False)
        if confirmed is not True or any(item.get("eligible") is not True or type(item.get("fingerprint")) is not str for item in items):
            raise ValueError("Review and explicitly confirm only eligible selected requests.")
        with self.workflow._session() as session:
            self.portal._study_head(session)
        outcomes = []
        for selected_item, preview in zip(selected, items):
            identity = selected_item["id"]
            child = "migration:"+digest([command_id, identity])[:48]
            prepared = ()
            def perform(session):
                nonlocal prepared
                target = self._target(session, expected_revision)
                current, state = self._one(session, selected_item, target, expected_revision, command_id=child)
                if not current["eligible"] or current["fingerprint"] != preview["fingerprint"]:
                    raise WorkflowConflictError("The selected migration changed. Preview again.")
                account, request, document, publication, proposed, policy, timing = state
                migration = {"oldRevision": request.policy_revision, "newRevision": expected_revision, "fields": list(REVIEW_FIELDS)}
                request.policy_revision = expected_revision
                receipt, prepared = self._advance(session, request, account, document, publication, proposed, policy, timing,
                    action="migrate_policy", command_id=child, now=self.workflow._now(), decision_reason=migration_reason, migration=migration)
                return receipt
            try:
                receipt = self.portal._command("member_exchange_action", child,
                    {"action": "migrate_review_policy", "id": identity, "version": selected_item["version"],
                        "targetRevision": expected_revision, "preview": preview["fingerprint"], "reason": migration_reason}, perform, study_head=True,
                    authorize_before_claim=lambda session: self._request(session, identity, head=True),
                    after_recorded=lambda session, receipt: publications.store(self.workflow, session, prepared, parent_command=child),
                    recovery_children=lambda session, receipt: publications.backup_commands(self.workflow, session, receipt, parent_command=child))
                outcomes.append({"id": identity, "confirmed": True, "receipt": receipt})
                if receipt["backupStatus"] == "pending":
                    break  # Preserve committed result; recovery fence decides when further writes resume.
            except PermissionError:
                raise
            except Exception as error:
                logging.getLogger(__name__).warning("Selected review migration unconfirmed (%s)", type(error).__name__)
                outcomes.append({"id": identity, "confirmed": False, "error": "unconfirmed_review_latest_or_retry"})
                break  # Do not claim rollback of previously committed independent requests.
        return {"items": outcomes, "notAttempted": [item["id"] for item in selected[len(outcomes):]], "atomicScope": "per_request"}
