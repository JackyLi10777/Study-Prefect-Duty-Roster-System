"""Private, read-only planning against real B draft duties; no artificial cover."""
from nicegui_app.services.ordinary_history import ordinary_history_arguments, series_for_source
from roster_policy.configurable import parse_business_id
from datetime import date, timedelta
import json
from sqlalchemy import text
from roster_core.candidate_review import review_candidates
from roster_core.dated_draft import DraftError
from roster_core.draft_returns import DraftReturnIntent, intended_assignment, prepare_draft_returns
from roster_core.exchange_time import window
from roster_core.publication import DraftSource, PublicationId
from roster_core.member_workload import affected_workload, assignment_weight
from roster_policy.configurable import BusinessId, SeatKey
from nicegui_app.persistence.member_exchanges import assignment, same_assignment
from nicegui_app.persistence.models import ReciprocalObligationRecord
from nicegui_app.services.member_reciprocal import verified_first_cover
from nicegui_app.services.member_returns import MemberReturns, return_disposition, terms_of
from nicegui_app.services.member_exchange_validation import active_party, seat, seat_value, reviewed_exceptions
from nicegui_app.services.member_exchanges import digest, utc
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.obligation_ownership import parties, first_cover_assignment


# Both count and page use the same source predicate. Only actual assigned B cells
# in current regular drafts or explicit withdrawn rebuilds are included.
DRAFT_DUTIES = """
FROM dated_draft_current c
JOIN dated_draft_revisions d ON d.schedule_id=c.schedule_id AND d.version=c.version
LEFT JOIN publication_series s ON s.source_draft_id=c.schedule_id
LEFT JOIN publication_current p ON p.schedule_id=s.schedule_id
LEFT JOIN publication_revisions r ON r.schedule_id=p.schedule_id AND r.version=p.version
LEFT JOIN publication_rebuilds b ON b.schedule_id=p.schedule_id AND b.withdrawn_version=p.version
JOIN json_each(d.document, '$.cells') cell
WHERE c.mode='weekly' AND c.week_start >= :earliest_week
AND (s.schedule_id IS NULL OR (json_extract(r.document,'$.status')='withdrawn' AND b.first_draft_version IS NOT NULL))
AND json_extract(cell.value,'$.state')='assigned' AND json_extract(cell.value,'$.person')=:person
AND json_extract(cell.value,'$.key[0]') > :first_date
"""


class MemberReturnPlanning(MemberReturns):
    def preview_intent(self, identity, draft_id, source_seat, *, expected_obligation_version, expected_draft_version):
        self.portal._guard()
        key = seat(source_seat)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview_intent(session, identity, draft_id, key, expected_obligation_version, expected_draft_version)[0]

    def _preview_intent(self, session, identity, draft_id, key, expected_obligation_version, expected_draft_version):
        account, first, obligation, original = self._context(session, identity,
            expected_version=expected_obligation_version, require_entitled=True)
        ownership = parties(session, first)
        self.workflow._require_editable_publication_draft(session, draft_id)
        snapshot = self.workflow._read_dated_draft(session, draft_id)
        if type(expected_draft_version) is not int or snapshot.version != expected_draft_version:
            raise WorkflowConflictError("The intended draft changed; review the current source.")
        revision, policy = self.portal._policy(session)
        if policy.missing_for("reciprocal"):
            raise WorkflowConflictError("NOT_CONFIGURED: complete reciprocal policy before reviewing a formal intent.")
        before = intended_assignment(snapshot.draft, key)
        if key.duty_date <= date.fromisoformat(original["before"][0]["date"]):
            raise WorkflowConflictError("A return must use an actual intended duty after the first cover.")
        publications = self.workflow._current_publications(session)
        people, leaves, occupied = self.workflow._publication_inputs(session, snapshot.draft, publications=publications)
        owing = next(person for person in people if person.id == ownership["people"][0])
        from roster_core.effective_availability import available_for_seat
        oneoff = not available_for_seat(owing, key, snapshot.draft.schedule)
        source = DraftSource.capture(draft_id, snapshot.version, snapshot.draft)
        intent = DraftReturnIntent(identity, obligation.version, source, key, ownership["people"][1], owing.id, oneoff)
        prepared = prepare_draft_returns(source, snapshot.draft, (intent,), people=people, leaves=leaves, occupied=occupied,
            **ordinary_history_arguments(snapshot.draft, publications, session=session,
                exclude=series_for_source(publications, draft_id)))
        timing = window([before], policy, self.workflow._now())
        if timing["closed"]:
            raise WorkflowConflictError("The return application cutoff passed.")
        after = intended_assignment(prepared.plan, key)
        within = terms_of(original).permits(before)
        scopes = [{**{name: before[name] for name in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")},
            "personId": owing.id, "party": "recipient"}] if oneoff else []
        value = {"contractVersion": 1, "kind": "DRAFT_RECIPROCAL_RETURN", "sourceKind": "dated_draft",
            "state": "UNSUBMITTED_DRAFT_INTENT", "draftId": draft_id, "draftVersion": source.version,
            "draftDigest": source.digest, "obligationId": identity, "obligationVersion": obligation.version,
            "originDigest": digest(original), "policyRevision": revision,
            "ownershipVersion": ownership["version"],
            "preparedFingerprint": prepared.fingerprint, "before": [before], "after": [after],
            "returnTerms": original["returnTerms"], "initialEmergency": timing["emergency"],
            "ordinaryCutoff": utc(timing["ordinaryCutoff"]),
            "replyTimeoutSeconds": policy.reply_timeout_seconds if policy.reply_timeout_enabled else None,
            "withinBounds": within, "oneOffRequired": oneoff, **reviewed_exceptions(scopes, people),
            "recipientPersonId": owing.id, "scheduleId": None,
            "supersedesReturn": json.loads(obligation.return_document) if obligation.return_document else None,
            "usesBoundConsent": not ownership["version"] and within and not scopes and not obligation.return_document and terms_of(original).consent_mode == "AGREED_BOUNDS",
            "applicationPrerequisite": "operator_publication",
            "review": timing["review"], "applicationMode": policy.application_mode,
            "finalCutoff": utc(timing["finalCutoff"]),
            "workload": affected_workload([before], [after], mode="weekly", basis="draft_intent",
                weight_for_assignment=lambda item: assignment_weight(snapshot.draft, item))}
        return {**value, "fingerprint": digest(value)}, account, active_party(session, owing.id, expected_id=ownership["accounts"][0]), snapshot, policy, timing

    def page(self, identity, *, page=1, head=False):
        self.portal._guard()
        if type(page) is not int or not 1 <= page <= 2**31-1 or type(head) is not bool:
            raise ValueError("Choose a positive planning page and a valid access scope.")
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            account, first = self._obligation_request(session, identity, head=head)
            obligation = session.get(ReciprocalObligationRecord, identity)
            if obligation is None:
                raise WorkflowConflictError("Only an effective first cover creates an obligation to plan.")
            original, _, _ = verified_first_cover(self.workflow, session, obligation, first)
            ownership = parties(session, first)
            role = "head" if head else "entitled" if account.id == ownership["accounts"][1] else "obligor"
            revision, policy = self.portal._policy(session)
            result = {"obligationId": identity, "obligationVersion": obligation.version, "status": obligation.status,
                "role": role, "policyRevision": revision, "missingConfiguration": list(policy.missing_for("reciprocal")),
                "headException": bool(obligation.exception_version), "terms": original["returnTerms"],
                "items": [], "total": 0, "page": 1, "pages": 1, "blockedReason": None,
                "checkedAt": utc(self.workflow._now()), "planningOnly": True}
            if obligation.status not in {"WAITING_RETURN", "NEEDS_COORDINATION", "UNFULFILLED"}:
                return {**result, "blockedReason": "existing_or_closed_return"}
            previous = json.loads(obligation.return_document) if obligation.return_document else None
            if obligation.return_request_id and (not previous or obligation.return_request_id != previous["requestId"]):
                return {**result, "blockedReason": "pending_return"}
            if previous and return_disposition(self.workflow, session, obligation)["state"] != "RETIRED":
                return {**result, "blockedReason": "existing_return_responsibility"}
            current_first = self.workflow._read_publication(session, PublicationId(first.schedule_id))
            try:
                current = assignment(current_first, seat(seat_value(original["after"][0])))
            except ValueError:
                current = None
            if current is None or not same_assignment(first_cover_assignment(self.workflow, session, first), current):
                return {**result, "blockedReason": "first_cover_changed"}
            a_id, b_id = ownership["people"]
            try:
                active_party(session, a_id, expected_id=ownership["accounts"][0])
                active_party(session, b_id, expected_id=ownership["accounts"][1])
            except ValueError:
                return {**result, "blockedReason": "account_unavailable"}
            first_date = date.fromisoformat(original["before"][0]["date"])
            params = {"person": b_id, "first_date": first_date.isoformat(),
                "earliest_week": (first_date-timedelta(days=first_date.weekday())).isoformat()}
            duties = DRAFT_DUTIES
            if head:
                _, year = self.portal._study_head(session)
                params.update(year=year, lower=date(year, 9, 1).isoformat(), upper=date(year + 1, 9, 1).isoformat())
                duties += (" AND d.year_start = :year AND json_extract(d.document,'$.dates[0]') >= :lower"
                           " AND json_extract(d.document,'$.dates[#-1]') < :upper")
            total = session.scalar(text("SELECT count(*) "+duties), params)
            pages = max(1, (total+19)//20)
            page = min(page, pages)
            rows = session.execute(text("SELECT c.schedule_id,c.version,cell.value "+duties+
                " ORDER BY json_extract(cell.value,'$.key[0]'),c.schedule_id,cell.key LIMIT 20 OFFSET :offset"),
                {**params, "offset": (page-1)*20}).all()
            snapshots, items = {}, []
            publications = self.workflow._current_publications(session) if rows else ()
            for draft_id, version, raw in rows:
                if draft_id not in snapshots:
                    self.workflow._require_editable_publication_draft(session, draft_id)
                    snapshot = self.workflow._read_dated_draft(session, draft_id, version)
                    inputs = self.workflow._publication_inputs(session, snapshot.draft, publications=publications)
                    history = ordinary_history_arguments(snapshot.draft, publications, session=session,
                        exclude=series_for_source(publications, draft_id))
                    snapshots[draft_id] = snapshot, inputs, history
                snapshot, (people, leaves, occupied), history_args = snapshots[draft_id]
                raw_key = json.loads(raw)["key"]
                key = SeatKey(date.fromisoformat(raw_key[0]), parse_business_id(raw_key[1]), raw_key[2])
                before = intended_assignment(snapshot.draft, key)
                if before["personId"] != b_id:
                    raise WorkflowConflictError("The planning query differs from its actual draft.")
                review = review_candidates(snapshot.draft, key, people=people, leaves=leaves, occupied=occupied, **history_args)
                excluded = next((item for item in review.excluded if item.person.id == a_id), None)
                reasons = list(excluded.reasons) if excluded else []
                oneoff = "weekday" in reasons
                hard = [value for value in reasons if value != "weekday"]
                after = None
                if not hard:
                    try:
                        source = DraftSource.capture(draft_id, version, snapshot.draft)
                        intent = DraftReturnIntent(identity, obligation.version, source, key, b_id, a_id, oneoff)
                        prepared = prepare_draft_returns(source, snapshot.draft, (intent,), people=people, leaves=leaves,
                            occupied=occupied, inspect_locked=True, **history_args)
                        after = intended_assignment(prepared.plan, key)
                    except DraftError:
                        hard.append("final_state")
                timing = window([before], policy, self.workflow._now()) if not result["missingConfiguration"] else None
                if timing and timing["closed"]:
                    hard.append("cutoff")
                within = terms_of(original).permits(before)
                assessment = "INFEASIBLE" if hard else "NOT_CONFIGURED" if timing is None else "ONE_OFF_REQUIRED" if oneoff else "FEASIBLE"
                items.append({"draftId": draft_id, "draftVersion": version, "seat": key.value, "state": "DRAFT_INTENT",
                    "before": before, "after": after, "assessment": assessment, "reasons": hard,
                    "withinBounds": within, "oneOffRequired": oneoff,
                    "workload": affected_workload([before], [after], mode="weekly", basis="draft_intent",
                        weight_for_assignment=lambda item: assignment_weight(snapshot.draft, item)) if after else None,
                    "draftLocked": key in snapshot.draft.locks, "finalCutoff": utc(timing["finalCutoff"]) if timing else None})
            return {**result, "items": items, "total": total, "page": page, "pages": pages}
