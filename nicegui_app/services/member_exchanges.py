"""Exact bilateral regular exchanges on MemberPortal and immutable publications.

No member receives the administrative workflow. One-off weekday consent binds
each receiver's exact duty; reciprocal legs are not inferred from this consent.
"""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from datetime import date, datetime, timedelta
import hashlib
import json
from uuid import uuid4

from sqlalchemy import and_, func, or_, select
from roster_core.command_identity import normalize_command_id
from roster_core.exchange_time import window
from roster_core.publication import PublicationError, correct_publication, encode_publication
from roster_core.weekday_consent import from_scopes
from nicegui_app.persistence.member_exchanges import (ACTIVE, assignment, encoded, event, finish, mark_recheck_schedules,
    reservation_key, reservation_party)
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.member_authority import head_basis
from nicegui_app.persistence.models import (ExchangeEventRecord, ExchangeReservationRecord,
    MemberAccountRecord, MemberExchangeRecord)
from nicegui_app.services import member_availability_coordination as publications
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.member_display_time import exchange_deadlines
from nicegui_app.services.member_exchange_timing import recipient_stop_time
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.member_exchange_validation import (
    seat, seat_value, requested_weekdays, reviewed_exceptions, active_party, regular_publication, live_exchange, proposed_correction)


class ExchangeRequestVersionConflict(WorkflowConflictError):
    """The exact exchange request has advanced past the reviewed version."""


HEAD_REVIEW_GROUPS = {
    "swap": ("DIRECT",),
    "cover": ("ONE_WAY_COVER", "RECIPROCAL_COVER"),
    "return": ("RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN", "RECIPROCAL_RECONFIRM", "RECIPROCAL_WAIVER"),
    "other": (),
}
HEAD_QUEUE_PHASES = {"review": "WAITING_HEAD", "apply": "AWAITING_PUBLICATION"}


def _stored_kind():
    return func.coalesce(func.json_extract(MemberExchangeRecord.document, "$.kind"), "DIRECT")


def _review_group(kind):
    return next((group for group, kinds in HEAD_REVIEW_GROUPS.items() if kind in kinds), "other")


def head_exchange_totals(session, year):
    status, kind = MemberExchangeRecord.status, _stored_kind()
    review = dict.fromkeys(HEAD_REVIEW_GROUPS, 0)
    application = 0
    rows = session.execute(select(status, kind, func.count()).where(
        exchange_year_scope(year), status.in_(tuple(HEAD_QUEUE_PHASES.values()))).group_by(status, kind))
    for phase, request_kind, count in rows:
        if phase == HEAD_QUEUE_PHASES["review"]:
            review[_review_group(request_kind)] += count
        else:
            application += count
    return review, application


def display_assignment(publication, item):
    """Decorate a read projection; canonical consent assignments stay unchanged."""
    from nicegui_app.services.dated_document import service_display_fields
    return {**item, **service_display_fields(publication.plan, seat(seat_value(item)))}


def display_proposal(workflow, session, value):
    """Names come from the reviewed immutable version, never the live policy."""
    from roster_core.publication import PublicationId
    items = (*value.get("before", ()), *value.get("after", ()))
    if not items:
        return value
    from nicegui_app.services.dated_document import service_display_fields, service_label_maps
    if value.get('draftId') and value.get('draftVersion'):
        plans = {None: workflow._read_dated_draft(session, value['draftId'], value['draftVersion']).draft}
        default_identity = None
    elif value.get('scheduleId') and value.get('publicationVersion'):
        default_identity = value['scheduleId']
        versions = {default_identity: value['publicationVersion']}
        versions.update((item['scheduleId'], item['version']) for item in value.get('reviewedPublications', ()))
        plans = {identity: workflow._read_publication(session, PublicationId(identity), version).plan
                 for identity, version in versions.items()}
    else:
        return value
    labels = {}
    for plan in plans.values():
        for field, names in service_label_maps(plan).items():
            labels.setdefault(field, {}).update(names)
    return {**value, **labels,
            **{field: [{**item, **service_display_fields(plans[item.get('scheduleId', default_identity)],
                                                       seat(seat_value(item)))} for item in value.get(field, ())]
               for field in ("before", "after")}}


def exchange_year_scope(year):
    """Study duty sources, including the original obligation and every reversal leg."""
    from nicegui_app.services.study_exception_scope import duty_sources_in_year
    drafts, publications_in_year = duty_sources_in_year(year)
    request = MemberExchangeRecord
    source = or_(request.schedule_id.in_(publications_in_year), request.draft_id.in_(drafts))
    original = func.json_extract(request.document, "$.obligationId")
    source_requests = select(request.id).where(source).correlate(None)
    reversal_legs = func.json_each(request.document, "$.restorationScheduleIds").table_valued("value")
    outside_leg = select(1).select_from(reversal_legs).where(
        ~reversal_legs.c.value.in_(publications_in_year)).correlate(request).exists()
    superseded = func.json_extract(request.document, "$.supersedesReturn.scheduleId")
    return and_(source, or_(original.is_(None), original.in_(source_requests)), ~outside_leg,
                or_(superseded.is_(None), superseded.in_(publications_in_year)))


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def reason(value, *, required=True):
    if type(value) is str:
        note = value.strip()
        if (note or not required) and len(note) <= 1000:
            return note
    raise ValueError("Provide a reason of 1–1000 characters." if required else "A reason may contain at most 1000 characters.")


def utc(value):
    return value.isoformat(timespec="seconds") + "Z" if value else None


def own_weekday_scopes(document, party, confirmed):
    if type(confirmed) is not bool:
        raise ValueError("Choose an explicit one-off weekday consent.")
    own = [item for item in document.get("oneOffRequested", ()) if item["party"] == party]
    if own and not confirmed:
        raise ValueError("Explicitly consent to your exact one-off weekday assignment before continuing.")
    if confirmed and not own:
        raise ValueError("There is no requested one-off assignment for this party to consent to.")
    return own


class MemberExchanges:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    @staticmethod
    def _party(session, person_id):
        return active_party(session, person_id)

    def _publication(self, session, identity):
        return regular_publication(self.workflow, session, identity)

    def choices(self, identity, source, *, expected_version=None):
        self.portal._guard()
        source = seat(source)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            account, person = self.portal._account(session)
            current = self._publication(session, identity)
            if expected_version is not None and (type(expected_version) is not int or expected_version != current.version):
                raise WorkflowConflictError("The roster changed; enter from your current duty.")
            own = assignment(current, source)
            if own["personId"] != person.id:
                raise PermissionError("Only your own assignment may start a request.")
            claims = {(item.duty_date, item.business, item.seat_index) for item in session.scalars(
                select(ExchangeReservationRecord).where(ExchangeReservationRecord.schedule_id == identity))}
            if (source.duty_date, source.business.value, source.seat_index) in claims:
                raise WorkflowConflictError("This assignment already has an exchange request.")
            _, policy = self.portal._policy(session)
            if not policy.missing_for("exchange") and window([own], policy, self.workflow._now())["closed"]:
                raise WorkflowConflictError("The final application cutoff passed.")
            active = set(session.scalars(select(MemberAccountRecord.prefect_id).where(MemberAccountRecord.status == "active")))
            from roster_core.assist_seats import plan_policy, plan_rotation, seat_role_allowed
            # Both sides receive a new duty in a swap. The published seats stay visible on the roster.
            directory = {item.id: item for item in self.workflow._active_prefects(
                session, dates=current.plan.schedule.dates, exclude_paused=True)}
            source_policy = plan_policy(current.plan, source.duty_date)
            source_rotation = plan_rotation(current.plan, source.duty_date)
            def qualified_target(cell):
                applicant, recipient = directory.get(person.id), directory.get(cell.prefect_id)
                return (applicant is not None and recipient is not None
                    and seat_role_allowed(recipient, source, source_rotation, source_policy)
                    and seat_role_allowed(applicant, cell.key, plan_rotation(current.plan, cell.key.duty_date),
                        plan_policy(current.plan, cell.key.duty_date)))
            return {"scheduleId": identity, "version": current.version, "source": display_assignment(current, own),
                "targets": [{**display_assignment(current, assignment(current, cell.key)), "reserved": (cell.key.duty_date, cell.key.business.value, cell.key.seat_index) in claims}
                    for cell in current.plan.cells if cell.state == "assigned" and cell.prefect_id != person.id
                    and cell.prefect_id in active and qualified_target(cell)]}

    def _propose(self, session, account, person, identity, source, target, expected_version):
        current = self._publication(session, identity)
        if type(expected_version) is not int or current.version != expected_version:
            raise WorkflowConflictError("The roster changed; review its current assignments.")
        before = [assignment(current, source), assignment(current, target)]
        if before[0]["personId"] != person.id:
            raise PermissionError("Only your own assignment may start a request.")
        if before[1]["personId"] == person.id or source == target:
            raise ValueError("Choose two different members' assigned duties.")
        recipient = self._party(session, before[1]["personId"])
        revision, policy = self.portal._policy(session)
        timing = window(before, policy, self.workflow._now())
        if timing["closed"]:
            raise WorkflowConflictError("The final application cutoff has passed.")
        people, leaves, occupied = self.workflow._publication_inputs(session, current.plan, exclude=current.identity)
        scopes = requested_weekdays(before, people)
        # Conditional preview only. These placeholder identities cannot pass
        # persistence's committed request/event proof check.
        hypothetical = from_scopes(scopes, schedule_id=identity, source_version=current.version,
            request_id="00000000-0000-0000-0000-000000000000", proposal_digest="0"*64)
        proposed = correct_publication(current, {source: before[1]["personId"], target: person.id},
            people=people, leaves=leaves, occupied=occupied, retained_weekdays=current_retentions(session, current),
            weekday_consents=hypothetical, reason="Read-only bilateral exchange proposal", command_id="exchange-preview", **ordinary_history_arguments(current.plan, self.workflow._current_publications(session), exclude=current.identity, session=session))
        value = {"scheduleId": identity, "publicationVersion": current.version, "policyRevision": revision,
            "before": before, "after": [assignment(proposed, source), assignment(proposed, target)], **reviewed_exceptions(scopes, people),
            "initialEmergency": timing["emergency"], "review": timing["review"], "applicationMode": policy.application_mode,
            "selfServicePolicyVersion": policy.self_service_version,
            "finalCutoff": utc(timing["finalCutoff"]), "ordinaryCutoff": utc(timing["ordinaryCutoff"]),
            "replyTimeoutSeconds": policy.reply_timeout_seconds if policy.reply_timeout_enabled else None}
        from roster_core.member_workload import with_workload, assignment_weight
        value = with_workload(value, weight_for_assignment=lambda item: assignment_weight(current.plan, item))
        return {**value, "fingerprint": digest([value, encode_publication(proposed)])}, recipient

    def preview(self, identity, source, target, *, expected_version):
        self.portal._guard()
        source, target = seat(source), seat(target)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            account, person = self.portal._account(session)
            value = self._propose(session, account, person, identity, source, target, expected_version)[0]
            return display_proposal(self.workflow, session, value)

    @staticmethod
    def _claim(session, request, item):
        from nicegui_app.persistence.member_exchanges import reservation_model, mark_recheck_drafts
        key = reservation_key(request, item)
        model = reservation_model(request)
        existing = session.get(model, key)
        if existing is not None:
            if existing.request_id != request.id:
                raise WorkflowConflictError("That assignment is reserved by another active request.")
            return
        session.add(model(**{"draft_id" if request.draft_id else "schedule_id": key[0]}, duty_date=key[1], business=key[2], seat_index=key[3], request_id=request.id))
        session.flush()
        (mark_recheck_drafts if request.draft_id else mark_recheck_schedules)(session, {key[0]}, exclude=request.id)

    def submit(self, identity, source, target, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id, one_off_confirmed=False):
        self.portal._guard()
        command_id = normalize_command_id(command_id)
        if confirmed is not True:
            raise ValueError("Explicitly confirm your exact proposed exchange.")
        source, target = seat(source), seat(target)
        request_reason = reason(request_reason)
        def action(session):
            account, person = self.portal._account(session)
            preview, recipient = self._propose(session, account, person, identity, source, target, expected_version)
            if preview["fingerprint"] != preview_fingerprint:
                raise WorkflowConflictError("The reviewed inputs changed; preview again before consenting.")
            return self._record_submission(session, account, recipient, preview, request_reason, command_id, one_off_confirmed)
        return self.portal._observed_command("member_exchange_submitted", command_id,
            {"schedule": identity, "source": source.value, "target": target.value, "expectedVersion": expected_version,
                "preview": preview_fingerprint, "reason": request_reason, "confirmed": confirmed,
                "oneOffConfirmed": one_off_confirmed}, action)

    def _record_submission(self, session, account, recipient, preview, request_reason, command_id, one_off_confirmed=False):
        own_scopes = own_weekday_scopes(preview, "applicant", one_off_confirmed)
        now = self.workflow._now()
        request = MemberExchangeRecord(id=str(uuid4()), schedule_id=preview.get("scheduleId"), draft_id=preview.get("draftId"), applicant_id=account.id,
            recipient_id=recipient.id, policy_revision=preview["policyRevision"], document=encoded({**preview, "reason": request_reason}),
            status="WAITING_RECIPIENT", version=1, created_at=now, updated_at=now, command_id=command_id,
            final_deadline=datetime.fromisoformat(preview["finalCutoff"].removesuffix("Z")) if preview["finalCutoff"] is not None else None,
            reply_deadline=now + timedelta(seconds=preview["replyTimeoutSeconds"]) if preview["replyTimeoutSeconds"] else None)
        session.add(request)
        session.flush()
        for index, item in enumerate(preview["before"]):
            if reservation_party(preview, index) == "applicant":
                self._claim(session, request, item)
        event(session, request, "SUBMITTED", membership_date=member_business_time(session).membership_date, actor_id=account.id, basis="member_consent", command_id=command_id,
            now=now, evidence={"proposalDigest": digest(json.loads(request.document)), "oneOffConsent": own_scopes})
        return self._output(request, account)

    @staticmethod
    def _output(request, account):
        return {"id": request.id, "version": request.version, "status": request.status,
            "policyRevision": request.policy_revision,
            "proposalDigest": digest(json.loads(request.document)),
            "role": "applicant" if account.id == request.applicant_id else "recipient" if account.id == request.recipient_id else "head",
            "proposal": json.loads(request.document), "replyDeadline": utc(request.reply_deadline),
            "effectiveFinalDeadline": utc(request.final_deadline),
            "createdAt": utc(request.created_at), "updatedAt": utc(request.updated_at)}

    def _read_output(self, request, account, timezone, session, stop, now, *, detail=False):
        result = self._output(request, account)
        result["proposal"] = display_proposal(self.workflow, session, result["proposal"])
        display = result["displayTime"] = exchange_deadlines(timezone, result, stop)
        if request.status == "WAITING_RECIPIENT":
            # A timeout ends all decisions. After a policy cutoff the recipient can
            # still decline and the applicant can still withdraw until settlement.
            if request.reply_deadline is not None and now >= request.reply_deadline:
                display["replyClosed"] = "timeout"
            elif ((request.final_deadline is not None and now >= request.final_deadline)
                  or (stop and now >= datetime.fromisoformat(stop.removesuffix("Z")))):
                display["replyClosed"] = "cutoff"
        if request.needs_recheck and request.status in ACTIVE and not display.get("replyClosed"):
            # Avoid planning up to twenty publication changes on a list read.
            if not detail:
                result["recheck"] = "pending"
            else:
                from nicegui_app.services.member_exchange_jobs import recheck_pending
                try:
                    recheck_pending(self.workflow, session, request)
                except (ValueError, WorkflowConflictError, PublicationError):
                    result["recheck"] = "changed"
        return result

    def _request(self, session, identity, *, head=False, expected_version=None):
        if head:
            actor, year = self.portal._study_head(session)
            account = actor.account
            request = session.scalar(select(MemberExchangeRecord).where(
                MemberExchangeRecord.id == identity, exchange_year_scope(year))) if type(identity) is str else None
        else:
            account, _ = self.portal._account(session)
            request = session.get(MemberExchangeRecord, identity) if type(identity) is str else None
        if request is None or (not head and account.id not in (request.applicant_id, request.recipient_id)):
            raise PermissionError("This request is not available to this identity.")
        if expected_version is not None and (type(expected_version) is not int or expected_version != request.version):
            message = "Review the latest request before deciding."
            if type(expected_version) is int and request.version > expected_version:
                raise ExchangeRequestVersionConflict(message)
            raise WorkflowConflictError(message)
        return account, request

    def page(self, *, page=1, head=False, review_only=False, phase="", group=""):
        self.portal._guard()
        if type(page) is not int or not 1 <= page <= 2**31-1:
            raise ValueError("Choose a positive page.")
        if type(review_only) is not bool or (review_only or phase or group) and not head:
            raise PermissionError("Team review requires current Study work access.")
        if type(phase) is not str or phase and phase not in HEAD_QUEUE_PHASES:
            raise ValueError("Select a supported review phase.")
        if type(group) is not str or group and group not in HEAD_REVIEW_GROUPS:
            raise ValueError("Select a supported request group.")
        if review_only:
            phase = "review"
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            query = select(MemberExchangeRecord)
            if head:
                actor, year = self.portal._study_head(session)
                account = actor.account
                query = query.where(exchange_year_scope(year))
                if phase:
                    query = query.where(MemberExchangeRecord.status == HEAD_QUEUE_PHASES[phase])
                if group:
                    kind = _stored_kind()
                    kinds = HEAD_REVIEW_GROUPS[group]
                    query = query.where(kind.in_(kinds) if kinds else kind.not_in(
                        tuple(item for known in HEAD_REVIEW_GROUPS.values() for item in known)))
            else:
                account, _ = self.portal._account(session)
                query = query.where(or_(MemberExchangeRecord.applicant_id == account.id, MemberExchangeRecord.recipient_id == account.id))
            total = session.scalar(select(func.count()).select_from(query.subquery()))
            pages = max(1, (total+19)//20)
            page = min(page, pages)
            records = session.execute(query.add_columns(recipient_stop_time()).order_by(
                MemberExchangeRecord.created_at.desc(), MemberExchangeRecord.id).offset((page-1)*20).limit(20))
            _, policy = self.portal._policy(session)
            now = self.workflow._now()
            return {"page": page, "pages": pages, "total": total,
                    "items": [self._read_output(item, account, policy.timezone, session, stop, now) for item, stop in records]}

    def detail(self, identity, *, head=False):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            account, request = self._request(session, identity, head=head)
            _, policy = self.portal._policy(session)
            from nicegui_app.services.member_reversals import restoration_state
            restoration = restoration_state(self.workflow, session, identity) if json.loads(request.document).get("kind") in {None, "DIRECT", "ONE_WAY_COVER", "RECIPROCAL_COVER"} else None
            if head and restoration is not None:
                self._request(session, restoration["id"], head=True)
            events = session.scalars(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == identity).order_by(ExchangeEventRecord.version))
            exception = retire = False
            fresh_target = None
            if head:
                from nicegui_app.services.system_occupancy import RETURN_DISPOSITIONS, request_exception_stage
                actor, _ = self.portal._study_head(session)
                if actor.global_grant and self.portal._study_scope.selection:
                    exception = request_exception_stage(session, request)
                    if json.loads(request.document).get("kind") in RETURN_DISPOSITIONS:
                        retire = request.status in ACTIVE
                        fresh_target = {"draftId": request.draft_id, "scheduleId": request.schedule_id}
            stop = session.scalar(select(recipient_stop_time()).where(
                MemberExchangeRecord.id == identity)) if request.status == "WAITING_RECIPIENT" else None
            return {**self._read_output(request, account, policy.timezone, session, stop, self.workflow._now(), detail=True),
                "administrativeExceptionAvailable": exception,
                "administrativeRetirementAvailable": retire, "administrativeFreshTarget": fresh_target,
                "restoration": restoration, "events": [{"version": item.version, "action": item.action,
                "basis": item.actor_basis, "createdAt": utc(item.created_at), "evidence": json.loads(item.evidence)} for item in events]}

    def _live(self, session, request):
        return live_exchange(self.workflow, session, request)

    def _expired(self, session, request, *, command_id, now):
        if request.status == "WAITING_RECIPIENT" and request.reply_deadline is not None and now >= request.reply_deadline:
            finish(session, request, "EXPIRED", actor_id=None, basis="reply_deadline", command_id=command_id, now=now,
                evidence={"deadline": utc(request.reply_deadline), "processedAt": utc(now)})
            return True
        return False

    def act(self, identity, *, expected_version, action, proposal_digest, confirmed, decision_reason, command_id, one_off_confirmed=False, draft_review=None):
        self.portal._guard()
        command_id = normalize_command_id(command_id)
        if action not in {"accept", "decline", "withdraw", "approve", "reject", "apply"} or confirmed is not True:
            raise ValueError("Choose and explicitly confirm a request action.")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("Provide the reviewed request version.")
        if type(one_off_confirmed) is not bool or (action != "accept" and one_off_confirmed):
            raise ValueError("Only the recipient accepting may add their own one-off consent.")
        head = action in {"approve", "reject"}
        decision_reason = reason(decision_reason, required=False) if head else ""
        if draft_review is not None:
            from nicegui_app.services.dated_draft_types import draft_identity, draft_version
            if not head or type(draft_review) is not tuple or len(draft_review) != 2:
                raise ValueError("Only Head decisions can bind a reviewed publication draft.")
            draft_identity(draft_review[0])
            draft_version(draft_review[1])

        def authorize_head(session):
            _, request = self._request(session, identity, head=True)
            if draft_review is not None and (request.draft_id != draft_review[0]
                    or json.loads(request.document).get("kind") != "DRAFT_RECIPROCAL_RETURN"):
                raise PermissionError("The request is outside the reviewed draft.")

        prepared = ()
        precommit_cutoff = None
        def perform(session):
            nonlocal prepared, precommit_cutoff
            account, request = self._request(session, identity, head=head, expected_version=expected_version)
            if request.status not in ACTIVE:
                raise WorkflowConflictError("This request is already terminal.")
            original = json.loads(request.document)
            if draft_review is not None:
                from roster_core.draft_returns import intended_assignment
                from nicegui_app.persistence.member_exchanges import same_assignment
                draft_id, version = draft_review
                self.workflow._require_editable_publication_draft(session, draft_id)
                current_draft = self.workflow._read_dated_draft(session, draft_id)
                before = original["before"][0]
                if (current_draft.version != version
                        or not same_assignment(before, intended_assignment(current_draft.draft, seat(seat_value(before))))):
                    raise WorkflowConflictError("Review the current draft and its exact return duty.")
            if action == "apply" and request.draft_id:
                raise PermissionError("A draft return can become effective only through its operator's publication transaction.")
            if proposal_digest != digest(original):
                raise WorkflowConflictError("Consent must bind the exact displayed proposal.")
            required = {"accept": ("WAITING_RECIPIENT", request.recipient_id), "decline": ("WAITING_RECIPIENT", request.recipient_id),
                "withdraw": ("WAITING_RECIPIENT", request.applicant_id), "approve": ("WAITING_HEAD", account.id),
                "reject": ("WAITING_HEAD", account.id), "apply": ("AWAITING_PUBLICATION", account.id)}
            if (request.status, account.id) != required[action]:
                raise PermissionError("This action is not available at the current stage for this account.")
            own_scopes = own_weekday_scopes(original, "recipient", one_off_confirmed) if action == "accept" else []
            now = self.workflow._now()
            if self._expired(session, request, command_id=command_id, now=now):
                return self._output(request, account)
            if action in {"decline", "withdraw", "reject"}:
                finish(session, request, "CANCELLED" if action == "withdraw" else "DECLINED", actor_id=account.id,
                    basis=head_basis(account.id, (request.applicant_id, request.recipient_id)) if head else "member_action", command_id=command_id, now=now,
                    evidence={"action": action, "reason": decision_reason})
                return self._output(request, account)
            try:
                document, current, policy, timing = self._live(session, request)
                if timing["closed"]:
                    finish(session, request, "INVALIDATED", actor_id=None, basis="final_cutoff", command_id=command_id, now=now,
                        evidence={"cause": "application_cutoff_passed", "deadline": utc(timing["finalCutoff"]), "processedAt": utc(now)})
                    return self._output(request, account)
                for index, item in enumerate(document["before"]):
                    if action == "accept" and reservation_party(document, index) == "recipient":
                        self._claim(session, request, item)
                    else:
                        from nicegui_app.persistence.member_exchanges import reservation_model
                        claim = session.get(reservation_model(request), reservation_key(request, item))
                        if claim is None or claim.request_id != request.id:
                            raise WorkflowConflictError("An expected assignment reservation is missing or changed.")
                proposed = proposed_correction(self.workflow, session, request, current, document,
                    command_id=command_id if request.draft_id or document.get("kind") == "REVERSAL" else publications.child_command(command_id, request.schedule_id))
            except (ValueError, WorkflowConflictError, PublicationError):
                finish(session, request, "INVALIDATED", actor_id=None, basis="live_revalidation", command_id=command_id, now=now,
                    evidence={"cause": "assignment_reservation_cutoff_or_eligibility_changed"})
                return self._output(request, account)
            receipt, prepared = self._advance(session, request, account, document, current, proposed, policy, timing,
                action=action, command_id=command_id, now=now, head=head, decision_reason=decision_reason, own_scopes=own_scopes)
            if action == "accept" and policy.self_service_version == 2 and receipt["status"] == "APPLIED" and prepared:
                # This timing was verified against the immutable original intent
                # and captured policy in this serialized transaction. Do not
                # reread our own newly corrected publication as an old source.
                precommit_cutoff = timing["finalCutoff"]
            return receipt
        def store_and_bind_cutoff(session, receipt):
            publications.store(self.workflow, session, prepared, parent_command=command_id)
            if precommit_cutoff is not None:
                from nicegui_app.persistence.notification_outbox import NEW_V2_MEMBER_APPLY_GUARD
                if NEW_V2_MEMBER_APPLY_GUARD in session.info:
                    raise WorkflowConflictError("Another member application guard is already bound.")
                def check_cutoff():
                    now = self.workflow._now()
                    if now.tzinfo is not None or now >= precommit_cutoff:
                        raise WorkflowConflictError("The final application cutoff passed before commit.")
                # The existing Session listener finishes outbox projection and
                # flushes before invoking this final check. Replay never calls
                # after_recorded, and old captured v1 requests bind no guard.
                session.info[NEW_V2_MEMBER_APPLY_GUARD] = check_cutoff
        return self.portal._observed_command("member_exchange_action", command_id,
            {"id": identity, "version": expected_version, "action": action, "proposalDigest": proposal_digest,
                "confirmed": confirmed, "reason": decision_reason, "oneOffConfirmed": one_off_confirmed,
                **({"draftReview": list(draft_review)} if draft_review else {})}, perform, study_head=head,
            authorize_before_claim=authorize_head if head else None,
            after_recorded=store_and_bind_cutoff,
            recovery_children=lambda session, receipt: publications.backup_commands(self.workflow, session, receipt, parent_command=command_id))

    def _advance(self, session, request, account, document, current, proposed, policy, timing, *, action, command_id, now,
                 head=False, decision_reason="", own_scopes=(), migration=None):
        """Internal transition after authoritative validation and scoped consent.

        bound_accept is deliberately NOT an exposed member action. It checks
        independently committed original consent, never impersonating A.
        """
        bound = action == "bound_accept"
        if document.get("kind") == "RECIPROCAL_WAIVER":
            from nicegui_app.services.reciprocal_waiver import advance_waiver
            return advance_waiver(self.workflow, session, request, account, document, policy, action=action,
                command_id=command_id, now=now, decision_reason=decision_reason, migration=migration), ()
        if bound:
            from nicegui_app.services.member_returns import validate_bound_consent
            validate_bound_consent(self.workflow, session, request, document)
        from nicegui_app.services.member_exchange_timing import pending_transition
        boundary_transition = pending_transition(session, request, document, policy, timing)
        if boundary_transition == "NEEDS_RECONFIRMATION":
            finish(session, request, "NEEDS_RECONFIRMATION", actor_id=None, basis="policy_boundary", command_id=command_id, now=now)
            return self._output(request, account), ()
        route_head = (timing["review"] == "HEAD_REQUIRED" and action in {"accept", "bound_accept", "migrate_policy"}
            or action == "apply" and boundary_transition == "WAITING_HEAD")
        request.version += 1
        request.needs_recheck = False
        request.updated_at = now
        prepared = ()
        if route_head:
            request.status = "WAITING_HEAD"
        elif request.draft_id or (policy.application_mode == "AWAITING_PUBLICATION" and action != "apply"):
            request.status = "AWAITING_PUBLICATION"
        else:
            request.status = "APPLIED"
            prepared = (() if document.get("kind") == "RECIPROCAL_RECONFIRM" else
                tuple(zip(current, proposed)) if document.get("kind") == "REVERSAL" else ((current, proposed),))
            from sqlalchemy import delete
            session.execute(delete(ExchangeReservationRecord).where(ExchangeReservationRecord.request_id == request.id))
        event(session, request, "POLICY_MIGRATED" if migration else "ACCEPTED_BY_BOUNDS" if bound else "ACCEPTED" if action == "accept" else
            "APPROVED_EMERGENCY" if head and timing["emergency"] else "APPROVED" if head else "ROUTED_TO_HEAD" if route_head else "APPLIED",
            membership_date=member_business_time(session).membership_date, actor_id=None if bound else account.id,
            basis=head_basis(account.id, (request.applicant_id, request.recipient_id), "policy_migration") if migration else "prior_bilateral_bounds" if bound else head_basis(account.id, (request.applicant_id, request.recipient_id)) if head else "member_consent" if action == "accept" else "member_application",
            command_id=command_id, now=now, evidence={"proposalDigest": digest(document), "reason": decision_reason,
                **({"policyMigration": migration} if migration else {}),
                **({"oneOffConsent": own_scopes} if action == "accept" else {}),
                **({"originalConsentRequest": document["obligationId"], "originalConsentDigest": document["originDigest"]} if bound else {}),
                "reviewPolicy": timing["review"],
                **({"draftVersion": current.version, "applicationPrerequisite": "operator_publication"} if request.draft_id else
                   {"publicationVersions": publications.publication_receipts(prepared)} if document.get("kind") == "REVERSAL" else
                   {"publicationVersion": proposed.version if prepared else current.version}),
                "application": request.status, "routingBasis": "policy_no_manual_review" if timing["review"] == "NO_MANUAL_REVIEW" else "head_required"})
        extra = {}
        if request.status == "APPLIED" and document.get("kind") == "RECIPROCAL_RECONFIRM":
            from nicegui_app.services.member_return_confirmation import record_confirmation
            extra = record_confirmation(session, request, current, actor_id=account.id, command_id=command_id, now=now, policy=policy)
        if prepared and document.get("kind") == "REVERSAL":
            from nicegui_app.services.member_reversals import record_restoration
            extra = record_restoration(session, request, actor_id=account.id, command_id=command_id, now=now)
        if prepared and document.get("kind") == "RECIPROCAL_COVER":
            from nicegui_app.services.member_reciprocal import create_obligation
            create_obligation(session, request, proposed, actor_id=account.id, command_id=command_id, now=now)
            extra["obligationId"] = request.id
        if prepared and document.get("kind") == "RECIPROCAL_RETURN":
            from nicegui_app.services.member_returns import record_effective_return
            record_effective_return(self.workflow, session, request, proposed, actor_id=account.id, command_id=command_id, now=now, policy=policy)
            extra["obligationId"] = document["obligationId"]
        return {**self._output(request, account), "publications": publications.publication_receipts(prepared),
            **({"policyMigration": migration} if migration else {}), **extra}, prepared

    def notifications(self):
        return self.portal.notification_page()["items"]
