"""Current inbox review affordances in the caller's authorized read snapshot.

These are navigation/review meanings, never a grant or a promise that a later
write can commit. Read/archive flags and historical event labels do not decide
who must act. This module opens no sessions and invokes no command or writer.
"""
import hashlib
import json
from collections.abc import Mapping
from uuid import UUID
from itertools import islice

from sqlalchemy import select, tuple_
from roster_core.publication import PublicationError
from nicegui_app.persistence.models import (
    AvailabilityReductionRecord, ExchangeEventRecord, MemberExchangeRecord,
    MemberNotificationRecord, OperationCommandRecord, PersonNoticeRecord,
    ReciprocalObligationRecord,
)
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.member_exchange_timing import pending_transition
from nicegui_app.services.member_request_actions import request_actions
from nicegui_app.services.obligation_ownership import parties
from nicegui_app.services.workflow_types import WorkflowConflictError


def _projection(required=False, reason="informational", *, status=None, href=None):
    value = {"needsAction": required, "needsActionReason": reason}
    if status is not None:
        value["actionStatus"] = status
    if required and href is not None:
        value["actionHref"] = href
    return value


def _uuid(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError("A canonical notification source identity is required.")
    return value


def _event_id(command, kind, reference=None):
    return hashlib.sha256(json.dumps([command, kind, reference], ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()


def _active(actor, instant):
    member = actor.membership
    return bool(member is not None and member.active and member.team_id == "study_prefects"
        and member.starts_on <= instant.membership_date < member.ends_before)


def _exchange(portal, session, actor, instant, request, *, head=False):
    if not head and not _active(actor, instant):
        return _projection(reason="membership_inactive")
    participant = actor.account.id in (request.applicant_id, request.recipient_id)
    if not head and not participant:
        return _projection(reason="source_not_readable")
    reader = portal._exchange_actions()
    value = reader._output(request, actor.account)
    actions = request_actions(value, head=head)
    # Withdrawal is optional; WAITING_RECIPIENT does not ask the proposer to reply.
    meaningful = [action for action in actions if action != "withdraw"]
    if not meaningful:
        if participant and request.status == "NEEDS_RECONFIRMATION":
            return _projection(True, "exchange_review_needed", status=request.status,
                href="/members/exchanges/" + _uuid(request.id))
        return _projection(status=request.status)
    destination = ("/members/head/exchanges/" if "approve" in meaningful else "/members/exchanges/") + _uuid(request.id)
    reason = ("exchange_response_required" if "accept" in meaningful else
        "exchange_head_review_required" if "approve" in meaningful else "exchange_application_required")
    reply_cutoff = request.reply_deadline if "accept" in meaningful else None
    action_deadline = None
    if reply_cutoff is not None and instant.utc_now >= reply_cutoff:
        reason = "exchange_review_needed_deadline"
    else:
        try:
            document, _, policy, timing = reader._live(session, request)
            final_cutoff = timing.get("finalCutoff")
            if timing["closed"]:
                reason = "exchange_review_needed_deadline"
            elif (final_cutoff != request.final_deadline
                    or pending_transition(session, request, document, policy, timing) is not None):
                reason = "exchange_review_needed_context"
            else:
                # Keep the review cue after changes such as a verified extension,
                # while still showing the cutoff that governs the same action.
                if request.needs_recheck:
                    reason = "exchange_review_needed_context"
                applicable = [(value, kind) for value, kind in
                              ((reply_cutoff, "reply"), (final_cutoff, "final")) if value is not None]
                if ("accept" in meaningful and not document.get("initialEmergency", True)
                        and policy.pending_boundary == "STOP_FOR_RECONFIRMATION" and timing.get("ordinaryCutoff")):
                    applicable.append((timing["ordinaryCutoff"], "reply"))
                if applicable:
                    from nicegui_app.services.member_display_time import school_deadlines
                    cutoff, kind = min(applicable, key=lambda entry: entry[0])
                    utc = cutoff.isoformat(timespec="microseconds") + "Z"
                    zone = instant.policy.timezone or "UTC"
                    local = school_deadlines(zone, reply=utc, final=None)["reply"]
                    action_deadline = dict(utc=utc, local=local, zone=zone, kind=kind)
        except (ValueError, WorkflowConflictError, PublicationError):
            reason = "exchange_review_needed_context"
    result = _projection(True, reason, status=request.status, href=destination)
    result["actionProposalKind"] = value["proposal"].get("kind") or "DIRECT"
    if action_deadline is not None:
        result["actionDeadline"] = action_deadline
    return result


def _reciprocal(portal, session, actor, instant, first):
    if not _active(actor, instant):
        return _projection(reason="membership_inactive")
    obligation = session.get(ReciprocalObligationRecord, first.id)
    if obligation is None:
        raise WorkflowConflictError("The notification obligation source is missing.")
    ownership = parties(session, first)
    if not any(person == actor.person.id and account == actor.account.id
            for person, account in zip(ownership["people"], ownership["accounts"])):
        return _projection(reason="source_not_readable")
    href = "/members/reciprocal/" + _uuid(first.id)
    try:
        value = portal._reciprocal_actions()._obligation_output(session, obligation, first, actor.account)
    except (ValueError, WorkflowConflictError, PublicationError):
        return _projection(True, "reciprocal_review_needed_context", status=obligation.status, href=href)
    if value["status"] in {"FULFILLED", "WAIVED", "CANCELLED", "RETURN_EFFECTIVE"}:
        return _projection(status=value["status"])
    if value["returnRequestId"] and value["returnRequestReadable"]:
        returning = session.get(MemberExchangeRecord, value["returnRequestId"])
        if returning is None:
            raise WorkflowConflictError("The current return request is missing.")
        response = _exchange(portal, session, actor, instant, returning)
        if response["needsAction"]:
            return response
    if value["canReconfirmReturn"]:
        return _projection(True, "reciprocal_reconfirmation_required", status=value["status"],
            href=href + "/confirm-return")
    if value["role"] == "entitled" and (value["canReproposeReturn"] or (
            not value["returnRequestId"] and not value["returnArrangement"]
            and value["status"] in {"WAITING_RETURN", "NEEDS_COORDINATION", "UNFULFILLED"})):
        try:
            portal._return_actions()._context(session, first.id, require_entitled=True)
        except (ValueError, WorkflowConflictError, PublicationError):
            return _projection(True, "reciprocal_review_needed_context", status=value["status"], href=href)
        return _projection(True, "reciprocal_return_proposal_required", status=value["status"], href=href + "/return")
    return _projection(status=value["status"])


def _availability_submission(command):
    return command.operation_type in {"member_availability_submitted", "member_dated_availability_submitted"}


def _person(portal, session, actor, instant, notice, *, source_command, events):
    command = source_command
    if command is None or command.status != "committed":
        raise WorkflowConflictError("A person notification needs its committed source command.")
    if _availability_submission(command):
        receipt = portal._workflow._decode_operation_receipt(command.result_json)
        identity = receipt.get("requestId")
        if identity is None:
            return _projection()
        record = session.get(AvailabilityReductionRecord, _uuid(identity))
        if record is None or record.command_id != notice.command_id:
            raise WorkflowConflictError("The availability notification source differs from its receipt.")
        # Head selected kind is availability_review_required; the writer hashes
        # its original base kind for every recipient, including the Head.
        if notice.event_id != _event_id(notice.command_id, "availability_reduction_pending"):
            raise WorkflowConflictError("The availability notification reference is inconsistent.")
        if notice.kind not in {"availability_reduction_pending", "availability_review_required"}:
            raise WorkflowConflictError("The availability notification kind differs from its producer.")
        if notice.kind == "availability_review_required":
            availability = portal._availability_actions()
            if record.status != "pending":
                try:
                    availability._head_request(session, record.id)
                except PermissionError:
                    return _projection(reason="head_authority_required")
                return _projection(status=record.status)
            href = f"/members/head/availability/requests/{record.id}"
            try:
                availability._request(session, record.id, record.version, head=True)
            except PermissionError:
                return _projection(reason="head_authority_required")
            except (ValueError, WorkflowConflictError):
                return _projection(True, "availability_review_needed_context", status=record.status, href=href)
            return _projection(True, "availability_head_review_required", status=record.status, href=href)
        if not _active(actor, instant):
            return _projection(reason="membership_inactive")
        if record.prefect_id != actor.person.id:
            return _projection(reason="source_not_readable")
        return _projection(status=record.status)
    matching = []
    for event in events:
        if type(event.version) is not int or not 1 <= event.version <= 2**63 - 1:
            raise WorkflowConflictError("The exchange notification event version is invalid.")
        identity = _uuid(event.request_id)
        if notice.event_id == _event_id(notice.command_id, notice.kind, [identity, event.version]):
            matching.append(event)
    if len(matching) > 1 or (not matching and notice.kind in {
            "exchange_review_required", "exchange_publication_pending",
            "team_arrangement_changed", "exchange_deadline_extended"}):
        raise WorkflowConflictError("The Head notification lacks an exact exchange event reference.")
    if not matching:
        return _projection()
    identity = _uuid(matching[0].request_id)
    if session.get(MemberExchangeRecord, identity) is None:
        raise WorkflowConflictError("The exchange notification source is missing.")
    try:
        _, request = portal._exchange_actions()._request(session, identity, head=True)
    except PermissionError:
        return _projection(reason="head_authority_required")
    return _exchange(portal, session, actor, instant, request, head=True)


_BATCH_SIZE = 20


def _batch_sources(session, actor, items):
    """Load only queryable own base rows; domain errors stay in item order."""
    person_ids, member_keys = set(), set()
    for item in items:
        try:
            if not isinstance(item, Mapping):
                continue
            scope, identity, version = item["scope"], item["requestId"], item["version"]
            if type(version) is not int or not 1 <= version <= 2**63 - 1:
                continue
            if scope == "person":
                if (version == 1 and type(identity) is str and len(identity) == 64
                        and all(char in "0123456789abcdef" for char in identity)):
                    person_ids.add(identity)
            elif scope in {"exchange", "reciprocal"}:
                member_keys.add((scope, _uuid(identity), version))
        except Exception:
            # The original per-item validation below raises its original error.
            continue
    people, commands, notices, exchanges_by_id = {}, {}, {}, {}
    if person_ids:
        rows = session.scalars(select(PersonNoticeRecord).where(
            PersonNoticeRecord.person_id == actor.person.id, PersonNoticeRecord.event_id.in_(person_ids))).all()
        people = {row.event_id: row for row in rows}
        command_ids = {row.command_id for row in rows}
        if command_ids:
            commands = {row.command_id: row for row in session.scalars(select(OperationCommandRecord).where(
                OperationCommandRecord.command_id.in_(command_ids))).all()}
    if member_keys:
        rows = session.scalars(select(MemberNotificationRecord).where(
            MemberNotificationRecord.account_id == actor.account.id,
            tuple_(MemberNotificationRecord.scope, MemberNotificationRecord.request_id,
                   MemberNotificationRecord.version).in_(member_keys))).all()
        notices = {(row.scope, row.request_id, row.version): row for row in rows}
        request_ids = {row.request_id for row in rows}
        if request_ids:
            exchanges_by_id = {row.id: row for row in session.scalars(select(MemberExchangeRecord).where(
                MemberExchangeRecord.id.in_(request_ids))).all()}
    return people, commands, notices, exchanges_by_id


def current_actions(portal, session, actor, items):
    """Annotate ALL own rows before root counts/pages its Needs action filter.

    The caller owns a consistent read and resolves actor with require_team=False.
    No archive/read filter is applied here. Invalid source evidence raises; it is
    never silently reported as a complete empty actionable set.
    """
    instant = member_business_time(session)
    result, seen = [], set()
    iterator = iter(items)
    while batch := list(islice(iterator, _BATCH_SIZE)):
        people, commands, notices, exchanges_by_id = _batch_sources(session, actor, batch)
        # Only commands behind this actor's own notices. Keep per-notice proof checks below.
        event_groups = {key: [] for key, command in commands.items()
                        if command.status == "committed" and not _availability_submission(command)}
        if event_groups:
            for event in session.scalars(select(ExchangeEventRecord).where(
                    ExchangeEventRecord.command_id.in_(tuple(event_groups)))).all():
                event_groups[event.command_id].append(event)
        for item in batch:
            if not isinstance(item, Mapping):
                raise ValueError("Choose typed inbox rows.")
            scope, identity, version = item["scope"], item["requestId"], item["version"]
            key = scope, identity, version
            if (scope not in {"exchange", "reciprocal", "person"} or type(version) is not int
                    or not 1 <= version <= 2**63 - 1 or key in seen):
                raise ValueError("Choose each exact notification once.")
            seen.add(key)
            if scope == "person":
                if (version != 1 or type(identity) is not str or len(identity) != 64
                        or any(char not in "0123456789abcdef" for char in identity)):
                    raise ValueError("Choose the exact person notification.")
                notice = people.get(identity)
                if notice is None:
                    raise PermissionError("The notification is not addressed to this person.")
                projection = _person(portal, session, actor, instant, notice,
                    source_command=commands.get(notice.command_id), events=event_groups.get(notice.command_id, ()))
            else:
                _uuid(identity)
                notice = notices.get(key)
                if notice is None:
                    raise PermissionError("The notification is not addressed to this account.")
                request = exchanges_by_id.get(identity)
                if request is None:
                    raise WorkflowConflictError("The notification request source is missing.")
                projection = (_exchange(portal, session, actor, instant, request) if scope == "exchange"
                    else _reciprocal(portal, session, actor, instant, request))
            result.append({**item, **projection})
    return result
