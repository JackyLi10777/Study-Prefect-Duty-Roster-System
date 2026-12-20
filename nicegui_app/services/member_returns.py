"""Actual reciprocal return duties; no phantom assignment or second debt."""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from datetime import date
import json
from sqlalchemy import false, func, or_, select
from roster_core.command_identity import normalize_command_id
from roster_core.exchange_time import window, service_instant
from roster_core.publication import correct_publication, encode_publication, PublicationId
from roster_core.reciprocal import parse_terms
from roster_core.weekday_consent import from_scopes
from roster_policy import SchoolDay
from nicegui_app.persistence.member_exchanges import assignment, encoded, same_assignment
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.reciprocal import transition
from nicegui_app.persistence.models import (ReciprocalObligationRecord, ReciprocalEventRecord, MemberExchangeRecord,
    MemberAccountRecord, ExchangeEventRecord, OperationCommandRecord, PublicationOccupancyRecord)
from nicegui_app.services.member_reciprocal import MemberReciprocal
from nicegui_app.services.member_exchanges import digest, reason, utc
from nicegui_app.services.member_exchange_validation import (
    seat, seat_value, active_party, proposed_correction, reviewed_exceptions)
from nicegui_app.services import member_availability_coordination as publications
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.obligation_ownership import parties, require_proposal_parties, first_cover_assignment


def terms_of(document):
    value = document["returnTerms"]
    return parse_terms({k: v for k, v in value.items() if k != "consentMode"}, consent_mode=value["consentMode"])


def validate_link(workflow, session, request, document):
    obligation = session.get(ReciprocalObligationRecord, document.get("obligationId"))
    first = session.get(MemberExchangeRecord, obligation.id) if obligation else None
    if (not first or first.status != "APPLIED" or obligation.status not in {"RETURN_PROPOSED", "UNFULFILLED"}
            or obligation.return_request_id != request.id
            or document.get("originDigest") != digest(json.loads(first.document))):
        raise WorkflowConflictError("The linked reciprocal obligation changed; review it again.")
    require_proposal_parties(session, first, request, document, reverse=True)
    original = json.loads(first.document)
    if document.get("returnTerms") != original["returnTerms"]:
        raise WorkflowConflictError("Return consent cannot silently rewrite the original agreed bounds.")
    if document.get("supersedesReturn"):
        if document["supersedesReturn"] != verified_return(workflow, session, obligation) or document.get("usesBoundConsent"):
            raise WorkflowConflictError("The prior return evidence changed; replacement requires fresh bilateral consent.")
        require_retired_return(workflow, session, obligation)
    elif obligation.return_document:
        raise WorkflowConflictError("A later proposal must explicitly review the existing return history.")
    current_first = workflow._read_publication(session, PublicationId(first.schedule_id))
    if not same_assignment(first_cover_assignment(workflow, session, first), assignment(current_first, seat(seat_value(original["after"][0])))):
        raise WorkflowConflictError("The first cover changed; Head coordination is required.")
    if document.get("usesBoundConsent"):
        validate_bound_consent(workflow, session, request, document, linked=True)
    return obligation


def validate_bound_consent(workflow, session, request, document, *, linked=False):
    if not linked:
        validate_link(workflow, session, request, {**document, "usesBoundConsent": False})
    if (document.get("ownershipVersion", 0) != 0
            or document.get("kind") not in {"RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN"} or not document.get("usesBoundConsent")
            or document.get("oneOffRequested") or terms_of(document).consent_mode != "AGREED_BOUNDS"
            or not terms_of(document).permits(document["after"][0])):
        raise WorkflowConflictError("This exact return requires renewed personal consent.")
    first = session.get(MemberExchangeRecord, document["obligationId"])
    if (first is None or first.status != "APPLIED" or document["originDigest"] != digest(json.loads(first.document))
            or document["returnTerms"] != json.loads(first.document)["returnTerms"]):
        raise WorkflowConflictError("Original bounded consent differs from this return proposal.")
    events = session.scalars(select(ExchangeEventRecord).where(ExchangeEventRecord.request_id == first.id,
        ExchangeEventRecord.action.in_(("SUBMITTED", "ACCEPTED"))).order_by(ExchangeEventRecord.version)).all()
    if len(events) != 2 or events[0].version >= events[1].version:
        raise WorkflowConflictError("Original bilateral bounded consent is incomplete.")
    for item, actor, operation in zip(events, (first.applicant_id, first.recipient_id), ("member_exchange_submitted", "member_exchange_action")):
        command = session.get(OperationCommandRecord, item.command_id)
        receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
        if (item.actor_id != actor or item.actor_basis != "member_consent" or command is None or command.operation_type != operation
                or receipt.get("id") != first.id or receipt.get("version") != item.version
                or receipt.get("proposalDigest") != document["originDigest"]
                or json.loads(item.evidence).get("proposalDigest") != document["originDigest"]):
            raise WorkflowConflictError("Original bounded consent lacks its committed member evidence.")


def record_effective_return(workflow, session, request, publication, *, actor_id, command_id, now, policy):
    document = json.loads(request.document)
    obligation = validate_link(workflow, session, request, document)
    value = {"requestId": request.id, "scheduleId": publication.identity.value, "version": publication.version,
        "assignment": assignment(publication, seat(seat_value(document["after"][0]))), "timezone": policy.timezone,
        "commandId": command_id, "proposalDigest": digest(document)}
    obligation.return_document = encoded(value)
    obligation.due_at = service_instant(value["assignment"], value["timezone"], "serviceEnd")
    transition(session, obligation, "UNFULFILLED" if obligation.exception_version else "RETURN_EFFECTIVE", "RETURN_APPLIED", actor_id=actor_id,
        basis="validated_publication", command_id=command_id, now=now, evidence=value)


def verified_return(workflow, session, obligation):
    value = json.loads(obligation.return_document)
    request = session.get(MemberExchangeRecord, value.get("requestId"))
    document = json.loads(request.document) if request else {}
    if document.get("kind") == "RECIPROCAL_RECONFIRM":
        from nicegui_app.services.member_return_confirmation import verified_confirmation
        return verified_confirmation(workflow, session, obligation, value)
    command = session.get(OperationCommandRecord, value.get("commandId"))
    receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
    event = session.scalar(select(ReciprocalEventRecord).where(ReciprocalEventRecord.obligation_id == obligation.id,
        ReciprocalEventRecord.action == "RETURN_APPLIED", ReciprocalEventRecord.command_id == value.get("commandId")))
    if (request is None or request.status != "APPLIED" or value["proposalDigest"] != digest(document)
            or document.get("kind") not in {"RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN"} or document.get("obligationId") != obligation.id
            or len(document.get("after", ())) != 1 or not same_assignment(document["after"][0], value["assignment"])
            or receipt.get("id") != request.id or receipt.get("obligationId") != obligation.id
            or receipt.get("status") != "APPLIED" or event is None or json.loads(event.evidence) != value
            or len(receipt.get("publications", [])) != 1 or receipt["publications"][0].get("version") != value["version"]
            or receipt["publications"][0].get("scheduleId") != value["scheduleId"]):
        raise WorkflowConflictError("The effective return lacks its exact committed publication evidence.")
    if document.get("usesBoundConsent"):
        validate_bound_consent(workflow, session, request, document, linked=True)
    history = workflow._read_publication(session, PublicationId(value["scheduleId"]), value["version"])
    if not same_assignment(value["assignment"], assignment(history, seat(seat_value(value["assignment"])))):
        raise WorkflowConflictError("The return evidence differs from its published source.")
    return value


def return_disposition(workflow, session, obligation, *, value=None):
    """Inspect the old source and A's actual person/date occupancy, not a stale UI status."""
    value = value if value is not None else verified_return(workflow, session, obligation)
    expected = value["assignment"]
    first = session.get(MemberExchangeRecord, obligation.id)
    responsible_person = parties(session, first)["people"][0]
    current = workflow._read_publication(session, PublicationId(value["scheduleId"]))
    rows = session.scalars(select(PublicationOccupancyRecord).where(PublicationOccupancyRecord.person_id == responsible_person,
        PublicationOccupancyRecord.duty_date == date.fromisoformat(expected["date"])).order_by(
            PublicationOccupancyRecord.schedule_id, PublicationOccupancyRecord.business, PublicationOccupancyRecord.seat_index)).all()
    responsibilities = []
    for row in rows:
        owning = current if row.schedule_id == current.identity.value else workflow._read_publication(session, PublicationId(row.schedule_id))
        actual = assignment(owning, seat({"date": row.duty_date.isoformat(), "post": row.business, "seatIndex": row.seat_index}))
        if actual["personId"] != responsible_person:
            raise WorkflowConflictError("The return occupancy index needs recovery review.")
        responsibilities.append({"scheduleId": row.schedule_id, "version": owning.version, "assignment": actual})
    exact = [item for item in responsibilities if item["scheduleId"] == value["scheduleId"] and same_assignment(item["assignment"], expected)]
    responsible = exact[0] if len(exact) == 1 else responsibilities[0] if len(responsibilities) == 1 else None
    if not responsibilities and current.status == "published" and any(cell.state == "assigned" and cell.prefect_id == responsible_person
            and cell.key.duty_date == date.fromisoformat(expected["date"]) for cell in current.plan.cells):
        raise WorkflowConflictError("An assigned return is missing its occupancy index.")
    return {"state": "STILL_ASSIGNED" if responsibilities else "RETIRED", "sourceStatus": current.status,
        "sourceVersion": current.version, "previousReturn": value, "currentResponsibility": responsible,
        "currentResponsibilities": responsibilities,
        "blockers": ["multiple_current_responsibilities"] if responsibilities and responsible is None else []}


def require_retired_return(workflow, session, obligation):
    result = return_disposition(workflow, session, obligation)
    if result["state"] != "RETIRED":
        raise WorkflowConflictError("The owing member still has a duty on the prior return date; review that arrangement instead of adding another return.")
    return result


class MemberReturns(MemberReciprocal):
    def _context(self, session, identity, *, expected_version=None, require_entitled=False):
        account, first = self._obligation_request(session, identity)
        obligation = session.get(ReciprocalObligationRecord, identity)
        if obligation is None:
            raise WorkflowConflictError("No effective first cover created this obligation.")
        self._obligation_output(session, obligation, first, account)
        if expected_version is not None and (type(expected_version) is not int or expected_version != obligation.version):
            raise WorkflowConflictError("The obligation changed; review its latest version.")
        ownership = parties(session, first)
        if require_entitled and account.id != ownership["accounts"][1]:
            raise PermissionError("The entitled member proposes their actual later duty; the owing member supplies required consent.")
        previous = json.loads(obligation.return_document) if obligation.return_document else None
        if (obligation.status not in {"WAITING_RETURN", "NEEDS_COORDINATION", "UNFULFILLED"}
                or (obligation.return_request_id and (not previous or obligation.return_request_id != previous["requestId"]))):
            raise WorkflowConflictError("This obligation already has a pending or effective return; resolve it before proposing another.")
        if previous:
            require_retired_return(self.workflow, session, obligation)
        original = json.loads(first.document)
        for person, identity in zip(ownership["people"], ownership["accounts"]):
            active_party(session, person, expected_id=identity)
        current = self.workflow._read_publication(session, PublicationId(first.schedule_id))
        if not same_assignment(first_cover_assignment(self.workflow, session, first), assignment(current, seat(seat_value(original["after"][0])))):
            raise WorkflowConflictError("First-cover arrangement changed; Head coordination is required.")
        return account, first, obligation, original

    def candidates(self, identity, *, page=1):
        self.portal._guard()
        if type(page) is not int or not 1 <= page <= 2**31-1:
            raise ValueError("Choose a positive page.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            account, first, obligation, original = self._context(session, identity)
            ownership = parties(session, first)
            person = ownership["people"][1]
            from nicegui_app.persistence.models import TeamMembershipRecord, PublicationSeriesRecord, DatedDraftCurrentRecord
            from nicegui_app.services.effective_availability import scheduling_states, STUDY_TEAM
            memberships = session.scalars(select(TeamMembershipRecord).where(
                TeamMembershipRecord.person_id == ownership["people"][0],
                TeamMembershipRecord.team_id == STUDY_TEAM, TeamMembershipRecord.active.is_(True))).all()
            states = scheduling_states(session, (row.membership_id for row in memberships))
            seat_day = PublicationOccupancyRecord.duty_date
            eligible_dates = [(seat_day >= row.starts_on) & (seat_day < row.ends_before)
                              for row in memberships if not states[row.membership_id]["paused"]]
            # Custom rosters can also use weekly occupancy. Count only regular duties
            # the owing member can take in that school year, before slicing the page.
            series, draft = PublicationSeriesRecord, DatedDraftCurrentRecord
            query = (select(PublicationOccupancyRecord)
                     .join(series, series.schedule_id == PublicationOccupancyRecord.schedule_id)
                     .join(draft, draft.schedule_id == series.source_draft_id)
                     .where(PublicationOccupancyRecord.person_id == person,
                            PublicationOccupancyRecord.mode == "weekly", draft.mode == "weekly",
                            seat_day > date.fromisoformat(original["before"][0]["date"]),
                            or_(false(), *eligible_dates)))
            total = session.scalar(select(func.count()).select_from(query.subquery()))
            pages = max(1, (total+19)//20)
            page = min(page, pages)
            rows = session.scalars(query.order_by(PublicationOccupancyRecord.duty_date, PublicationOccupancyRecord.schedule_id).offset((page-1)*20).limit(20))
            current = {}
            items = []
            for row in rows:
                if row.schedule_id not in current:
                    current[row.schedule_id] = self._publication(session, row.schedule_id)
                publication = current[row.schedule_id]
                item = assignment(publication, seat({"date": row.duty_date.isoformat(), "post": row.business, "seatIndex": row.seat_index}))
                if item["personId"] != person:
                    raise WorkflowConflictError("The publication occupancy index needs reconciliation.")
                items.append({**item, "scheduleId": row.schedule_id, "version": publication.version,
                    "withinBounds": terms_of(original).permits(item)})
            return {"items": items, "page": page, "pages": pages, "total": total, "obligationVersion": obligation.version,
                "supersedesReturn": json.loads(obligation.return_document) if obligation.return_document else None,
                "canPropose": account.id == ownership["accounts"][1]}

    def _propose_return(self, session, identity, schedule, source, expected_obligation_version, expected_publication_version):
        account, first, obligation, original = self._context(session, identity, expected_version=expected_obligation_version, require_entitled=True)
        ownership = parties(session, first)
        current = self._publication(session, schedule)
        if type(expected_publication_version) is not int or expected_publication_version != current.version:
            raise WorkflowConflictError("The proposed return publication changed; review it again.")
        old = assignment(current, source)
        if old["personId"] != ownership["people"][1] or old["date"] <= original["before"][0]["date"]:
            raise ValueError("Choose the entitled member's real later assigned duty.")
        recipient = session.get(MemberAccountRecord, ownership["accounts"][0])
        revision, policy = self.portal._policy(session)
        timing = window([old], policy, self.workflow._now())
        if timing["closed"]:
            raise WorkflowConflictError("The return application cutoff passed.")
        people, leaves, occupied = self.workflow._publication_inputs(session, current.plan, exclude=current.identity)
        receiver = next((item for item in people if item.id == recipient.prefect_id), None)
        if receiver is None:
            raise WorkflowConflictError("The other member is no longer on the team for that duty. Choose another date.")
        scopes = []
        from roster_core.effective_availability import available_for_seat
        if not available_for_seat(receiver, source, current.plan.schedule):
            scopes = [{**{k: old[k] for k in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")},
                "personId": receiver.id, "party": "recipient"}]
        grants = from_scopes(scopes, schedule_id=schedule, source_version=current.version,
            request_id="00000000-0000-0000-0000-000000000000", proposal_digest="0"*64)
        proposed = correct_publication(current, {source: receiver.id}, people=people, leaves=leaves, occupied=occupied,
            weekday_consents=grants, retained_weekdays=current_retentions(session, current), reason="Read-only reciprocal return", command_id="return-preview", **ordinary_history_arguments(current.plan, self.workflow._current_publications(session), exclude=current.identity, session=session))
        within = terms_of(original).permits(old)
        value = {"kind": "RECIPROCAL_RETURN", "scheduleId": schedule, "publicationVersion": current.version,
            "policyRevision": revision, "before": [old], "after": [assignment(proposed, source)], "recipientPersonId": receiver.id,
            "obligationId": identity, "obligationVersion": obligation.version, "originDigest": digest(original),
            "ownershipVersion": ownership["version"],
            "returnTerms": original["returnTerms"], "withinBounds": within,
            "usesBoundConsent": not ownership["version"] and within and not scopes and not obligation.return_document and terms_of(original).consent_mode == "AGREED_BOUNDS",
            "supersedesReturn": json.loads(obligation.return_document) if obligation.return_document else None,
            **reviewed_exceptions(scopes, people), "initialEmergency": timing["emergency"], "review": timing["review"],
            "applicationMode": policy.application_mode, "finalCutoff": utc(timing["finalCutoff"]), "ordinaryCutoff": utc(timing["ordinaryCutoff"]),
            "replyTimeoutSeconds": policy.reply_timeout_seconds if policy.reply_timeout_enabled else None}
        from roster_core.member_workload import with_workload, assignment_weight
        value = with_workload(value, weight_for_assignment=lambda item: assignment_weight(current.plan, item))
        return {**value, "fingerprint": digest([value, encode_publication(proposed)])}, account, recipient, current, policy, timing

    def preview(self, identity, schedule, source, *, expected_obligation_version, expected_publication_version):
        self.portal._guard()
        source = seat(source)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            from nicegui_app.services.member_exchanges import display_proposal
            value = self._propose_return(session, identity, schedule, source, expected_obligation_version, expected_publication_version)[0]
            return display_proposal(self.workflow, session, value)

    def submit(self, identity, schedule, source, *, expected_obligation_version, expected_publication_version,
               preview_fingerprint, request_reason, confirmed, command_id):
        self.portal._guard()
        command_id, source, request_reason = normalize_command_id(command_id), seat(source), reason(request_reason)
        if confirmed is not True:
            raise ValueError("Review and explicitly consent to this exact return duty.")
        prepared = ()
        def action(session):
            nonlocal prepared
            preview, account, recipient, current, policy, timing = self._propose_return(session, identity, schedule, source,
                expected_obligation_version, expected_publication_version)
            if preview["fingerprint"] != preview_fingerprint:
                raise WorkflowConflictError("The return inputs or agreed terms changed; preview again.")
            result = self._record_submission(session, account, recipient, preview, request_reason, command_id)
            obligation = session.get(ReciprocalObligationRecord, identity)
            request = session.get(MemberExchangeRecord, result["id"])
            obligation.return_request_id = request.id
            transition(session, obligation, "UNFULFILLED" if obligation.exception_version else "RETURN_PROPOSED", "RETURN_PROPOSED", actor_id=account.id,
                basis="member_consent", command_id=command_id, now=self.workflow._now(), evidence={"returnRequestId": request.id,
                    "supersedesReturnRequestId": preview["supersedesReturn"]["requestId"] if preview["supersedesReturn"] else None})
            if not preview["usesBoundConsent"]:
                return result
            document = json.loads(request.document)
            proposed = proposed_correction(self.workflow, session, request, current, document,
                command_id=publications.child_command(command_id, schedule))
            result, prepared = self._advance(session, request, account, document, current, proposed, policy, timing,
                action="bound_accept", command_id=command_id, now=self.workflow._now())
            return result
        return self.portal._observed_command("member_exchange_submitted", command_id,
            {"kind": "RECIPROCAL_RETURN", "obligationId": identity, "schedule": schedule, "source": source.value,
                "expectedObligationVersion": expected_obligation_version, "expectedPublicationVersion": expected_publication_version,
                "preview": preview_fingerprint, "reason": request_reason, "confirmed": confirmed}, action,
            after_recorded=lambda session, receipt: publications.store(self.workflow, session, prepared, parent_command=command_id),
            recovery_children=lambda session, receipt: publications.backup_commands(self.workflow, session, receipt, parent_command=command_id))
