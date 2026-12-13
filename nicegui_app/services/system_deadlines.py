"""Bounded global timing exception for an unchanged, independently agreed request."""
from datetime import datetime
import json
from sqlalchemy import select, func
from roster_core.command_identity import normalize_command_id
from roster_core.publication import encode_publication
from roster_core.schedule_draft import encode_draft
from nicegui_app.persistence.deadline_exceptions import ACTION, OPERATION, BASIS, digest
from nicegui_app.persistence.member_exchanges import event, reservation_key, reservation_model, receiving_scopes
from nicegui_app.persistence.models import MemberExchangeRecord, MemberAccountRecord, PersonRecord
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.member_consent_evidence import committed_exchange_consents
from nicegui_app.services.member_exchange_validation import live_exchange, proposed_correction
from nicegui_app.services.member_exchanges import utc, MemberExchanges
from nicegui_app.services.identity_correction import record_data
from nicegui_app.services.study_exception_scope import administrative_scope, require_request_command, require_request_scope, request_in_year
from nicegui_app.services.workflow_types import WorkflowConflictError

SUPPORTED = {None, "DIRECT", "RECIPROCAL_COVER", "RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN"}


def expiry(value):
    if type(value) is not str or not value.endswith("Z"):
        raise ValueError("Choose an explicit UTC expiry ending in Z; there is no default extension.")
    try:
        result = datetime.fromisoformat(value[:-1])
    except ValueError as error:
        raise ValueError("Choose a valid UTC expiry.") from error
    if result.tzinfo is not None or result.microsecond or utc(result) != value:
        raise ValueError("Use YYYY-MM-DDTHH:MM:SSZ.")
    return result


class SystemDeadlines:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def page(self, *, page=1):
        principal = self.portal._guard()
        if type(page) is not int or not 1 <= page <= 2**31-1:
            raise ValueError("Choose a positive page.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, scope = administrative_scope(self.portal, session, principal)
            year = scope["yearStart"]
            rows = session.scalars(select(MemberExchangeRecord).where(request_in_year(year), MemberExchangeRecord.status.in_(
                ("WAITING_HEAD", "AWAITING_PUBLICATION")),
                func.coalesce(func.json_extract(MemberExchangeRecord.document, "$.kind"), "DIRECT").in_(sorted(SUPPORTED-{None})))
                .order_by(MemberExchangeRecord.updated_at.desc(),
                MemberExchangeRecord.id).offset((page-1)*20).limit(21)).all()
            has_next, rows = len(rows) > 20, rows[:20]
            return {"scope": scope, "page": page, "hasNext": has_next, "items": [{"id": row.id, "version": row.version, "status": row.status,
                "finalDeadline": utc(row.final_deadline), "kind": json.loads(row.document).get("kind", "DIRECT")}
                for row in rows]}

    def _preview(self, session, principal, identity, expected_version, until):
        actor, scope = administrative_scope(self.portal, session, principal)
        require_request_scope(self.portal, session, identity)
        request = session.get(MemberExchangeRecord, identity)
        if request is None or type(expected_version) is not int or request.version != expected_version:
            raise WorkflowConflictError("Review the current request version.")
        if request.status not in {"WAITING_HEAD", "AWAITING_PUBLICATION"}:
            raise WorkflowConflictError("Only an independently agreed, still-active request can receive this exception.")
        document = json.loads(request.document)
        if document.get("kind") not in SUPPORTED:
            raise ValueError("This timing operation does not change waiver, reconfirmation or restoration rules.")
        document, current, policy, timing = live_exchange(self.workflow, session, request)
        committed_exchange_consents(self.workflow, session, request, document)
        end = expiry(until)
        if end <= self.workflow._now() or end <= timing["finalCutoff"]:
            raise ValueError("The explicit expiry must be later than now and the current final cutoff.")
        claims = []
        for item in document["before"]:
            claim = session.get(reservation_model(request), reservation_key(request, item))
            if claim is None or claim.request_id != request.id:
                raise WorkflowConflictError("The exact agreed assignment claim changed.")
            claims.append(record_data(claim))
        proposed = proposed_correction(self.workflow, session, request, current, document, command_id="deadline-preview")
        from nicegui_app.services.member_exchange_timing import pending_transition
        blocked = pending_transition(session, request, document, policy, {**timing, "closed": False})
        people, _ = receiving_scopes(document)
        labels = [{"id": person.id, "name": person.name_zh, "version": person.version}
            for person in session.scalars(select(PersonRecord).where(PersonRecord.id.in_(people)).order_by(PersonRecord.id))]
        accounts = [record_data(row) for row in session.scalars(select(MemberAccountRecord).where(
            MemberAccountRecord.id.in_((request.applicant_id, request.recipient_id))).order_by(MemberAccountRecord.id))]
        effect = {"scope": scope, "id": identity, "version": request.version, "status": request.status,
            "proposalDigest": digest(document), "proposal": document, "previousDeadline": utc(timing["finalCutoff"]),
            "until": until, "actorEvidence": actor.evidence(), "people": labels, "claims": claims,
            "policyRevision": request.policy_revision, "emergency": timing["emergency"], "closed": timing["closed"],
            "sourceVersion": current.version, "sourceDigest": digest(encode_draft(current.draft) if request.draft_id else encode_publication(current)),
            "candidateDigest": digest(encode_draft(proposed.plan) if request.draft_id else encode_publication(proposed)),
            "accountsDigest": digest(accounts), "consentUnchanged": True, "headReviewUnchanged": True,
            "blockers": ["fresh_consent_required"] if blocked == "NEEDS_RECONFIRMATION" else [],
            "nextActor": "team_head" if request.status == "WAITING_HEAD" or blocked == "WAITING_HEAD"
                else "operator" if request.draft_id else "request_party",
            "dutiesUnchanged": True}
        return {**effect, "fingerprint": digest(effect)}, request, actor

    def preview(self, identity, *, expected_version, until):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, principal, identity, expected_version, until)[0]

    def extend(self, identity, *, expected_version, until, fingerprint, confirmed, command_id, reason=""):
        if confirmed is not True or type(reason) is not str or len(reason) > 2000:
            raise ValueError("Confirm the exact deadline exception. Reason is optional.")
        principal = self.portal._guard()
        command_id = normalize_command_id(command_id)
        def perform(session):
            review, request, actor = self._preview(session, principal, identity, expected_version, until)
            if review["fingerprint"] != fingerprint or review["blockers"]:
                raise WorkflowConflictError("The request, timing, source or authority changed; review again.")
            evidence = {key: review[key] for key in ("scope", "proposalDigest", "previousDeadline", "until", "actorEvidence",
                "sourceVersion", "sourceDigest", "policyRevision", "consentUnchanged", "headReviewUnchanged")}
            evidence.update(reason=reason, confirmed=True, reviewFingerprint=fingerprint, reviewedVersion=expected_version)
            request.final_deadline, request.updated_at = expiry(until), self.workflow._now()
            request.version += 1
            request.needs_recheck = True
            event(session, request, ACTION, actor_id=actor.account.id, basis=BASIS, command_id=command_id,
                now=self.workflow._now(), evidence=evidence, membership_date=member_business_time(session).membership_date)
            return {**MemberExchanges._output(request, actor.account), "role": "system_administrator",
                "scope": review["scope"], "deadlineException": evidence, "publications": [], "nextActor": review["nextActor"],
                "notificationRecorded": True}
        return self.portal._command(OPERATION, command_id, {"id": identity, "expectedVersion": expected_version,
            "until": until, "fingerprint": fingerprint, "reason": reason}, perform, system_admin=True,
            authorize_before_claim=lambda session: require_request_command(self.portal, session, principal, identity, command_id))
