"""True one-way member cover: one effective duty, no return obligation."""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from roster_core.command_identity import normalize_command_id
from roster_core.exchange_time import window
from roster_core.publication import correct_publication, encode_publication
from roster_core.weekday_consent import from_scopes
from roster_core.effective_availability import available_for_seat
from nicegui_app.persistence.member_exchanges import assignment
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.services.member_exchanges import digest, reason, utc
from nicegui_app.services.member_reciprocal import MemberReciprocal
from nicegui_app.services.member_exchange_validation import seat, reviewed_exceptions
from nicegui_app.services.workflow_types import WorkflowConflictError


class MemberOneWayCover(MemberReciprocal):
    def choices(self, identity, source, *, query="", page=1):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            self.portal._account(session)
            _, policy = self.portal._policy(session)
            missing = policy.missing_for("one_way_cover")
            if missing:
                raise ValueError("NOT_CONFIGURED: " + ", ".join(missing))
        # Same bounded active verified-member search; result confers no consent.
        return super().choices(identity, source, query=query, page=page)

    def _propose_cover(self, session, account, person, identity, source, recipient_id, expected_version):
        current = self._publication(session, identity)
        if type(expected_version) is not int or current.version != expected_version:
            raise WorkflowConflictError("The roster changed; review the current duty.")
        old = assignment(current, source)
        if old["personId"] != person.id:
            raise PermissionError("Only your own assignment may request one-way cover.")
        if type(recipient_id) is not str or recipient_id == person.id:
            raise ValueError("Choose another explicitly identified member.")
        recipient = self._party(session, recipient_id)
        revision, policy = self.portal._policy(session)
        missing = policy.missing_for("one_way_cover")
        if missing:
            raise ValueError("NOT_CONFIGURED: " + ", ".join(missing))
        timing = window([old], policy, self.workflow._now())
        if timing["closed"]:
            raise WorkflowConflictError("The one-way cover cutoff passed.")
        people, leaves, occupied = self.workflow._publication_inputs(session, current.plan, exclude=current.identity)
        receiver = next((item for item in people if item.id == recipient_id), None)
        if receiver is None:
            raise ValueError("The chosen counterpart is no longer eligible.")
        scopes = []
        if not available_for_seat(receiver, source, current.plan.schedule):
            scopes = [{**{key: old[key] for key in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")},
                "personId": recipient_id, "party": "recipient"}]
        grants = from_scopes(scopes, schedule_id=identity, source_version=current.version,
            request_id="00000000-0000-0000-0000-000000000000", proposal_digest="0" * 64)
        proposed = correct_publication(current, {source: recipient_id}, people=people, leaves=leaves, occupied=occupied,
            retained_weekdays=current_retentions(session, current), weekday_consents=grants,
            reason="Read-only one-way cover proposal", command_id="one-way-preview", **ordinary_history_arguments(current.plan, self.workflow._current_publications(session), exclude=current.identity, session=session))
        value = {"kind": "ONE_WAY_COVER", "selfServicePolicyVersion": 2, "scheduleId": identity,
            "publicationVersion": current.version, "policyRevision": revision, "before": [old],
            "after": [assignment(proposed, source)], "recipientPersonId": recipient_id,
            **reviewed_exceptions(scopes, people), "initialEmergency": timing["emergency"], "review": timing["review"],
            "applicationMode": policy.application_mode, "finalCutoff": utc(timing["finalCutoff"]),
            "ordinaryCutoff": utc(timing["ordinaryCutoff"]),
            "replyTimeoutSeconds": policy.reply_timeout_seconds if policy.reply_timeout_enabled else None}
        from roster_core.member_workload import with_workload, assignment_weight
        value = with_workload(value, weight_for_assignment=lambda item: assignment_weight(current.plan, item))
        return {**value, "fingerprint": digest([value, encode_publication(proposed)])}, recipient

    def preview(self, identity, source, recipient_id, *, expected_version):
        self.portal._guard()
        source = seat(source)
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            account, person = self.portal._account(session)
            from nicegui_app.services.member_exchanges import display_proposal
            value = self._propose_cover(session, account, person, identity, source, recipient_id, expected_version)[0]
            return display_proposal(self.workflow, session, value)

    def submit(self, identity, source, recipient_id, *, expected_version, preview_fingerprint, request_reason, confirmed, command_id):
        self.portal._guard()
        command_id = normalize_command_id(command_id)
        if confirmed is not True:
            raise ValueError("Explicitly consent to this exact one-way cover without a return obligation.")
        source, request_reason = seat(source), reason(request_reason)
        def action(session):
            account, person = self.portal._account(session)
            preview, recipient = self._propose_cover(session, account, person, identity, source, recipient_id, expected_version)
            if preview["fingerprint"] != preview_fingerprint:
                raise WorkflowConflictError("The reviewed duty or eligibility changed; preview again.")
            return self._record_submission(session, account, recipient, preview, request_reason, command_id)
        return self.portal._observed_command("member_exchange_submitted", command_id,
            {"kind": "ONE_WAY_COVER", "schedule": identity, "source": source.value, "recipient": recipient_id,
                "expectedVersion": expected_version, "preview": preview_fingerprint,
                "reason": request_reason, "confirmed": confirmed}, action)
