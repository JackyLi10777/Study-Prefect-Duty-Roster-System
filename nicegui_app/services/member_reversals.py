"""Exact pre-start restoration through the existing bilateral/publication owners."""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from dataclasses import replace
from datetime import date
import json
from sqlalchemy import func, select
from roster_core.command_identity import normalize_command_id
from roster_core.exchange_time import window
from roster_core.publication import PublicationId, correct_publication, encode_publication, effective_occupancy
from roster_core.weekday_consent import from_scopes
from roster_policy import SchoolDay
from nicegui_app.persistence.member_exchanges import (ACTIVE, assignment, finish, receiving_scopes,
    same_assignment, consent_scopes_for_schedule)
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.models import (MemberExchangeRecord, ExchangeEventRecord, OperationCommandRecord,
    MemberAccountRecord, ReciprocalObligationRecord, ReciprocalEventRecord)
from nicegui_app.persistence.reciprocal import transition
from nicegui_app.services.member_exchanges import MemberExchanges, digest, reason, utc
from nicegui_app.services.member_exchange_validation import (
    available_for_transfer, active_party, regular_publication, seat, seat_value,
    reviewed_exceptions, check_reviewed_exceptions)
from nicegui_app.services.member_reciprocal import verified_first_cover
from nicegui_app.services.member_returns import verified_return, validate_bound_consent
from nicegui_app.services import member_availability_coordination as publications
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.obligation_ownership import parties, first_cover_assignment, require_proposal_parties


def related_requests(identity):
    return select(MemberExchangeRecord).where(
        func.json_extract(MemberExchangeRecord.document, "$.kind") == "REVERSAL",
        func.json_extract(MemberExchangeRecord.document, "$.originalRequestId") == identity)


def committed_origin(workflow, session, original):
    """Read the actual applied result, not a claimed APPLIED status alone."""
    document = json.loads(original.document)
    receiving_scopes(document)
    decisions = session.scalars(select(ExchangeEventRecord).where(
        ExchangeEventRecord.request_id == original.id).order_by(ExchangeEventRecord.version)).all()
    consents, applied = [], []
    for item in decisions:
        command = session.get(OperationCommandRecord, item.command_id)
        receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
        evidence = json.loads(item.evidence)
        if (command is None or receipt.get("id") != original.id or receipt.get("version") != item.version
                or receipt.get("proposalDigest") != digest(document) or evidence.get("proposalDigest") != digest(document)):
            raise WorkflowConflictError("Original exchange evidence needs recovery review.")
        if item.action in {"SUBMITTED", "ACCEPTED"}:
            index = int(item.action == "ACCEPTED")
            if (item.actor_id != (original.applicant_id, original.recipient_id)[index] or item.actor_basis != "member_consent"
                    or command.operation_type != ("member_exchange_action" if index else "member_exchange_submitted")):
                raise WorkflowConflictError("Original bilateral consent is not proven.")
            consents.append(item.action)
        if evidence.get("application") == "APPLIED":
            if (command.operation_type != "member_exchange_action" or receipt.get("status") != "APPLIED"
                    or len(receipt.get("publications", [])) != 1):
                raise WorkflowConflictError("Original publication application is not proven.")
            publications.backup_commands(workflow, session, receipt, parent_command=item.command_id)
            applied.append(receipt["publications"][0])
    if original.status != "APPLIED" or consents != ["SUBMITTED", "ACCEPTED"] or len(applied) != 1:
        raise WorkflowConflictError("Restore only a proven, bilaterally applied exchange.")
    for items, version in ((document["before"], document["publicationVersion"]), (document["after"], applied[0]["version"])):
        history = workflow._read_publication(session, PublicationId(original.schedule_id), version)
        if any(not same_assignment(item, assignment(history, seat(seat_value(item)))) for item in items):
            raise WorkflowConflictError("Original proposal differs from its immutable publication evidence.")
    return document, applied[0]


def source_context(workflow, session, identity):
    first = session.get(MemberExchangeRecord, identity)
    if first is None:
        raise WorkflowConflictError("The original exchange is unavailable.")
    document, applied = committed_origin(workflow, session, first)
    if document.get("kind") not in {None, "DIRECT", "ONE_WAY_COVER", "RECIPROCAL_COVER"}:
        raise ValueError("Start restoration from the original exchange or first-cover request.")
    obligation = session.get(ReciprocalObligationRecord, identity)
    if document.get("kind") == "ONE_WAY_COVER" and obligation is not None:
        raise WorkflowConflictError("One-way cover cannot own a reciprocal obligation.")
    legs = [(first, document, applied)]
    if document.get("kind") == "RECIPROCAL_COVER":
        if obligation is None or obligation.status not in {"WAITING_RETURN", "RETURN_PROPOSED", "RETURN_EFFECTIVE", "UNFULFILLED", "NEEDS_COORDINATION"}:
            raise WorkflowConflictError("This obligation is not eligible for pre-start restoration; review its history.")
        verified_first_cover(workflow, session, obligation, first)
        if obligation.return_document:
            returned = verified_return(workflow, session, obligation)
            request = session.get(MemberExchangeRecord, returned["requestId"])
            value = json.loads(request.document)
            if obligation.ownership_version is not None:
                # A prior actor's effective return is not implicitly reassigned.
                # Only a return explicitly consented by these current owners can
                # form the second leg of their restoration.
                require_proposal_parties(session, first, request, value, reverse=value.get("kind") != "RECIPROCAL_RECONFIRM")
            # Bounded return consent is not an invented second acceptance.
            if value.get("kind") in {"RECIPROCAL_RECONFIRM", "DRAFT_RECIPROCAL_RETURN"}:
                # verified_return already checks the reconfirmed binding or the
                # exact draft-transfer publication and its committed consent.
                pass
            elif value.get("usesBoundConsent"):
                validate_bound_consent(workflow, session, request, value, linked=True)
            else:
                committed_origin(workflow, session, request)
            legs.append((request, value, {"version": returned["version"], "scheduleId": returned["scheduleId"]}))
    return first, obligation, legs


def restoration_assignments(workflow, session, first, obligation, legs):
    """Derive a new proposal, never rewrite an original actor or publication."""
    ownership = parties(session, first) if obligation else None
    before, after = [], []
    for request, original, applied in legs:
        schedule_id = applied["scheduleId"]
        outgoing, incoming = original["after"], original["before"]
        if original.get("kind") == "RECIPROCAL_RECONFIRM":
            # Propose responsibility on the explicitly reconfirmed current post.
            # Never copy the superseded return's old seat/date/time back in.
            outgoing = original["before"]
            if outgoing[0]["personId"] != ownership["people"][0]:
                raise WorkflowConflictError("Attribute or reconfirm the return with the current owners first.")
            incoming = [{**outgoing[0], "personId": ownership["people"][1], "name": ownership["names"][1]}]
        if request.id == first.id and ownership and ownership["version"]:
            # This link was explicitly attributed by the correction command.
            outgoing = [first_cover_assignment(workflow, session, first)]
            incoming = [{**original["before"][0], "personId": ownership["people"][0],
                         "name": ownership["names"][0]}]
        before.extend({**item, "scheduleId": schedule_id} for item in outgoing)
        after.extend({**item, "scheduleId": schedule_id} for item in incoming)
    return before, after, ownership


def check_new_consents(session, request, document):
    from nicegui_app.services.member_exchange_validation import committed_member_consents
    committed_member_consents(session, request, document)


def check_source(workflow, session, document):
    first, obligation, legs = source_context(workflow, session, document["originalRequestId"])
    sources = [{"requestId": request.id, "digest": digest(value), "version": applied["version"], "scheduleId": applied["scheduleId"]}
        for request, value, applied in legs]
    if (sources != document["restorationSources"] or first.version != document["originalRequestVersion"]
            or (obligation.version if obligation else None) != document["obligationVersion"]):
        raise WorkflowConflictError("The original exchange or obligation changed; review restoration again.")
    expected_before, expected_after, ownership = restoration_assignments(workflow, session, first, obligation, legs)
    if document.get("ownershipVersion", 0) != (ownership["version"] if ownership else 0):
        raise WorkflowConflictError("Current responsibility changed; review restoration with the current parties.")
    if (len(document["before"]) != len(expected_before) or len(document["after"]) != len(expected_after)
            or any(not same_assignment(old, new) for old, new in zip(expected_before, document["before"]))
            or any(not same_assignment(old, new) for old, new in zip(expected_after, document["after"]))):
        raise WorkflowConflictError("Restoration must reverse only the original exact assignments.")
    people, _ = receiving_scopes(document)
    expected_people = ownership["people"] if ownership else receiving_scopes(json.loads(first.document))[0]
    if set(people) != set(expected_people):
        raise WorkflowConflictError("Restoration must retain the two reviewed current people.")
    return first, obligation


def live_reversal(workflow, session, request, document, *, policy_override=None):
    first, obligation = check_source(workflow, session, document)
    if obligation:
        require_proposal_parties(session, first, request, document)
    elif {request.applicant_id, request.recipient_id} != {first.applicant_id, first.recipient_id}:
        raise WorkflowConflictError("Restoration must retain the original verified accounts.")
    people, _ = receiving_scopes(document)
    for person, identity in zip(people, (request.applicant_id, request.recipient_id)):
        active_party(session, person, expected_id=identity)
    check_new_consents(session, request, document)
    current = tuple(regular_publication(workflow, session, identity) for identity in document["restorationScheduleIds"])
    by_id = {value.identity.value: value for value in current}
    for item in document["before"]:
        actual = {**assignment(by_id[item["scheduleId"]], seat(seat_value(item))), "scheduleId": item["scheduleId"]}
        if not same_assignment(item, actual):
            raise WorkflowConflictError("A reviewed restoration assignment changed.")
    from nicegui_app.persistence.member_review_policy import request_policy
    policy = request_policy(session, request, document)
    if policy_override is not None:
        policy = policy_override
    return document, current, policy, window(document["before"], policy, workflow._now())


def prepare_reversal(workflow, session, current, document, *, request_id, command_id):
    """Validate the final combined state, then store it with the parent's single commit."""
    all_current = workflow._current_publications(session)
    changes = {value.identity.value: {seat(seat_value(item)): item for item in document["after"]
        if item["scheduleId"] == value.identity.value} for value in current}
    final = []
    for value in all_current:
        selected = changes.get(value.identity.value, {})
        cells = tuple(replace(cell, prefect_id=selected[cell.key]["personId"], prefect_name=selected[cell.key]["name"])
            if cell.key in selected else cell for cell in value.plan.cells)
        final.append(replace(value, plan=replace(value.plan, cells=cells)) if selected else value)
    effective_occupancy(final)
    prepared = []
    for value in current:
        identity = value.identity.value
        people, leaves, occupied = workflow._publication_inputs(session, value.plan, exclude=value.identity, publications=final)
        _, receivers = receiving_scopes(document)
        available = {person.id: person for person in people}
        needed = [item for item in receivers if item["scheduleId"] == identity and
            (item["personId"] not in available or not available_for_transfer(available[item["personId"]], item))]
        if any(item not in document["oneOffRequested"] for item in needed):
            raise WorkflowConflictError("A new weekday exception needs fresh restoration consent.")
        check_reviewed_exceptions(document, people, session=session, request_id=request_id, schedule_id=identity)
        grants = from_scopes(consent_scopes_for_schedule(document, identity), schedule_id=identity,
            source_version=value.version, request_id=request_id, proposal_digest=digest(document))
        proposed = correct_publication(value, {key: item["personId"] for key, item in changes[identity].items()},
            people=people, leaves=leaves, occupied=occupied, retained_weekdays=current_retentions(session, value), weekday_consents=grants,
            reason="Bilateral pre-start restoration", command_id=publications.child_command(command_id, identity),
            **ordinary_history_arguments(value.plan, final, exclude=value.identity, session=session))
        prepared.append(proposed)
    return tuple(prepared)


def record_restoration(session, request, *, actor_id, command_id, now):
    document = json.loads(request.document)
    obligation = session.get(ReciprocalObligationRecord, document["originalRequestId"])
    if obligation is None:
        return {}
    pending = session.get(MemberExchangeRecord, obligation.return_request_id) if obligation.return_request_id else None
    if pending and pending.status in ACTIVE:
        finish(session, pending, "INVALIDATED", actor_id=None, basis="bilateral_restoration", command_id=command_id,
            now=now, evidence={"cause": "original_cover_restored"})
    transition(session, obligation, "CANCELLED", "BILATERAL_RESTORATION_APPLIED", actor_id=actor_id,
        basis="validated_publication", command_id=command_id, now=now,
        evidence={"requestId": request.id, "proposalDigest": digest(document), "reviewedObligationVersion": document["obligationVersion"]})
    return {"obligationId": obligation.id, "obligationVersion": obligation.version}


def restoration_state(workflow, session, identity):
    """Private linked result; never rewrite the original APPLIED history."""
    request = session.scalar(related_requests(identity).order_by(MemberExchangeRecord.created_at.desc(), MemberExchangeRecord.id).limit(1))
    obligation = session.get(ReciprocalObligationRecord, identity)
    if request is None:
        if obligation and obligation.status == "CANCELLED":
            raise WorkflowConflictError("Restoration decision evidence is missing.")
        return None
    if request.status == "APPLIED":
        document = json.loads(request.document)
        check_new_consents(session, request, document)
        application = session.scalar(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == request.id,
            ExchangeEventRecord.version == request.version))
        command = session.get(OperationCommandRecord, application.command_id) if application else None
        result = json.loads(command.result_json) if command and command.status == "committed" else {}
        if (command is None or command.operation_type != "member_exchange_action" or result.get("id") != request.id
                or result.get("status") != "APPLIED" or result.get("proposalDigest") != digest(document)
                or result.get("version") != request.version or json.loads(application.evidence).get("application") != "APPLIED"
                or json.loads(application.evidence).get("publicationVersions") != result.get("publications")
                or {item["scheduleId"] for item in result.get("publications", [])} != set(document["restorationScheduleIds"])):
            raise WorkflowConflictError("Restoration differs from its committed publication receipt.")
        publications.backup_commands(workflow, session, result, parent_command=application.command_id)
        if obligation:
            decision = session.get(ReciprocalEventRecord, (identity, result.get("obligationVersion")))
            if (obligation.status != "CANCELLED" or not decision or decision.action != "BILATERAL_RESTORATION_APPLIED"
                    or decision.command_id != application.command_id or json.loads(decision.evidence).get("requestId") != request.id):
                raise WorkflowConflictError("The cancelled obligation lacks its restoration decision.")
    return {"id": request.id, "status": request.status, "version": request.version}


class MemberReversals(MemberExchanges):
    def _preview(self, session, identity, expected_version):
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("Provide the reviewed original request version.")
        if type(identity) is str and session.get(ReciprocalObligationRecord, identity) is not None:
            from nicegui_app.services.member_reciprocal import MemberReciprocal
            account, original = MemberReciprocal(self.portal)._obligation_request(session, identity)
            if original.version != expected_version:
                raise WorkflowConflictError("The reviewed original request changed.")
            ownership = parties(session, original)
            if ownership["blockers"]:
                raise WorkflowConflictError("A current party's verified account is unavailable; review account binding with the Head.")
            counterpart = next(value for value in ownership["accounts"] if value != account.id)
        else:
            account, original = self._request(session, identity, expected_version=expected_version)
            counterpart = original.recipient_id if account.id == original.applicant_id else original.applicant_id
        if session.scalar(related_requests(identity).where(MemberExchangeRecord.status.in_((*ACTIVE, "APPLIED"))).limit(1)):
            raise WorkflowConflictError("The original exchange already has an active or applied restoration.")
        first, obligation, legs = source_context(self.workflow, session, identity)
        recipient = session.get(MemberAccountRecord, counterpart)
        for party in (account, recipient):
            active_party(session, party.prefect_id, expected_id=party.id)
        before, after, ownership = restoration_assignments(self.workflow, session, first, obligation, legs)
        schedules = sorted({applied["scheduleId"] for _, _, applied in legs})
        current = tuple(self._publication(session, schedule) for schedule in schedules)
        by_id = {value.identity.value: value for value in current}
        for expected in before:
            actual = {**assignment(by_id[expected["scheduleId"]], seat(seat_value(expected))), "scheduleId": expected["scheduleId"]}
            if not same_assignment(expected, actual):
                raise WorkflowConflictError("The reviewed exchanged assignment changed; do not overwrite a newer correction.")
        revision, policy = self.portal._policy(session)
        timing = window(before, policy, self.workflow._now())
        if timing["closed"]:
            raise WorkflowConflictError("The pre-start restoration cutoff passed.")
        from nicegui_app.services.reciprocal_settlement import outcome_values
        outcomes = outcome_values(session, obligation) if obligation else {}
        value = {"kind": "REVERSAL", "scheduleId": first.schedule_id,
            "publicationVersion": by_id[first.schedule_id].version, "before": before, "after": after,
            "parties": [account.prefect_id, recipient.prefect_id], "originalRequestId": identity,
            "originalRequestVersion": first.version, "obligationVersion": obligation.version if obligation else None,
            "ownershipVersion": ownership["version"] if ownership else 0,
            "currentReturnRestoration": any(document.get("kind") == "RECIPROCAL_RECONFIRM" for _, document, _ in legs),
            "obligationStatus": obligation.status if obligation else None,
            "obligationException": outcomes.get("exception"),
            "restorationSources": [{"requestId": request.id, "digest": digest(document), "version": applied["version"], "scheduleId": applied["scheduleId"]}
                for request, document, applied in legs], "restorationScheduleIds": schedules,
            "reviewedPublications": [{"scheduleId": item.identity.value, "version": item.version} for item in current],
            "oneOffRequested": [], "policyRevision": revision, "review": timing["review"],
            "initialEmergency": timing["emergency"], "applicationMode": policy.application_mode,
            "ordinaryCutoff": utc(timing["ordinaryCutoff"]), "finalCutoff": utc(timing["finalCutoff"]),
            "replyTimeoutSeconds": policy.reply_timeout_seconds if policy.reply_timeout_enabled else None}
        _, scopes = receiving_scopes(value)
        for publication in current:
            people, _, _ = self.workflow._publication_inputs(session, publication.plan, exclude=publication.identity)
            available = {person.id: person for person in people}
            requested = [item for item in scopes if item["scheduleId"] == publication.identity.value and
                (item["personId"] not in available or not available_for_transfer(available[item["personId"]], item))]
            for field, items in reviewed_exceptions(requested, people).items():
                value.setdefault(field, []).extend(items)
        proposed = prepare_reversal(self.workflow, session, current, value,
            request_id="00000000-0000-0000-0000-000000000000", command_id="restoration-preview")
        from roster_core.member_workload import with_workload, assignment_weight
        value = with_workload(value, weight_for_assignment=lambda item: assignment_weight(by_id[item['scheduleId']].plan, item))
        return {**value, "fingerprint": digest([value, [encode_publication(item) for item in proposed]])}, account, recipient

    def preview(self, identity, *, expected_version):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, identity, expected_version)[0]

    def submit(self, identity, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id, one_off_confirmed=False):
        self.portal._guard()
        command_id, explanation = normalize_command_id(command_id), reason(request_reason)
        if confirmed is not True:
            raise ValueError("Explicitly consent to this exact restoration and invite the reviewed current counterpart.")
        def perform(session):
            preview, account, recipient = self._preview(session, identity, expected_version)
            if preview["fingerprint"] != preview_fingerprint:
                raise WorkflowConflictError("Restoration inputs changed; review again before consenting.")
            return self._record_submission(session, account, recipient, preview, explanation, command_id, one_off_confirmed)
        return self.portal._observed_command("member_exchange_submitted", command_id,
            {"kind": "REVERSAL", "originalRequestId": identity, "expectedVersion": expected_version,
                "preview": preview_fingerprint, "reason": explanation, "confirmed": confirmed, "oneOffConfirmed": one_off_confirmed}, perform)
