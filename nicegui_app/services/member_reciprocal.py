"""First reciprocal leg and private linked obligation, using member transaction owners."""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
import json
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import aliased
from roster_core.command_identity import normalize_command_id
from roster_core.exchange_time import window
from roster_core.publication import PublicationId, correct_publication, encode_publication
from roster_core.reciprocal import parse_terms
from roster_core.weekday_consent import from_scopes
from roster_policy import SchoolDay
from nicegui_app.persistence.member_exchanges import assignment, encoded, receiving_scopes, same_assignment
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.models import (MemberAccountRecord, MemberEmailRecord, MemberExchangeRecord,
    DatedPersonRecord, PublicationOccupancyRecord, ReciprocalObligationRecord, ReciprocalEventRecord, OperationCommandRecord)
from nicegui_app.services.member_exchanges import MemberExchanges, digest, reason, utc, exchange_year_scope, display_assignment, display_proposal
from nicegui_app.services.member_exchange_validation import seat, seat_value, reviewed_exceptions
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.dated_document import service_label_maps


def obligation_year_scope(year):
    scoped_requests = select(MemberExchangeRecord.id).where(exchange_year_scope(year)).cte()
    request_ids = select(scoped_requests.c.id)
    obligation = ReciprocalObligationRecord
    reversal = aliased(MemberExchangeRecord)
    outside_reversal = select(reversal.id).where(
        func.json_extract(reversal.document, "$.originalRequestId") == obligation.id,
        ~reversal.id.in_(request_ids)).correlate(obligation).exists()
    from nicegui_app.services.study_exception_scope import duty_sources_in_year
    _, publications = duty_sources_in_year(year)
    arranged = func.json_extract(obligation.return_document, "$.scheduleId")
    return and_(obligation.id.in_(request_ids), ~outside_reversal,
                or_(arranged.is_(None), arranged.in_(publications)),
                or_(obligation.return_request_id.is_(None), obligation.return_request_id.in_(request_ids)),
                or_(obligation.waiver_request_id.is_(None), obligation.waiver_request_id.in_(request_ids)))


def create_obligation(session, request, publication, *, actor_id, command_id, now):
    """Called within the same command that applies the validated first cover."""
    if request.status != "APPLIED" or session.get(ReciprocalObligationRecord, request.id) is not None:
        raise WorkflowConflictError("The first cover cannot create another reciprocal obligation.")
    session.add(ReciprocalObligationRecord(id=request.id, status="WAITING_RETURN", version=1,
        first_publication_version=publication.version, created_at=now, updated_at=now))
    session.flush()
    session.add(ReciprocalEventRecord(obligation_id=request.id, version=1, action="FIRST_COVER_APPLIED",
        actor_id=actor_id, actor_basis="validated_publication", command_id=command_id, created_at=now,
        evidence=encoded({"scheduleId": request.schedule_id, "publicationVersion": publication.version,
            "proposalDigest": digest(json.loads(request.document))})))


def verified_first_cover(workflow, session, obligation, request):
    """Common provenance check for private reads and the narrowly scoped job."""
    proposal = json.loads(request.document)
    receiving_scopes(proposal)
    first = session.get(ReciprocalEventRecord, (obligation.id, 1))
    command = session.get(OperationCommandRecord, first.command_id) if first else None
    result = json.loads(command.result_json) if command and command.status == "committed" else {}
    if (proposal.get("kind") != "RECIPROCAL_COVER" or request.status != "APPLIED" or first is None
            or first.action != "FIRST_COVER_APPLIED" or result.get("obligationId") != obligation.id
            or result.get("proposalDigest") != digest(proposal) or result.get("status") != "APPLIED"
            or command.operation_type != "member_exchange_action"
            or json.loads(first.evidence) != {"scheduleId": request.schedule_id,
                "publicationVersion": obligation.first_publication_version, "proposalDigest": digest(proposal)}
            or len(result.get("publications", [])) != 1
            or result["publications"][0].get("scheduleId") != request.schedule_id
            or result["publications"][0].get("version") != obligation.first_publication_version):
        raise WorkflowConflictError("Reciprocal origin evidence needs recovery review.")
    publication = workflow._read_publication(session, PublicationId(request.schedule_id), obligation.first_publication_version)
    source = seat(seat_value(proposal["after"][0]))
    if not same_assignment(proposal["after"][0], assignment(publication, source)):
        raise WorkflowConflictError("The obligation's first cover differs from its publication evidence.")
    return proposal, publication, source


class MemberReciprocal(MemberExchanges):
    def choices(self, identity, source, *, query="", page=1):
        self.portal._guard()
        if type(query) is not str or len(query) > 100 or type(page) is not int or not 1 <= page <= 2**31-1:
            raise ValueError("Choose a valid search and page.")
        source = seat(source)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self.portal._account(session)
            current = self._publication(session, identity)
            own = assignment(current, source)
            if own["personId"] != person.id:
                raise PermissionError("Start only from your own effective duty.")
            from roster_core.assist_seats import plan_policy, plan_rotation, seat_role_allowed
            frozen = plan_policy(current.plan, source.duty_date)
            rotation = plan_rotation(current.plan, source.duty_date)
            qualified = tuple(item.id for item in self.workflow._active_prefects(
                session, dates=(source.duty_date,), exclude_paused=True)
                if seat_role_allowed(item, source, rotation, frozen))
            occupied = select(PublicationOccupancyRecord.person_id).where(PublicationOccupancyRecord.duty_date == source.duty_date)
            from nicegui_app.services.member_authorization import has_verified_login, member_business_time
            today = member_business_time(session).membership_date
            query_rows = select(DatedPersonRecord).join(MemberAccountRecord, MemberAccountRecord.prefect_id == DatedPersonRecord.id).where(DatedPersonRecord.active.is_(True),
                DatedPersonRecord.team_id == "study_prefects", DatedPersonRecord.starts_on <= today, DatedPersonRecord.ends_before > today,
                MemberAccountRecord.status == "active", has_verified_login(),
                DatedPersonRecord.id != person.id, DatedPersonRecord.id.in_(qualified), DatedPersonRecord.id.not_in(occupied))
            if query.strip():
                query_rows = query_rows.where(DatedPersonRecord.name_zh.contains(query.strip(), autoescape=True))
            total = session.scalar(select(func.count()).select_from(query_rows.subquery()))
            pages = max(1, (total+19)//20)
            page = min(page, pages)
            # Match numbers belong to the authorized candidate set, before pagination.
            peers = DatedPersonRecord.name_zh
            rows = session.execute(query_rows.add_columns(
                func.count().over(partition_by=peers).label("peer_count"),
                func.row_number().over(partition_by=peers, order_by=DatedPersonRecord.id).label("peer_number"),
            ).order_by(DatedPersonRecord.name_zh, DatedPersonRecord.id).offset((page-1)*20).limit(20))
            return {"version": current.version, "source": display_assignment(current, own), "page": page, "pages": pages, "total": total,
                "items": [{"id": item.id, "name": item.name_zh,
                           **({"matchCode": f"{number:02d}"} if count > 1 else {})}
                          for item, count, number in rows],
                "posts": sorted({row.business.value for row in current.plan.schedule.rows}),
                "postLabels": {row.business.value: row.business_name for row in current.plan.schedule.rows if row.custom_display},
                **service_label_maps(current.plan)}

    def _cover_propose(self, session, account, person, identity, source, recipient_id, terms, expected_version):
        current = self._publication(session, identity)
        if type(expected_version) is not int or current.version != expected_version:
            raise WorkflowConflictError("The roster changed; review the current duty.")
        old = assignment(current, source)
        if old["personId"] != person.id:
            raise PermissionError("Only your own assignment may request cover.")
        if type(recipient_id) is not str or recipient_id == person.id:
            raise ValueError("Choose another explicitly identified member.")
        recipient = self._party(session, recipient_id)
        revision, policy = self.portal._policy(session)
        missing = policy.missing_for("reciprocal")
        if missing:
            raise ValueError("NOT_CONFIGURED: " + ", ".join(missing))
        bounds = parse_terms(terms, consent_mode=policy.return_consent)
        if bounds.start <= source.duty_date or not set(bounds.posts) <= {row.business for row in current.plan.schedule.rows}:
            raise ValueError("Return bounds must follow the first cover and use explicit regular posts.")
        timing = window([old], policy, self.workflow._now())
        if timing["closed"]:
            raise WorkflowConflictError("The first-cover application cutoff passed.")
        people, leaves, occupied = self.workflow._publication_inputs(session, current.plan, exclude=current.identity)
        receiver = next((item for item in people if item.id == recipient_id), None)
        if receiver is None:
            raise ValueError("The chosen counterpart is no longer eligible.")
        # The publication validator checks the final state, including another
        # assignment on this date. No phantom later B duty is inserted.
        scopes = []
        from roster_core.effective_availability import available_for_seat
        if not available_for_seat(receiver, source, current.plan.schedule):
            scopes = [{**{key: old[key] for key in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")},
                "personId": recipient_id, "party": "recipient"}]
        grants = from_scopes(scopes, schedule_id=identity, source_version=current.version,
            request_id="00000000-0000-0000-0000-000000000000", proposal_digest="0"*64)
        proposed = correct_publication(current, {source: recipient_id}, people=people, leaves=leaves, occupied=occupied,
            retained_weekdays=current_retentions(session, current), weekday_consents=grants,
            reason="Read-only reciprocal first-cover proposal", command_id="reciprocal-preview", **ordinary_history_arguments(current.plan, self.workflow._current_publications(session), exclude=current.identity, session=session))
        value = {"kind": "RECIPROCAL_COVER", "scheduleId": identity, "publicationVersion": current.version,
            "policyRevision": revision, "before": [old], "after": [assignment(proposed, source)],
            "recipientPersonId": recipient_id, "returnTerms": bounds.value(), **reviewed_exceptions(scopes, people),
            "initialEmergency": timing["emergency"], "review": timing["review"], "applicationMode": policy.application_mode,
            "finalCutoff": utc(timing["finalCutoff"]), "ordinaryCutoff": utc(timing["ordinaryCutoff"]),
            "replyTimeoutSeconds": policy.reply_timeout_seconds if policy.reply_timeout_enabled else None}
        from roster_core.member_workload import with_workload, assignment_weight
        value = with_workload(value, weight_for_assignment=lambda item: assignment_weight(current.plan, item))
        return {**value, "fingerprint": digest([value, encode_publication(proposed)])}, recipient

    def preview(self, identity, source, recipient_id, terms, *, expected_version):
        self.portal._guard()
        source = seat(source)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            account, person = self.portal._account(session)
            value = self._cover_propose(session, account, person, identity, source, recipient_id, terms, expected_version)[0]
            return display_proposal(self.workflow, session, value)

    def submit(self, identity, source, recipient_id, terms, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id):
        self.portal._guard()
        command_id = normalize_command_id(command_id)
        if confirmed is not True:
            raise ValueError("Explicitly consent to both the first cover and the return terms.")
        source, request_reason = seat(source), reason(request_reason)
        def action(session):
            account, person = self.portal._account(session)
            preview, recipient = self._cover_propose(session, account, person, identity, source, recipient_id, terms, expected_version)
            if preview["fingerprint"] != preview_fingerprint:
                raise WorkflowConflictError("The reviewed cover or return terms changed; preview again.")
            return self._record_submission(session, account, recipient, preview, request_reason, command_id)
        return self.portal._observed_command("member_exchange_submitted", command_id,
            {"kind": "RECIPROCAL_COVER", "schedule": identity, "source": source.value, "recipient": recipient_id,
                "terms": terms, "expectedVersion": expected_version, "preview": preview_fingerprint,
                "reason": request_reason, "confirmed": confirmed}, action)

    def _obligation_output(self, session, obligation, request, account, *, head=False):
        proposal, publication, source = verified_first_cover(self.workflow, session, obligation, request)
        from nicegui_app.services.obligation_ownership import parties
        ownership = parties(session, request)
        return_value = disposition = None
        if obligation.return_document:
            from nicegui_app.services.member_returns import verified_return
            return_value = verified_return(self.workflow, session, obligation)
            if obligation.status in {"NEEDS_COORDINATION", "UNFULFILLED"}:
                from nicegui_app.services.member_returns import return_disposition
                disposition = return_disposition(self.workflow, session, obligation, value=return_value)
                if head and disposition["currentResponsibilities"]:
                    from nicegui_app.services.study_exception_scope import duty_sources_in_year
                    _, year = self.portal._study_head(session)
                    published = duty_sources_in_year(year)[1].subquery()
                    ids = {row["scheduleId"] for row in disposition["currentResponsibilities"]}
                    if ids != set(session.scalars(select(published.c.schedule_id).where(published.c.schedule_id.in_(ids)))):
                        raise PermissionError("A linked return duty belongs to another Study school year.")
        from nicegui_app.services.reciprocal_settlement import outcome_values
        from nicegui_app.services.reciprocal_waiver import verified_waiver
        from nicegui_app.services.member_reversals import restoration_state
        returning = session.get(MemberExchangeRecord, obligation.return_request_id) if obligation.return_request_id else None
        responsibility = disposition and disposition["currentResponsibility"]
        can_reconfirm = closed = False
        if (responsibility and not same_assignment(return_value["assignment"], responsibility["assignment"])
                and (not obligation.return_request_id or obligation.return_request_id == return_value["requestId"])):
            _, policy = self.portal._policy(session)
            if not policy.missing_for("reciprocal"):
                closed = window([responsibility["assignment"]], policy, self.workflow._now())["closed"]
                can_reconfirm = not closed
        return {**outcome_values(session, obligation), "id": obligation.id, "version": obligation.version, "status": obligation.status,
            "role": "obligor" if account.id == ownership["accounts"][0] else "entitled" if account.id == ownership["accounts"][1] else "head",
            "ownership": ownership,
            "originalRequestVersion": request.version,
            "originalRequestReadable": account.id in (request.applicant_id, request.recipient_id),
            "returnRequestReadable": bool(returning and account.id in (returning.applicant_id, returning.recipient_id)),
            "terms": proposal["returnTerms"], "firstCover": {"scheduleId": request.schedule_id,
                "version": publication.version, "assignment": display_assignment(publication, assignment(publication, source))},
            "postLabels": {row.business.value: row.business_name for row in publication.plan.schedule.rows if row.custom_display},
            **service_label_maps(publication.plan),
            "returnRequestId": obligation.return_request_id,
            "waiverRequestId": obligation.waiver_request_id, "waiver": verified_waiver(session, obligation),
            "restoration": restoration_state(self.workflow, session, obligation.id),
            "returnArrangement": return_value,
            "returnDisposition": disposition,
            "canReproposeReturn": bool(disposition and disposition["state"] == "RETIRED" and
                (not obligation.return_request_id or obligation.return_request_id == return_value["requestId"])),
            "canReconfirmReturn": can_reconfirm, "returnConfirmationClosed": closed,
            "createdAt": utc(obligation.created_at), "updatedAt": utc(obligation.updated_at)}

    def _obligation_request(self, session, identity, *, head=False):
        from nicegui_app.services.obligation_ownership import parties
        if head:
            actor, year = self.portal._study_head(session)
            account, person = actor.account, actor.person
            if type(identity) is not str or not session.scalar(select(ReciprocalObligationRecord.id).where(
                    ReciprocalObligationRecord.id == identity, obligation_year_scope(year))):
                raise PermissionError("This obligation is outside the selected Study school year.")
        else:
            account, person = self.portal._account(session)
        first = session.get(MemberExchangeRecord, identity) if type(identity) is str else None
        if first is None or session.get(ReciprocalObligationRecord, identity) is None:
            raise PermissionError("This obligation is not available to this identity.")
        ownership = parties(session, first)
        if not head and (person.id not in ownership["people"] or account.id not in ownership["accounts"]):
            raise PermissionError("This obligation belongs to its currently attributed people.")
        return account, first

    def obligation(self, identity, *, head=False):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            account, request = self._obligation_request(session, identity, head=head)
            obligation = session.get(ReciprocalObligationRecord, identity)
            if obligation is None:
                raise ValueError("No effective first cover has created this obligation.")
            events = session.scalars(select(ReciprocalEventRecord).where(ReciprocalEventRecord.obligation_id == identity).order_by(ReciprocalEventRecord.version))
            return {**self._obligation_output(session, obligation, request, account, head=head), "events": [{"version": item.version,
                "action": item.action, "basis": item.actor_basis, "createdAt": utc(item.created_at),
                "returnRequestId": json.loads(item.evidence).get("requestId") if item.action in {"RETURN_APPLIED", "RETURN_RECONFIRMED"} else None} for item in events]}

    def obligations(self, *, page=1, head=False):
        self.portal._guard()
        if type(page) is not int or not 1 <= page <= 2**31-1:
            raise ValueError("Choose a positive page.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            query = select(ReciprocalObligationRecord, MemberExchangeRecord).join(MemberExchangeRecord, MemberExchangeRecord.id == ReciprocalObligationRecord.id)
            if head:
                actor, year = self.portal._study_head(session)
                account = actor.account
                query = query.where(obligation_year_scope(year))
            else:
                account, person = self.portal._account(session)
                from nicegui_app.services.obligation_ownership import visible_to
                query = query.where(visible_to(person.id, account.id))
            total = session.scalar(select(func.count()).select_from(query.subquery()))
            pages = max(1, (total+19)//20)
            page = min(page, pages)
            rows = session.execute(query.order_by(ReciprocalObligationRecord.updated_at.desc(), ReciprocalObligationRecord.id).offset((page-1)*20).limit(20))
            return {"page": page, "pages": pages, "total": total,
                "items": [self._obligation_output(session, obligation, request, account, head=head) for obligation, request in rows]}
