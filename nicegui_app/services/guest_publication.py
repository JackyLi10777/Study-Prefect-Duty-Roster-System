"""Publication Adapter over the existing bounded, fictional Guest workspace."""
from copy import deepcopy
from datetime import timedelta

from roster_core.command_identity import operation_fingerprint
from roster_core.dated_draft import DutyCommitment
from roster_core.schedule_draft import decode_draft, encode_draft
from roster_core.cp_draft import CpDraft
from roster_core.policy_settings import PolicySettings, PolicyVersionConflict
from roster_core.service_minutes import scheduled_service_minutes
from roster_core.publication import (
    DraftSource, PublicationId, correct_publication, decode_publication, effective_occupancy,
    encode_publication, ordinary_contributions, publication_candidate_review, publish_draft, restore_slot, validate_transition, withdraw_publication,
    RebuildSource, republish_draft,
)
from nicegui_app.services.dated_draft_types import draft_identity, draft_version, edit_payload
from nicegui_app.services.guest_dated_drafts import draft_reference_snapshot, validate_draft_state
from nicegui_app.services.guest_policy import GuestPolicyRepository, guest_policy_command_id
from nicegui_app.services.guest_workspace import GuestCommandConflict
from nicegui_app.services.publication_types import (
    PublicationCommandResult, approval_payload, leave_days_with_publications, people_with_publication_fairness, publication_identity, record_approvals,
)
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError
from nicegui_app.services.ordinary_history import ordinary_history_arguments, ranking_history_arguments


def _occupancy_payload(current):
    return [[item.person_id, item.duty_date.isoformat(), item.mode.value, item.schedule_id.value,
             item.version, item.seat.business.value, item.seat.seat_index] for item in effective_occupancy(current)]


def validate_publication_state(state):
    publications = state.get("publications", {})
    if type(publications) is not dict:
        raise WorkflowError("Guest publications require immutable history.")
    drafts = validate_draft_state(state)
    current = []
    sources = set()
    for identity, documents in publications.items():
        PublicationId(identity)
        if type(documents) is not list or not documents:
            raise WorkflowError("Guest publication history is empty.")
        previous = None
        values = {}
        for document in documents:
            value = decode_publication(document)
            source_documents = drafts.get(value.source.identity, [])
            if (value.identity.value != identity or encode_publication(value) != document
                    or value.source.version > len(source_documents)
                    or any(item.actor_mode != "guest_practice" for item in value.approvals)):
                raise WorkflowError("Guest publication source or practice proof is invalid.")
            if any(item.source_version == 0 for item in value.plan.occupancy_exceptions + value.plan.assignment_exceptions):
                raise ValueError("Practice publication cannot carry a durable System Administrator exception.")
            validate_transition(previous, value, decode_draft(source_documents[value.source.version - 1]))
            if value.restored_from is not None:
                prior = values.get(value.restored_from[0])
                key = value.restored_from[1]
                old = next((cell for cell in prior.plan.cells if cell.key == key), None) if prior else None
                new = next((cell for cell in value.plan.cells if cell.key == key), None)
                if prior is None or prior.status != "published" or old is None or old.state != "assigned" or new is None or new.prefect_id != old.prefect_id:
                    raise WorkflowError("Guest restoration has no matching historical source.")
            previous = value
            values[value.version] = value
        if previous.source.identity in sources:
            raise WorkflowError("A Guest draft already belongs to a publication series.")
        sources.add(previous.source.identity)
        current.append(previous)
    if state.get("publicationOccupancy", []) != _occupancy_payload(tuple(current)):
        raise WorkflowError("Guest publication occupancy differs from its current immutable source.")
    rebuilds = state.get("publicationRebuilds", {})
    if type(rebuilds) is not dict or not set(rebuilds).issubset(publications):
        raise WorkflowError("Guest rebuild history requires an existing publication.")
    for identity, documents in publications.items():
        records = rebuilds.get(identity, [])
        if type(records) is not list:
            raise WorkflowError("Guest rebuild history must be an ordered list.")
        last_withdrawal = last_draft = 0
        proofs = []
        for raw in records:
            if type(raw) is not list or len(raw) != 3:
                raise WorkflowError("Guest rebuild has invalid provenance.")
            proof = RebuildSource(*raw)
            if proof.withdrawn_version > len(documents):
                raise WorkflowError("Guest rebuild withdrawal is missing.")
            withdrawn = decode_publication(documents[proof.withdrawn_version - 1])
            if (withdrawn.status != "withdrawn" or proof.withdrawn_version <= last_withdrawal
                    or not max(last_draft, withdrawn.source.version) < proof.first_draft_version <= len(drafts[withdrawn.source.identity])):
                raise WorkflowError("Guest rebuild must append a draft after its withdrawal.")
            last_withdrawal, last_draft = proof.withdrawn_version, proof.first_draft_version
            proofs.append(proof)
        for document in documents:
            value = decode_publication(document)
            if value.rebuilt_from is not None and value.rebuilt_from not in proofs:
                raise WorkflowError("Guest republication has no recorded rebuild command.")
    return publications


def validate_publication_transition(before, after, *, command_id=None, draft_result_reference=None):
    old = validate_publication_state(before)
    new = validate_publication_state(after)
    old_rebuilds = before.get("publicationRebuilds", {})
    new_rebuilds = after.get("publicationRebuilds", {})
    for identity, records in new_rebuilds.items():
        prior = old_rebuilds.get(identity, [])
        if records[:len(prior)] != prior or len(records) > len(prior) + 1:
            raise WorkflowError("Immutable Guest rebuild history cannot be rewritten.")
        if len(records) > len(prior):
            if identity not in old or new[identity] != old[identity]:
                raise WorkflowError("Rebuild cannot also change the publication.")
            current = decode_publication(old[identity][-1])
            proof = RebuildSource(*records[-1])
            expected = len(before["datedDrafts"][current.source.identity]) + 1
            if (current.status != "withdrawn" or proof.withdrawn_version != current.version
                    or proof.first_draft_version != expected or proof.command_id != command_id
                    or draft_result_reference != (current.source.identity, expected)
                    or len(after["datedDrafts"][current.source.identity]) != expected):
                raise WorkflowError("Rebuild must bind this explicit command to one new draft revision.")
    if not set(old_rebuilds).issubset(new_rebuilds):
        raise WorkflowError("Guest rebuild history cannot be removed.")
    for identity, documents in old.items():
        if new.get(identity, [])[:len(documents)] != documents:
            raise WorkflowError("Immutable Guest publication history cannot be removed or overwritten.")
        source_id = decode_publication(documents[0]).source.identity
        if before["datedDrafts"][source_id] != after["datedDrafts"].get(source_id):
            current = decode_publication(documents[-1])
            proofs = new_rebuilds.get(identity, [])
            if (current.status != "withdrawn" or not proofs or proofs[-1][0] != current.version
                    or new[identity] != documents):
                raise WorkflowError("Published Guest draft history is locked until explicit withdrawn rebuild.")


def require_editable_publication_draft(state, draft_id):
    identity = "ROSTER-" + draft_id[6:]
    documents = validate_publication_state(state).get(identity)
    if documents is None:
        return
    current = decode_publication(documents[-1])
    proofs = state.get("publicationRebuilds", {}).get(identity, [])
    if current.status != "withdrawn" or not proofs or proofs[-1][0] != current.version:
        raise WorkflowConflictError("Published Guest draft history is locked; explicitly rebuild the withdrawn version first.")


def publication_reference_snapshot(state, reference):
    if type(reference) is not tuple or len(reference) != 2:
        raise WorkflowError("Guest publication receipt is invalid.")
    identity, version = reference
    PublicationId(identity)
    draft_version(version)
    documents = validate_publication_state(state).get(identity)
    if documents is None or version > len(documents):
        raise WorkflowError("Guest publication revision was not found.")
    return decode_publication(documents[version - 1])


class GuestPublicationMixin:
    period_report_domains = ("dated",)

    def build_period_report(self, *, period_start=None, period_end=None, source_domain="dated"):
        from dataclasses import replace
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from nicegui_app.services.period_report import dated_period_report, report_weeks
        self._require_read()
        start, end = report_weeks(period_start, period_end)
        if source_domain != "dated":
            raise WorkflowError("This practice workspace has dated records, not a legacy ledger.")
        state = self._state()
        current = self._guest_current_publications(state)
        records = tuple(SimpleNamespace(id=row["id"], name_zh=row["nameZh"], active=row.get("active", True),
            history_weight=float(row.get("historyWeight", 0)), history_duties=int(row.get("historyDuties", 0)),
            created_at=datetime.min, updated_at=datetime.min) for row in state.get("prefects", ()))
        report = dated_period_report(current, records, now=datetime.now(timezone.utc).replace(tzinfo=None), start=start, end=end,
            first_publications={value.identity.value: datetime.max for value in current})
        return replace(report, note_codes=tuple(note for note in report.note_codes
            if note != "cohort_legacy_timestamp_heuristic") + ("practice_current_directory_not_historical_cohort",))

    def _replay_guest_publication_command(self, view, command_id, digest):
        try:
            return self._registry.replay_command(session_id=view.session_id, workspace_id=view.workspace_id,
                tab_id=view.tab_id, command_id=command_id, request_digest=digest)
        except GuestCommandConflict as error:
            raise WorkflowConflictError("This command was already used for different publication work.") from error

    def _guest_legacy_publication_leaves(self, state, monday):
        return leave_days_with_publications(self._leave_days(state, monday), monday, self._guest_current_publications(state))

    def publication_candidates(self, identity, seat):
        return self.publication_candidate_review(identity, seat).eligible

    def publication_candidate_review(self, identity, seat, *, expected_version=None):
        self._require_read()
        publication_identity(identity)
        edit_payload({seat: None})
        if expected_version is not None:
            draft_version(expected_version)
        state = self._state()
        documents = validate_publication_state(state).get(identity.value)
        if not documents:
            raise WorkflowError("Guest publication was not found.")
        current = decode_publication(documents[-1])
        if expected_version is not None and current.version != expected_version:
            raise WorkflowConflictError("Publication changed; reload before choosing a replacement.")
        people, leaves, occupied = self._guest_publication_inputs(state, current.plan, exclude=identity)
        return publication_candidate_review(current, seat, people=people, leaves=leaves, occupied=occupied,
            **ranking_history_arguments(current.plan, self._guest_current_publications(state), exclude=identity, seat=seat))

    def publication_transfer_review(self, identity, source, target, *, expected_version):
        from nicegui_app.services.publication_transfer import review_transfer
        self._require_read()
        publication_identity(identity)
        draft_version(expected_version)
        edit_payload({source: None, target: None})
        state = self._state()
        documents = validate_publication_state(state).get(identity.value)
        if not documents:
            raise WorkflowError("Guest publication was not found.")
        current = decode_publication(documents[-1])
        if current.version != expected_version:
            raise WorkflowConflictError("Publication changed; review the current version before moving people.")
        people, leaves, occupied = self._guest_publication_inputs(state, current.plan, exclude=identity)
        return review_transfer(current, source, target, people=people, leaves=leaves, occupied=occupied,
            **ordinary_history_arguments(current.plan, self._guest_current_publications(state), exclude=identity))

    def publication_snapshot(self, identity, *, version=None):
        self._require_read()
        key = publication_identity(identity)
        state = self._state()
        documents = validate_publication_state(state).get(key)
        if documents is None:
            raise WorkflowError("Guest publication series was not found.")
        return publication_reference_snapshot(state, (key, len(documents) if version is None else version))

    def publication_command_result(self, *, command_id):
        self._require_read()
        command_id = guest_policy_command_id(command_id)
        if not self._bound:
            raise WorkflowError("The demo workspace is still connecting.")
        view = self._view()
        receipt = self._registry.command_result(session_id=view.session_id, workspace_id=view.workspace_id,
                                                tab_id=view.tab_id, command_id=command_id)
        if receipt is None or receipt.publication_result_reference is None:
            return None
        value = publication_reference_snapshot(receipt.state, receipt.publication_result_reference)
        if value.command_id != command_id:
            raise WorkflowError("Guest publication receipt does not identify its original command.")
        return PublicationCommandResult(command_id, value, "not_applicable", True)

    def _guest_current_publications(self, state):
        return tuple(decode_publication(documents[-1]) for documents in validate_publication_state(state).values())

    def _guest_publication_inputs(self, state, monday, *, exclude=None, publications=None):
        if isinstance(monday, CpDraft):
            return self._guest_cp_inputs(state, monday.schedule.dates, monday.leaves,
                                         year_start=monday.policy_ref.year_start, exclude=exclude)[:3]
        if getattr(monday, "custom", None) is not None:
            return self._guest_custom_weekly_inputs(state, monday.custom, leaves=monday.custom.unavailability, exclude=exclude)
        if hasattr(monday, "schedule"):
            monday = monday.schedule.dates[0]
        people, leaves = self._guest_dated_directory_inputs(state, monday)
        current = self._guest_current_publications(state) if publications is None else publications
        active = {person.id for person in people}
        dates = {monday + timedelta(days=day) for day in range(5)}
        occupied = []
        for item in effective_occupancy(current):
            if item.schedule_id != exclude and item.person_id in active and item.duty_date in dates:
                occupied.append(DutyCommitment.from_occupied(item))
        return people_with_publication_fairness(people, current), leaves, tuple(occupied)

    def dated_fairness_snapshot(self):
        self._require_read()
        state = self._state()
        current = self._guest_current_publications(state)
        anchors = tuple((person.id, person.history_weight, person.history_duties) for person in self._active_prefects(state))
        return {"legacyManualAnchors": anchors, "publicationContributions": ordinary_contributions(current),
                "scheduledPublicationContributions": ordinary_contributions(current),
                "publicationVersions": tuple((value.identity, value.version) for value in current)}

    def scheduled_service_report(self, *, start, end, mode="all"):
        self._require_read()
        return scheduled_service_minutes(self._guest_current_publications(self._state()), start=start, end=end, mode=mode)

    def publish_dated_draft(self, draft_id, *, expected_draft_version, command_id, approvals=()):
        draft_identity(draft_id)
        draft_version(expected_draft_version)
        payload = {"draftId": draft_id, "expectedDraftVersion": expected_draft_version, "approvals": approval_payload(approvals)}

        def publish(state):
            identity = PublicationId("ROSTER-" + draft_id[6:])
            if identity.value in validate_publication_state(state):
                raise WorkflowConflictError("This draft already has a publication; use an explicit correction.")
            documents = validate_draft_state(state).get(draft_id)
            if documents is None or len(documents) != expected_draft_version:
                raise WorkflowConflictError("The reviewed draft changed; reload before publishing.")
            source = draft_reference_snapshot(state, (draft_id, expected_draft_version))
            people, leaves, occupied = self._guest_publication_inputs(state, source.draft)
            evidence = record_approvals(approvals, actor_mode="guest_practice", actor_subject="guest-practice",
                                        command_id=guest_policy_command_id(command_id))
            value = publish_draft(DraftSource.capture(draft_id, source.version, source.draft), source.draft,
                                   command_id=command_id, people=people, leaves=leaves, occupied=occupied, approvals=evidence,
                                   **ordinary_history_arguments(source.draft, self._guest_current_publications(state)))
            state.setdefault("publications", {})[identity.value] = [encode_publication(value)]
            return value

        return self._run_guest_publication("publication_published", command_id, payload, publish,
                                           expected_identity=PublicationId("ROSTER-" + draft_id[6:]), expected_result_version=1)

    def correct_publication(self, identity, changes, *, expected_version, command_id, reason):
        edit_payload(changes)
        return self._change_guest_publication(identity, expected_version, command_id, reason, "publication_corrected", changes=dict(changes))

    def restore_published_slot(self, identity, seat, *, from_version, expected_version, command_id, reason):
        draft_version(from_version)
        edit_payload({seat: None})
        return self._change_guest_publication(identity, expected_version, command_id, reason, "publication_restored", seat=seat, from_version=from_version)

    def withdraw_publication(self, identity, *, expected_version, command_id, reason):
        return self._change_guest_publication(identity, expected_version, command_id, reason, "publication_withdrawn")

    def rebuild_withdrawn_publication(self, identity, *, expected_version, expected_draft_version, policy_revision, command_id, calendar_revisions=()):
        """Create one editable draft, without publishing or acquiring occupancy."""
        publication_identity(identity)
        draft_version(expected_version)
        draft_version(expected_draft_version)
        draft_version(policy_revision)
        draft_id = "DRAFT-" + identity.value[7:]
        payload = {"scheduleId": draft_id, "withdrawnVersion": expected_version,
                   "expectedVersion": expected_draft_version, "policyRevision": policy_revision}
        from nicegui_app.services.policy_calendars import calendar_review_payload
        payload.update(calendar_review_payload(calendar_revisions))

        def rebuild(view, state):
            publications = validate_publication_state(state).get(identity.value)
            if not publications:
                raise WorkflowError("Guest publication was not found.")
            current = decode_publication(publications[-1])
            documents = state["datedDrafts"][draft_id]
            records = state.setdefault("publicationRebuilds", {}).setdefault(identity.value, [])
            if (current.status != "withdrawn" or current.version != expected_version
                    or len(documents) != expected_draft_version or records and records[-1][0] == expected_version):
                raise WorkflowConflictError("Review the withdrawn version, or reopen its existing rebuild.")
            if current.plan.custom is not None:
                from roster_policy import AssistAssignmentMode
                from nicegui_app.services.custom_workflow import prepare_custom
                plan = current.plan
                if plan.policy_ref.revision != policy_revision:
                    raise PolicyVersionConflict("Review the frozen custom policy before rebuilding.")
                draft, _ = prepare_custom(self, state, draft_id, expected_draft_version, plan.policy_ref, plan.custom,
                    plan.custom.unavailability, plan.exceptions, getattr(plan, "assist_mode", AssistAssignmentMode.LEGACY_FIXED_WEEKDAY),
                    getattr(plan, "history_multiplier", 1.0), guest=True, old=plan,
                    rebuild=(identity.value, expected_version)).calculate()
                documents.append(encode_draft(draft))
                records.append([expected_version, len(documents), guest_policy_command_id(command_id)])
                return draft_id, len(documents)
            if isinstance(current.plan, CpDraft):
                if current.plan.policy_ref.revision != policy_revision:
                    raise PolicyVersionConflict("Review the frozen CP activity policy before rebuilding.")
                draft = self._guest_generate_cp(state, current.plan, preserve_locks=False)
                documents.append(encode_draft(draft))
                records.append([expected_version, len(documents), guest_policy_command_id(command_id)])
                return draft_id, len(documents)
            reference = PolicySettings(GuestPolicyRepository(self._registry, view, self._commit)).current(current.plan.policy_ref.year_start)
            if reference.revision != policy_revision:
                raise PolicyVersionConflict("Review the current policy before rebuilding.")
            reference, effective, events = self._guest_calendar_week(state, reference, current.plan.schedule.dates[0], calendar_revisions)
            draft = self._guest_generate_dated(state, reference, current.plan.schedule.dates[0],
                exceptions=current.plan.exceptions, assist_mode=current.plan.assist_mode,
                history_multiplier=current.plan.history_multiplier,
                assist_choices=current.plan.assist_choices, generation_seed=current.plan.generation_seed,
                effective_policies=effective, operational_events=events)
            documents.append(encode_draft(draft))
            records.append([expected_version, len(documents), guest_policy_command_id(command_id)])
            return draft_id, len(documents)

        return self._run_guest_dated("dated_draft_rebuilt", command_id, payload, rebuild, expected_version=expected_draft_version)

    def republish_dated_draft(self, identity, *, expected_version, expected_draft_version, command_id, approvals=()):
        publication_identity(identity)
        draft_version(expected_version)
        draft_version(expected_draft_version)
        payload = {"scheduleId": identity.value, "expectedVersion": expected_version,
                   "expectedDraftVersion": expected_draft_version, "approvals": approval_payload(approvals)}

        def republish(state):
            documents = validate_publication_state(state).get(identity.value)
            if not documents or len(documents) != expected_version:
                raise WorkflowConflictError("Review the current withdrawn publication before republication.")
            current = decode_publication(documents[-1])
            records = state.get("publicationRebuilds", {}).get(identity.value, [])
            drafts = state["datedDrafts"][current.source.identity]
            if not records or records[-1][0] != current.version or len(drafts) != expected_draft_version:
                raise WorkflowConflictError("Review the latest explicit rebuild before republication.")
            source = draft_reference_snapshot(state, (current.source.identity, expected_draft_version))
            people, leaves, occupied = self._guest_publication_inputs(state, source.draft)
            evidence = record_approvals(approvals, actor_mode="guest_practice", actor_subject="guest-practice",
                                       command_id=guest_policy_command_id(command_id))
            updated = republish_draft(current, DraftSource.capture(source.schedule_id, source.version, source.draft),
                source.draft, RebuildSource(*records[-1]), command_id=command_id, people=people,
                leaves=leaves, occupied=occupied, approvals=evidence,
                **ordinary_history_arguments(source.draft, self._guest_current_publications(state), exclude=identity))
            documents.append(encode_publication(updated))
            return updated

        return self._run_guest_publication("publication_republished", command_id, payload, republish,
            expected_identity=identity, expected_result_version=expected_version + 1)

    def _change_guest_publication(self, identity, expected, command_id, reason, operation, *, changes=None, seat=None, from_version=None):
        publication_identity(identity)
        draft_version(expected)
        payload = {"scheduleId": identity.value, "expectedVersion": expected, "reason": reason,
                   "changes": edit_payload(changes) if changes is not None else None,
                   "seat": seat.value if seat else None, "fromVersion": from_version}

        def change(state):
            documents = validate_publication_state(state).get(identity.value)
            if documents is None or len(documents) != expected:
                raise WorkflowConflictError("The publication changed; review its current version.")
            current = decode_publication(documents[-1])
            if operation == "publication_withdrawn":
                updated = withdraw_publication(current, reason=reason, command_id=command_id)
            else:
                people, leaves, occupied = self._guest_publication_inputs(state, current.plan, exclude=identity)
                history_args = ordinary_history_arguments(current.plan, self._guest_current_publications(state), exclude=identity)
                if operation == "publication_restored":
                    historical = publication_reference_snapshot(state, (identity.value, from_version))
                    updated = restore_slot(current, historical, seat, reason=reason, command_id=command_id,
                                            people=people, leaves=leaves, occupied=occupied, **history_args)
                else:
                    updated = correct_publication(current, changes, reason=reason, command_id=command_id,
                                                   people=people, leaves=leaves, occupied=occupied, **history_args)
            documents.append(encode_publication(updated))
            return updated

        return self._run_guest_publication(operation, command_id, payload, change,
                                           expected_identity=identity, expected_result_version=expected + 1)

    def _run_guest_publication(self, operation, command_id, payload, action, *, expected_identity, expected_result_version):
        self._require_modify()
        command_id = guest_policy_command_id(command_id)
        if not self._bound:
            raise WorkflowError("The demo workspace is still connecting.")
        view = self._view()
        digest = operation_fingerprint(operation, payload)
        receipt = self._replay_guest_publication_command(view, command_id, digest)
        if receipt is None:
            state = deepcopy(view.state)
            value = action(state)
            current = tuple(decode_publication(documents[-1]) for documents in state["publications"].values())
            state["publicationOccupancy"] = _occupancy_payload(current)
            receipt = self._commit(view, state, operation, command_id=command_id, request_digest=digest,
                                    publication_result_reference=(value.identity.value, value.version))
        value = publication_reference_snapshot(receipt.state, receipt.publication_result_reference)
        if value.identity != expected_identity or value.version != expected_result_version or value.command_id != command_id:
            raise WorkflowError("Guest publication command returned a different result identity/version.")
        return PublicationCommandResult(command_id, value, "not_applicable", receipt.replayed)
