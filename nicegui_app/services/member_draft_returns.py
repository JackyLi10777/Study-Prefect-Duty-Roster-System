"""Durable draft-backed requests; members never acquire publication authority."""
import json

from roster_core.command_identity import normalize_command_id
from roster_core.draft_returns import DraftReturnIntent, intended_assignment, prepare_draft_returns
from roster_core.exchange_time import window
from roster_core.publication import DraftSource
from nicegui_app.persistence.member_exchanges import same_assignment, receiving_scopes
from nicegui_app.persistence.member_review_policy import request_policy
from nicegui_app.persistence.models import MemberExchangeRecord, ReciprocalObligationRecord
from nicegui_app.persistence.reciprocal import transition
from nicegui_app.services.member_exchange_validation import active_party, seat, seat_value, check_reviewed_exceptions
from nicegui_app.services.member_exchanges import digest, reason
from nicegui_app.services.member_return_planning import MemberReturnPlanning
from nicegui_app.services.member_returns import validate_link
from nicegui_app.services.workflow_types import WorkflowConflictError


def live_draft_return(workflow, session, request, document, *, policy_override=None):
    if (request.schedule_id is not None or not request.draft_id or document.get("draftId") != request.draft_id
            or document.get("sourceKind") != "dated_draft" or document.get("scheduleId") is not None):
        raise WorkflowConflictError("The request does not identify its actual draft source.")
    validate_link(workflow, session, request, document)
    parties, _ = receiving_scopes(document)
    for person, account in zip(parties, (request.applicant_id, request.recipient_id)):
        active_party(session, person, expected_id=account)
    from nicegui_app.services.member_consent_evidence import committed_exchange_consents
    committed_exchange_consents(workflow, session, request, document)
    reviewed = workflow._read_dated_draft(session, request.draft_id, document["draftVersion"])
    source = DraftSource.capture(request.draft_id, reviewed.version, reviewed.draft)
    if source.digest != document["draftDigest"]:
        raise WorkflowConflictError("The immutable reviewed draft evidence changed.")
    workflow._require_editable_publication_draft(session, request.draft_id)
    current = workflow._read_dated_draft(session, request.draft_id)
    before = document["before"][0]
    key = seat(seat_value(before))
    # Unrelated draft edits may be revalidated; consent cannot move to a new
    # assignee/date/post/room/service interval or a different original source.
    if (not same_assignment(before, intended_assignment(reviewed.draft, key))
            or not same_assignment(before, intended_assignment(current.draft, key))):
        raise WorkflowConflictError("The exact intended return duty changed.")
    policy = request_policy(session, request, document) if policy_override is None else policy_override
    from nicegui_app.persistence.deadline_exceptions import effective_timing
    timing = effective_timing(session, request, window(document["before"], policy, workflow._now()), workflow._now())
    return document, current, policy, timing


def prepare_live_intent(workflow, session, request, current, document):
    publications = workflow._current_publications(session)
    people, leaves, occupied = workflow._publication_inputs(session, current.draft, publications=publications)
    before, after = document["before"][0], document["after"][0]
    _, allowed = receiving_scopes(document)
    requested = document.get("oneOffRequested", [])
    if requested not in ([], allowed):
        raise WorkflowConflictError("The draft request contains an unrelated one-off exception.")
    check_reviewed_exceptions(document, people, session=session, request_id=request.id)
    source = DraftSource.capture(request.draft_id, current.version, current.draft)
    intent = DraftReturnIntent(document["obligationId"], document["obligationVersion"], source,
        seat(seat_value(before)), before["personId"], after["personId"], bool(requested))
    from nicegui_app.services.ordinary_history import ordinary_history_arguments, series_for_source
    result = prepare_draft_returns(source, current.draft, (intent,), people=people, leaves=leaves, occupied=occupied,
        **ordinary_history_arguments(current.draft, publications, session=session,
            exclude=series_for_source(publications, request.draft_id)))
    if not same_assignment(after, intended_assignment(result.plan, intent.seat)):
        raise WorkflowConflictError("The received duty differs from the exact reviewed proposal.")
    return result


class MemberDraftReturns(MemberReturnPlanning):
    def submit_intent(self, identity, draft_id, source, *, expected_obligation_version, expected_draft_version,
                      preview_fingerprint, request_reason, confirmed, command_id):
        self.portal._guard()
        command_id, key, request_reason = normalize_command_id(command_id), seat(source), reason(request_reason)
        if confirmed is not True:
            raise ValueError("Review and explicitly confirm this exact draft-return proposal.")

        def action(session):
            preview, account, recipient, current, policy, timing = self._preview_intent(session, identity, draft_id, key,
                expected_obligation_version, expected_draft_version)
            if preview["fingerprint"] != preview_fingerprint:
                raise WorkflowConflictError("The draft or obligation inputs changed; review again.")
            result = self._record_submission(session, account, recipient, preview, request_reason, command_id)
            request = session.get(MemberExchangeRecord, result["id"])
            obligation = session.get(ReciprocalObligationRecord, identity)
            obligation.return_request_id = request.id
            transition(session, obligation, "UNFULFILLED" if obligation.exception_version else "RETURN_PROPOSED", "RETURN_PROPOSED",
                actor_id=account.id, basis="member_consent", command_id=command_id, now=self.workflow._now(),
                evidence={"returnRequestId": request.id, "draftId": draft_id, "sourceKind": "dated_draft"})
            if preview["usesBoundConsent"]:
                document = json.loads(request.document)
                result, _ = self._advance(session, request, account, document, current, None, policy, timing,
                    action="bound_accept", command_id=command_id, now=self.workflow._now())
            return result

        return self.portal._observed_command("member_exchange_submitted", command_id,
            {"kind": "DRAFT_RECIPROCAL_RETURN", "obligationId": identity, "draftId": draft_id, "seat": key.value,
                "expectedObligationVersion": expected_obligation_version, "expectedDraftVersion": expected_draft_version,
                "preview": preview_fingerprint, "reason": request_reason, "confirmed": confirmed}, action)
