"""Ordinary draft Adapter over the existing bounded Guest workspace."""
from copy import deepcopy
from datetime import date, timedelta
import hashlib

from roster_core.assist_seats import supervisor_history
from roster_core.dated_draft import revise_exceptions
from roster_core.schedule_draft import decode_draft, draft_kind, edit_draft, encode_draft
from roster_core.cp_draft import CpDraft
from roster_core.command_identity import operation_fingerprint
from roster_core.policy_settings import PolicySettings, PolicyVersionConflict
from roster_core.publication import effective_occupancy
from roster_policy import AssistAssignmentMode, SchoolDay
from roster_policy.configurable import BusinessId, ScheduleExceptions
from roster_policy.policy_codec import encode_weekly_policy
from nicegui_app.services.dated_draft_types import DatedDraftCommandResult, DatedDraftSnapshot, draft_identity, draft_version, edit_payload, exception_payload
from nicegui_app.services.dated_command_outcome import _DatedCommandOutcome
from nicegui_app.services.daily_assist import selection_intent, selection_payload, validate_selection_update
from nicegui_app.services.guest_policy import GuestPolicyRepository, guest_policy_command_id, validate_policy_state
from nicegui_app.services.ordinary_history import capture_ordinary_history, ordinary_history_arguments, ranking_history_arguments
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError
from nicegui_app.services.cp_workflow import GuestCpWorkflowMixin
from nicegui_app.services.custom_workflow import GuestCustomWorkflowMixin, prepare_custom


def validate_draft_state(state):
    payload = state.get("datedDrafts", {})
    if type(payload) is not dict:
        raise WorkflowError("Guest dated drafts require a history mapping.")
    policies = validate_policy_state(state)["years"]
    weeks = set()
    for identity, documents in payload.items():
        draft_identity(identity)
        if type(documents) is not list or not documents:
            raise WorkflowError("Guest dated draft history is empty or invalid.")
        first = None
        for document in documents:
            draft = decode_draft(document)
            reference = draft.policy_ref
            record = policies.get(str(reference.year_start))
            if (encode_draft(draft) != document or (draft_kind(draft) == "weekly" and
                    (record is None or reference.revision > len(record["revisions"])
                    or record["revisions"][reference.revision - 1] != encode_weekly_policy(reference.policy)))):
                raise WorkflowError("Guest dated draft has an invalid immutable policy reference.")
            references = {(item.year_start, item.revision): item for _, item in getattr(draft, 'effective_policies', ())}
            for (year, version), item in references.items():
                stored = policies.get(str(year))
                if stored is None or version > len(stored['revisions']) or stored['revisions'][version - 1] != encode_weekly_policy(item.policy):
                    raise WorkflowError("Guest duty-date policy differs from its immutable stored revision.")
            metadata = (reference.year_start, draft.schedule.dates[0], draft_kind(draft), draft.schedule.mode)
            if first is not None and (metadata[0] != first[0] or metadata[2] != first[2]
                    or metadata[3] != first[3] or (metadata[2] == "weekly" and metadata[1] != first[1])):
                raise WorkflowError("A dated draft cannot change its year, mode or ordinary week.")
            first = metadata
        if first[2] == "weekly" and first[1] in weeks:
            raise WorkflowError("A week already has a dated draft.")
        if first[2] == "weekly":
            weeks.add(first[1])
    return payload


def validate_draft_transition(before, after):
    old = validate_draft_state(before)
    new = validate_draft_state(after)
    for identity, documents in old.items():
        if new.get(identity, [])[:len(documents)] != documents:
            raise WorkflowError("Immutable Guest draft history cannot be removed or overwritten.")


def draft_reference_snapshot(state, reference):
    if type(reference) is not tuple or len(reference) != 2:
        raise WorkflowError("Guest dated draft receipt is invalid.")
    identity, version = reference
    draft_identity(identity)
    draft_version(version)
    documents = validate_draft_state(state).get(identity)
    if documents is None or version > len(documents):
        raise WorkflowError("Guest dated draft revision was not found.")
    return DatedDraftSnapshot(identity, version, decode_draft(documents[version - 1]))


class GuestDatedDraftMixin(GuestCpWorkflowMixin, GuestCustomWorkflowMixin):
    def policy_scenario_preview(self, year_start, proposed_policy, week_start, *, expected_revision,
                                history_multiplier=1.0, proposed_history_multiplier=1.0):
        from roster_core.policy_scenarios import (
            ScenarioInputs, build_scenario_comparison, select_scenario_source, validate_scenario_request,
        )
        from nicegui_app.services.guest_policy_calendars import calendar_snapshot
        from nicegui_app.services.policy_calendars import calendar_years, select_calendar_week

        self._require_read()
        validate_scenario_request(year_start, proposed_policy, week_start,
                                  history_multiplier, proposed_history_multiplier)
        view = self._view()
        state = view.state
        current = PolicySettings(GuestPolicyRepository(self._registry, view, self._commit)).current(year_start)
        if type(expected_revision) is not int or current.revision != expected_revision:
            raise PolicyVersionConflict("Review the current policy before comparing scenarios.")
        drafts = tuple((identity, len(documents), decode_draft(documents[-1]))
                       for identity, documents in validate_draft_state(state).items())
        publications = self._guest_current_publications(state)
        source = select_scenario_source(week_start, drafts, publications)
        calendars = tuple(calendar_snapshot(state, year) for year in calendar_years(week_start))
        reference, effective, events = select_calendar_week(current, week_start, calendars,
            tuple((item.year_start, item.revision) for item in calendars))
        exclude = source.publication_id if source else None
        capture = self._guest_capture_dated(state, reference, week_start,
            exceptions=ScheduleExceptions(), assist_mode=AssistAssignmentMode.LEGACY_FIXED_WEEKDAY,
            history_multiplier=history_multiplier, effective_policies=effective, exclude=exclude)
        history = effective_occupancy(tuple(item for item in publications if item.identity.value != exclude))
        inputs = ScenarioInputs(reference=reference, week_start=week_start, people=capture.people,
            leaves=capture.leaves, occupied=capture.occupied, previous_assist=capture.previous,
            publication_history=history, effective_policies=effective, source=source,
            ordinary_history=capture_ordinary_history(publications, exclude=exclude), operational_events=events)
        comparison = build_scenario_comparison(inputs, proposed_policy, history_multiplier=history_multiplier,
            proposed_history_multiplier=proposed_history_multiplier)
        self._require_read()
        if self._view().revision != view.revision:
            raise WorkflowConflictError("Inputs changed during the comparison; compare again.")
        return comparison

    def dated_roster_summaries(self, *, page=1, week_start=None, mode="weekly", draft_id=None,
                               lookahead=False, published_only=False):
        self._require_read()
        if type(lookahead) is not bool or type(published_only) is not bool:
            raise WorkflowError("Choose explicit roster summary options.")
        return self._guest_dated_summaries(self._state(), page=page, week_start=week_start, mode=mode,
                                          draft_id=draft_id, lookahead=lookahead, published_only=published_only)

    def _guest_dated_summaries(self, state, *, page=1, week_start=None, mode="weekly", draft_id=None,
                              lookahead=False, published_only=False):
        from nicegui_app.services.dated_draft_types import DatedRosterSummary, summary_page
        offset = summary_page(page, week_start, mode)
        if draft_id is not None:
            draft_identity(draft_id)
        publications = {value.source.identity: value for value in self._guest_current_publications(state)}
        values = []
        for identity, documents in validate_draft_state(state).items():
            if draft_id is not None and identity != draft_id:
                continue
            draft = decode_draft(documents[-1])
            if draft_kind(draft) != mode:
                continue
            if week_start is not None and draft.schedule.dates[0] != week_start:
                continue
            publication = publications.get(identity)
            if published_only and (publication is None or publication.status != "published"):
                continue
            # Explicit rebuilds are the only route from withdrawal to editable draft.
            rebuilt = publication is not None and publication.status == "withdrawn" and any(
                entry[0] == publication.version
                for entry in state.get("publicationRebuilds", {}).get(publication.identity.value, []))
            values.append(DatedRosterSummary(identity, draft.schedule.dates[0], len(documents),
                publication.identity.value if publication else None, publication.version if publication else None,
                publication.status if publication else None, rebuilt, mode,
                draft.custom.title if draft.custom is not None else None))
        return tuple(sorted(values, key=lambda value: (-value.week_start.toordinal(), value.draft_id))[offset:offset + (21 if lookahead else 20)])

    def dated_draft_candidates(self, schedule_id, seat, *, expected_version, changes=None, locks=None):
        return self.dated_draft_candidate_review(schedule_id, seat, expected_version=expected_version,
            changes=changes, locks=locks).eligible

    def dated_draft_candidate_review(self, schedule_id, seat, *, expected_version, changes=None, locks=None, cache=None):
        from nicegui_app.services.dated_candidates import cached_candidate_review
        self._require_read()
        draft_identity(schedule_id)
        draft_version(expected_version)
        edit_payload({seat: None})
        changes = {} if changes is None else dict(changes)
        edit_payload(changes)
        view = self._view()
        state = view.state
        from nicegui_app.services.guest_publication import require_editable_publication_draft
        require_editable_publication_draft(state, schedule_id)
        snapshot = draft_reference_snapshot(state, (schedule_id, len(validate_draft_state(state).get(schedule_id, []))))
        if snapshot.version != expected_version:
            raise WorkflowConflictError("This draft changed; reload before choosing a person.")
        people, leaves, occupied = self._guest_publication_inputs(state, snapshot.draft)
        return cached_candidate_review((view.workspace_id, view.revision), snapshot, seat,
            people, leaves, occupied, changes, locks, cache,
            **ranking_history_arguments(snapshot.draft, self._guest_current_publications(state), seat=seat))

    def dated_draft_edit_preview(self, schedule_id, *, expected_version, changes, locks):
        from nicegui_app.services.guest_publication import require_editable_publication_draft
        from nicegui_app.services.dated_draft_types import lock_payload
        self._require_modify()
        draft_identity(schedule_id)
        draft_version(expected_version)
        edit_payload(changes)
        lock_payload(locks)
        if not self._bound:
            raise WorkflowError("The demo workspace is still connecting.")
        state = self._view().state
        require_editable_publication_draft(state, schedule_id)
        documents = validate_draft_state(state).get(schedule_id, [])
        if len(documents) != expected_version:
            raise WorkflowConflictError("The draft changed; review the new version before applying edits.")
        draft = decode_draft(documents[-1])
        people, leaves, occupied = self._guest_dated_inputs(state, draft)
        return edit_draft(draft, changes, people=people, leaves=leaves, occupied=occupied, locks=locks,
            **ordinary_history_arguments(draft, self._guest_current_publications(state)))

    def dated_repair_preview(self, schedule_id, *, expected_version, changes=None, locks=None, exclusions=(), editable_keys=None):
        from nicegui_app.services.dated_repair import preview_repair
        from nicegui_app.services.guest_publication import require_editable_publication_draft
        self._require_read()
        draft_identity(schedule_id)
        draft_version(expected_version)
        edit_payload(changes or {})
        view = self._view()
        state = view.state
        require_editable_publication_draft(state,schedule_id)
        documents = validate_draft_state(state).get(schedule_id, [])
        if len(documents) != expected_version:
            raise WorkflowConflictError("The draft changed; reload before comparing proposals.")
        snapshot = draft_reference_snapshot(state,(schedule_id,expected_version))
        history = None
        if isinstance(snapshot.draft,CpDraft):
            people, leaves, occupied, history = self._guest_cp_inputs(state,snapshot.draft.schedule.dates,
                snapshot.draft.leaves,year_start=snapshot.draft.policy_ref.year_start)
        else:
            people, leaves, occupied = self._guest_publication_inputs(state,snapshot.draft)
        preview = preview_repair(snapshot,people=people,leaves=leaves,occupied=occupied,
            changes=changes,locks=locks,exclusions=exclusions,history=history,editable_keys=editable_keys,
            **ranking_history_arguments(snapshot.draft, self._guest_current_publications(state)))
        if self._view().revision != view.revision:
            raise WorkflowConflictError("Inputs changed during the search; compare again.")
        return preview

    def dated_draft_command_result(self, *, command_id):
        self._require_read()
        command_id = guest_policy_command_id(command_id)
        if not self._bound:
            raise WorkflowError("The demo workspace is still connecting.")
        view = self._view()
        receipt = self._registry.command_result(session_id=view.session_id, workspace_id=view.workspace_id,
                                                tab_id=view.tab_id, command_id=command_id)
        if receipt is None or receipt.draft_result_reference is None:
            return None
        return DatedDraftCommandResult(command_id, draft_reference_snapshot(receipt.state, receipt.draft_result_reference),
                                       "not_applicable", True)

    def dated_draft_snapshot(self, schedule_id: str, *, version: int | None = None):
        self._require_read()
        draft_identity(schedule_id)
        state = self._state()
        documents = validate_draft_state(state).get(schedule_id)
        if documents is None:
            raise WorkflowError("Guest dated draft was not found.")
        return draft_reference_snapshot(state, (schedule_id, len(documents) if version is None else version))

    def _guest_dated_inputs(self, state, monday):
        return self._guest_publication_inputs(state, monday)

    def _guest_dated_directory_inputs(self, state, monday):
        people = tuple(sorted(self._active_prefects(state), key=lambda person: person.id))
        ids = {person.id for person in people}
        leaves = tuple(sorted((identity, monday + timedelta(days=int(day)))
                              for identity, days in self._leave_days(state, monday).items() for day in days if identity in ids))
        return people, leaves

    def _guest_capture_dated(self, state, reference, monday, *, exceptions, assist_mode, history_multiplier,
                             fixed_cells=(), assist_choices=(), generation_seed=None, effective_policies=(), exclude=None,
                             output_style="sing_yin_regular_weekly_v1", operational_events=()):
        from nicegui_app.services.dated_draft_workflow import DatedCalculation
        current = tuple(value for value in self._guest_current_publications(state)
                        if value.identity.value != exclude)
        people, leaves, occupied = self._guest_publication_inputs(state, monday, publications=current)
        previous = {}
        publications = {value.source.identity: value for value in current}
        prior = []
        for identity, documents in validate_draft_state(state).items():
            draft = decode_draft(documents[-1])
            if draft_kind(draft) != "weekly" or draft.schedule.dates[0] >= monday:
                continue
            publication = publications.get(identity)
            if publication is not None and publication.status == "withdrawn" and not any(
                entry[0] == publication.version
                for entry in state.get("publicationRebuilds", {}).get(publication.identity.value, [])
            ):
                continue
            prior.append(publication.plan if publication is not None and publication.status == "published" else draft)
        prior.sort(key=lambda draft: draft.schedule.dates[0])
        if prior:
            previous = {SchoolDay(cell.key.duty_date.weekday()): cell.prefect_id for cell in prior[-1].cells
                        if cell.key.business is BusinessId.ASSIST_IN_CHARGE and cell.state == "assigned"}
        friday_reference = dict(effective_policies)[monday + timedelta(days=4)] if effective_policies else reference
        rotation = friday_reference.policy.supervisor_rotation
        history = supervisor_history(rotation, effective_occupancy(current), monday + timedelta(days=4)) if rotation is not None else ()
        return DatedCalculation("", 0, reference, monday, people, leaves, occupied,
            tuple(sorted(previous.items())), exceptions, assist_mode, history_multiplier,
            fixed_cells=fixed_cells, assist_choices=assist_choices, generation_seed=generation_seed,
            supervisor_history=history, effective_policies=effective_policies, output_style=output_style,
            operational_events=operational_events,
            **ordinary_history_arguments(reference, current, effective_policies=effective_policies))

    def _guest_generate_dated(self, state, reference, monday, *, exceptions, assist_mode, history_multiplier, fixed_cells=(), assist_choices=(), generation_seed=None, effective_policies=(), operational_events=()):
        calculation = self._guest_capture_dated(state, reference, monday, exceptions=exceptions,
            assist_mode=assist_mode, history_multiplier=history_multiplier, fixed_cells=fixed_cells,
            assist_choices=assist_choices, generation_seed=generation_seed, effective_policies=effective_policies,
            operational_events=operational_events)
        draft, ownership = calculation.calculate()
        for person in state.get("prefects", []):
            if person["id"] in ownership:
                person["fixedGeneralDuty"] = ownership[person["id"]]
                person["version"] = int(person.get("version", 1)) + 1
        return draft

    def create_dated_weekly_draft(self, year_start, policy_revision, week_start, *, command_id,
                                  exceptions=ScheduleExceptions(), assist_mode=AssistAssignmentMode.LEGACY_FIXED_WEEKDAY,
                                  history_multiplier=1.0, assist_choices=(), calendar_revisions=()):
        self._require_modify()
        if type(week_start) is not date or week_start.weekday() != 0 or not isinstance(assist_mode, AssistAssignmentMode):
            raise WorkflowError("Select an actual Monday and supported Assist mode.")
        assist_choices, seed = selection_intent(assist_choices, command_id)
        payload = {"year": year_start, "policyRevision": policy_revision, "monday": week_start.isoformat(),
                   "exceptions": exception_payload(exceptions), "assistMode": assist_mode.value, "multiplier": history_multiplier}
        if assist_choices:
            payload.update(selection_payload(assist_choices, seed))
        from nicegui_app.services.policy_calendars import calendar_review_payload
        payload.update(calendar_review_payload(calendar_revisions))

        def create(view, state):
            reference = PolicySettings(GuestPolicyRepository(self._registry, view, self._commit)).current(year_start)
            if type(policy_revision) is not int or reference.revision != policy_revision:
                raise PolicyVersionConflict("Review the current policy before generating.")
            if any(draft_kind(draft) == "weekly" and draft.schedule.dates[0] == week_start
                   for draft in (decode_draft(documents[0]) for documents in validate_draft_state(state).values())):
                raise WorkflowConflictError("This week already has a dated draft; reopen it.")
            from roster_core.dated_draft import _compiled_policy_schedule
            reference, effective, events = self._guest_calendar_week(state, reference, week_start, calendar_revisions)
            validate_selection_update(assist_choices, _compiled_policy_schedule(reference, week_start, exceptions, None, effective, events))
            identity = "DRAFT-" + hashlib.sha256(guest_policy_command_id(command_id).encode("utf-8")).hexdigest()[:32]
            draft = self._guest_generate_dated(state, reference, week_start, exceptions=exceptions,
                                               assist_mode=assist_mode, history_multiplier=history_multiplier,
                                               assist_choices=assist_choices, generation_seed=seed,
                                               effective_policies=effective, operational_events=events)
            state.setdefault("datedDrafts", {})[identity] = [encode_draft(draft)]
            return identity, 1

        return self._run_guest_dated("dated_draft_created", command_id, payload, create, expected_version=0)

    def regenerate_dated_draft(self, schedule_id, *, expected_version, command_id, assist_choices=None):
        return self._change_guest_dated(schedule_id, expected_version, command_id, "dated_draft_regenerated", assist_choices=assist_choices)

    def adopt_dated_draft_policy(self, schedule_id, policy_revision, *, expected_version, command_id, calendar_revisions=()):
        draft_version(policy_revision)
        return self._change_guest_dated(schedule_id, expected_version, command_id, "dated_draft_policy_adopted", policy_revision=policy_revision, calendar_revisions=calendar_revisions)

    def edit_dated_draft(self, schedule_id, changes, *, expected_version, command_id, locks=None, exceptions=None):
        outcome = _DatedCommandOutcome()
        try:
            edit_payload(changes)
            if exceptions is not None:
                exception_payload(exceptions)
            return self._change_guest_dated(schedule_id, expected_version, command_id, "dated_draft_edited", changes=changes, locks=locks, exceptions=exceptions, _outcome=outcome)
        except Exception as error:
            error._command_outcome = outcome
            raise

    def revise_dated_exceptions(self, schedule_id, exceptions, *, expected_version, command_id):
        exception_payload(exceptions)
        return self._change_guest_dated(schedule_id, expected_version, command_id,
            "dated_draft_exceptions_revised", exceptions=exceptions)

    def _guest_calendar_week(self, state, reference, monday, revisions):
        from nicegui_app.services.guest_policy_calendars import calendar_snapshot
        from nicegui_app.services.policy_calendars import calendar_years, select_calendar_week
        snapshots = tuple(calendar_snapshot(state, year) for year in calendar_years(monday))
        return select_calendar_week(reference, monday, snapshots, revisions)

    def _change_guest_dated(self, identity, expected, command_id, operation, *, policy_revision=None, changes=None, exceptions=None, locks=None, assist_choices=None, calendar_revisions=(), _outcome=None):
        from roster_core.dated_draft import locked_cells
        from nicegui_app.services.dated_draft_types import lock_payload
        self._require_modify()
        draft_identity(identity)
        draft_version(expected)
        changes = dict(changes) if changes is not None else None
        payload = {"scheduleId": identity, "expectedVersion": expected, "policyRevision": policy_revision,
                   "changes": edit_payload(changes) if changes is not None else None}
        from nicegui_app.services.policy_calendars import calendar_review_payload
        payload.update(calendar_review_payload(calendar_revisions))
        if exceptions is not None:
            payload["exceptions"] = exception_payload(exceptions)
        if locks is not None:
            payload["locks"] = lock_payload(locks)

        if assist_choices is not None:
            selected_choices, selected_seed = selection_intent(assist_choices, command_id)
            payload.update(selection_payload(selected_choices, selected_seed))

        def change(view, state):
            documents = validate_draft_state(state).get(identity)
            from nicegui_app.services.guest_publication import require_editable_publication_draft
            require_editable_publication_draft(state, identity)
            if documents is None or len(documents) != expected:
                raise WorkflowConflictError("This dated draft changed; reload before editing.")
            old = decode_draft(documents[-1])
            reference = old.policy_ref
            choice_args = dict(assist_choices=old.assist_choices, generation_seed=old.generation_seed) if not isinstance(old, CpDraft) else {}
            if assist_choices is not None:
                if isinstance(old, CpDraft):
                    raise WorkflowError("Daily Assist selection applies only to the ordinary rule profile.")
                validate_selection_update(selected_choices, old.schedule, old.assist_choices)
                choice_args = dict(assist_choices=selected_choices, generation_seed=selected_seed)
            if old.custom is not None:
                if policy_revision is not None:
                    raise WorkflowError("Review the custom document settings instead of adopting a global policy.")
                if changes is None and exceptions is None:
                    draft, _ = prepare_custom(self, state, identity, expected, reference, old.custom, old.custom.unavailability,
                        old.exceptions, getattr(old, "assist_mode", AssistAssignmentMode.LEGACY_FIXED_WEEKDAY),
                        getattr(old, "history_multiplier", 1.0), guest=True, old=old, **choice_args).calculate()
                    documents.append(encode_draft(draft))
                    return identity, expected + 1
            if isinstance(old, CpDraft):
                if policy_revision is not None:
                    raise WorkflowError("CP activity settings require an explicit CP revision, not ordinary policy adoption.")
                if exceptions is not None:
                    from roster_core.cp_draft import revise_cp_exceptions
                    people, leaves, occupied, _ = self._guest_cp_inputs(state, old.schedule.dates, old.leaves, year_start=reference.year_start)
                    draft = revise_cp_exceptions(old, exceptions, people=people, leaves=leaves, occupied=occupied)
                    if changes is not None or locks is not None:
                        draft = edit_draft(draft, changes or {}, people=people, leaves=leaves, occupied=occupied, locks=locks)
                elif changes is None:
                    draft = self._guest_generate_cp(state, old)
                else:
                    people, leaves, occupied, _ = self._guest_cp_inputs(state, old.schedule.dates, old.leaves, year_start=reference.year_start)
                    draft = edit_draft(old, changes, people=people, leaves=leaves, occupied=occupied, locks=locks)
                documents.append(encode_draft(draft))
                return identity, expected + 1
            effective, events = old.effective_policies, old.operational_events
            if policy_revision is not None:
                reference = PolicySettings(GuestPolicyRepository(self._registry, view, self._commit)).current(reference.year_start)
                if reference.revision != policy_revision:
                    raise PolicyVersionConflict("Review the current policy before explicit adoption.")
                reference, effective, events = self._guest_calendar_week(state, reference, old.schedule.dates[0], calendar_revisions)
            if exceptions is not None:
                people, leaves, occupied = self._guest_dated_inputs(state, old)
                history_args = ordinary_history_arguments(old, self._guest_current_publications(state))
                draft = revise_exceptions(old, exceptions, people=people, leaves=leaves, occupied=occupied, **history_args)
                if changes is not None or locks is not None:
                    draft = edit_draft(draft, changes or {}, people=people, leaves=leaves, occupied=occupied, locks=locks, **history_args)
            elif changes is not None:
                people, leaves, occupied = self._guest_dated_inputs(state, old)
                draft = edit_draft(old, changes, people=people, leaves=leaves, occupied=occupied, locks=locks,
                    **ordinary_history_arguments(old, self._guest_current_publications(state)))
            else:
                draft = self._guest_generate_dated(state, reference, old.schedule.dates[0], exceptions=old.exceptions,
                                                   assist_mode=old.assist_mode, history_multiplier=old.history_multiplier, fixed_cells=locked_cells(old),
                                                   effective_policies=effective, operational_events=events, **choice_args)
            documents.append(encode_draft(draft))
            return identity, expected + 1

        return self._run_guest_dated(operation, command_id, payload, change, expected_version=expected, **({"_outcome": _outcome} if _outcome is not None else {}))

    def _run_guest_dated(self, operation, command_id, payload, action, *, expected_version, _outcome=None):
        self._require_modify()
        command_id = guest_policy_command_id(command_id)
        if not self._bound:
            raise WorkflowError("The demo workspace is still connecting.")
        if _outcome is not None:
            _outcome.evidence = "unknown"
        view = self._view()
        digest = operation_fingerprint(operation, payload)
        replay = self._replay_guest_publication_command(view, command_id, digest)
        if replay is None:
            state = deepcopy(view.state)
            if _outcome is not None:
                # Only the isolated copy is prepared; the registry is untouched.
                _outcome.evidence = "not_started"
            reference = action(view, state)
            if _outcome is not None:
                _outcome.evidence = "unknown"
            replay = self._commit(view, state, operation, command_id=command_id, request_digest=digest,
                                  draft_result_reference=reference)
        snapshot = draft_reference_snapshot(replay.state, replay.draft_result_reference)
        expected_id = payload.get("scheduleId", "DRAFT-" + hashlib.sha256(command_id.encode("utf-8")).hexdigest()[:32])
        if snapshot.schedule_id != expected_id or snapshot.version != expected_version + 1:
            raise WorkflowError("Guest dated receipt does not identify its original revision.")
        result = DatedDraftCommandResult(command_id, snapshot, "not_applicable", replay.replayed)
        if _outcome is not None:
            _outcome.record_guest(result)
        return result
