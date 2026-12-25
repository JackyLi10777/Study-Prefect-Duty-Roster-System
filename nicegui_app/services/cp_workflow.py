"""CP activity inputs reuse the dated command, publication and recovery owners."""
from dataclasses import dataclass, replace
from datetime import date
import hashlib

from sqlalchemy import select

from roster_core.cp_draft import CpDraft, CpPolicyRevision, generate_cp_draft, edit_cp_draft, revise_cp_exceptions
from roster_core.dated_draft import DutyCommitment, locked_cells
from roster_core.publication import effective_occupancy
from roster_core.service_minutes import scheduled_service_minutes
from roster_policy.configurable import ScheduleExceptions, ScheduleMode, compile_cp
from roster_policy.policy_codec import encode_cp_policy
from nicegui_app.persistence.models import PrefectRecord
from nicegui_app.services.dated_draft_types import exception_payload, draft_identity, draft_version, require_draft_dates
from nicegui_app.services.policy_calendars import (
    ActivityCalendarReview, activity_calendar_payload, bind_activity_calendar, frozen_activity_calendar,
)
from nicegui_app.services.workflow_types import WorkflowError, WorkflowConflictError


@dataclass(frozen=True)
class CpPersonChoice:
    person_id: str
    name: str
    class_name: str = ""
    form: str = ""


def activity_payload(reference, start, end, dates, confirmed, leaves, exceptions):
    if not isinstance(reference, CpPolicyRevision) or reference.revision != 1:
        raise WorkflowError("A new CP activity requires its explicitly reviewed first policy revision.")
    schedule = compile_cp(reference.policy, start=start, end=end, selected_dates=dates,
                          rooms_confirmed=confirmed, exceptions=exceptions)
    if any(type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str
           or pair[1] not in schedule.dates for pair in leaves):
        raise WorkflowError("CP unavailability requires a person and a selected actual date.")
    return {"mode": "cp", "year": reference.year_start, "policyRevision": reference.revision,
            "policy": encode_cp_policy(reference.policy), "start": start.isoformat(), "end": end.isoformat(),
            "dates": [day.isoformat() for day in schedule.dates], "roomsConfirmed": confirmed,
            "leaves": sorted([[person, day.isoformat()] for person, day in leaves]),
            "exceptions": exception_payload(exceptions)}, schedule.dates


def revised_cp_reference(old, requested):
    if not isinstance(old, CpDraft) or old.custom is not None or requested.year_start != old.policy_ref.year_start:
        raise WorkflowError("CP settings can only revise the same activity and school year.")
    return replace(requested, revision=old.policy_ref.revision + 1)


def cp_inputs(people, current, dates, leaves, *, year_start, exclude=None):
    people = tuple(sorted(people, key=lambda person: person.id))
    active = {person.id for person in people}
    dates = frozenset(dates)
    occupied = tuple(DutyCommitment.from_occupied(item)
        for item in effective_occupancy(current)
        if item.schedule_id != exclude and item.person_id in active and item.duty_date in dates)
    relevant = tuple(value for value in current if value.plan.schedule.mode is ScheduleMode.CP
                     and value.plan.policy_ref.year_start == year_start and value.identity != exclude)
    history = ()
    if relevant:
        all_dates = tuple(day for value in relevant for day in value.plan.schedule.dates)
        report = scheduled_service_minutes(relevant, start=min(all_dates), end=max(all_dates))
        history = tuple((row.person_id, row.cp_minutes, len(row.entries)) for row in report.people if row.person_id in active)
    totals = {row[0]: row[1:] for row in history}
    # Candidate ranking uses CP facts too, never ordinary/manual fairness anchors.
    people = tuple(replace(person, history_weight=totals.get(person.id, (0, 0))[0],
                           history_duties=totals.get(person.id, (0, 0))[1]) for person in people)
    return people, tuple(pair for pair in leaves if pair[0] in active), occupied, history


@dataclass(frozen=True)
class CpCalculation:
    identity: str
    expected_version: int
    reference: CpPolicyRevision
    start: date
    end: date
    dates: tuple[date, ...]
    people: tuple
    leaves: tuple
    occupied: tuple
    history: tuple
    exceptions: ScheduleExceptions
    original: CpDraft | None = None
    changes: tuple = ()
    rebuild: tuple | None = None
    revised_exceptions: ScheduleExceptions | None = None
    locks: tuple | None = None
    fixed_cells: tuple = ()
    calendar: ActivityCalendarReview = ActivityCalendarReview()

    def calculate(self):
        if self.original is not None:
            original = self.original
            if self.revised_exceptions is not None:
                original = revise_cp_exceptions(original, self.revised_exceptions, people=self.people,
                                               leaves=self.leaves, occupied=self.occupied)
            value = edit_cp_draft(original, dict(self.changes), people=self.people,
                                  leaves=self.leaves, occupied=self.occupied, locks=self.locks)
        else:
            value = generate_cp_draft(self.reference, start=self.start, end=self.end, selected_dates=self.dates, people=self.people,
                rooms_confirmed=True, leaves=self.leaves, occupied=self.occupied,
                history=self.history, exceptions=self.exceptions, locked_cells=self.fixed_cells,
                operational_events=self.calendar.events, operational_calendar_versions=self.calendar.versions)
        return value, {}


class CpWorkflowMixin:
    def activity_scenario_preview(self, baseline, proposed, **options):
        from nicegui_app.services.activity_scenarios import activity_scenario_preview
        return activity_scenario_preview(self, baseline, proposed, **options)

    def revise_cp_draft(self, schedule_id, policy, start, end, selected_dates, *, expected_version,
                        rooms_confirmed, command_id, leaves=(), exceptions=ScheduleExceptions(), calendar_revisions=None):
        self._require_policy_actor()
        draft_identity(schedule_id)
        draft_version(expected_version)
        reference = CpPolicyRevision(start.year if start.month >= 9 else start.year - 1, 1, policy)
        leaves = tuple(leaves)
        payload, dates = activity_payload(reference, start, end, tuple(selected_dates), rooms_confirmed, leaves, exceptions)
        payload.update(scheduleId=schedule_id, expectedVersion=expected_version)
        payload.update(activity_calendar_payload(dates, calendar_revisions))
        def change(session):
            self._require_editable_publication_draft(session, schedule_id)
            current = self._read_dated_draft(session, schedule_id)
            old = current.draft
            if current.version != expected_version:
                raise WorkflowConflictError("The CP draft changed; reload before changing settings.")
            revised = revised_cp_reference(old, reference)
            require_draft_dates(old, dates)
            people, active_leaves, occupied, history = self._cp_inputs(session, dates, leaves, year_start=revised.year_start)
            if len(active_leaves) != len(leaves):
                raise WorkflowError("CP unavailability must identify an active person.")
            return CpCalculation(schedule_id, expected_version, revised, start, end, dates,
                                 people, leaves, occupied, history, exceptions, fixed_cells=locked_cells(old),
                                 calendar=bind_activity_calendar(self, session, dates, calendar_revisions, prior=old))
        return self._run_dated_command("cp_draft_settings_revised", command_id, payload, change, expected_version=expected_version)

    def cp_people_choices(self, *, only_assist=False, dates=None) -> tuple[CpPersonChoice, ...]:
        self._require_policy_actor()
        if dates is not None:
            from nicegui_app.services.daily_assist import selection_dates
            from nicegui_app.services.effective_availability import project_people
            from roster_core.effective_availability import available_on
            dates = selection_dates(dates)
            with self._session() as session:
                self._begin_consistent_read(session)
                self._require_policy_actor(session=session)
                people = project_people(session, self._active_prefects(session, dates=dates), dates)
                return tuple(CpPersonChoice(p.id, p.name, p.class_name, p.form) for p in sorted(people, key=lambda p: (p.name, p.id))
                    if (not only_assist or p.role.value == "assistant_head") and any(available_on(p, day) for day in dates))
        with self._session() as session:
            return tuple(CpPersonChoice(*row) for row in session.execute(
                select(PrefectRecord.id, PrefectRecord.name_zh, PrefectRecord.class_name, PrefectRecord.form).where(PrefectRecord.active.is_(True),
                    PrefectRecord.role_code == "assistant_head" if only_assist else True)
                .order_by(PrefectRecord.name_zh, PrefectRecord.id)))

    def _cp_inputs(self, session, dates, leaves, *, year_start, exclude=None, publications=None):
        from nicegui_app.services.effective_availability import project_people
        people = project_people(session, self._active_prefects(session, dates=dates), dates, rule_profile="cp")
        current = self._current_publications(session) if publications is None else publications
        return cp_inputs(people, current, dates, leaves,
                         year_start=year_start, exclude=exclude)

    def _capture_cp(self, session, identity, expected, draft, *, edit=None, rebuild=None, exceptions=None, locks=None):
        people, leaves, occupied, history = self._cp_inputs(session, draft.schedule.dates, draft.leaves,
                                                          year_start=draft.policy_ref.year_start)
        return CpCalculation(identity, expected, draft.policy_ref, draft.start, draft.end, draft.schedule.dates,
            people, leaves, occupied, history, draft.exceptions,
            original=draft if edit is not None or exceptions is not None else None,
            changes=tuple((edit or {}).items()), rebuild=rebuild, revised_exceptions=exceptions, locks=locks,
            fixed_cells=locked_cells(draft) if rebuild is None else (),
            calendar=frozen_activity_calendar(draft, draft.schedule.dates))

    def create_cp_draft(self, reference, start, end, selected_dates, *, rooms_confirmed, command_id,
                        leaves=(), exceptions=ScheduleExceptions(), calendar_revisions=None):
        from roster_core.command_identity import normalize_command_id
        self._require_policy_actor()
        leaves = tuple(leaves)
        payload, dates = activity_payload(reference, start, end, tuple(selected_dates), rooms_confirmed, leaves, exceptions)
        payload.update(activity_calendar_payload(dates, calendar_revisions))
        def create(session):
            people, active_leaves, occupied, history = self._cp_inputs(session, dates, leaves, year_start=reference.year_start)
            if len(active_leaves) != len(leaves):
                raise WorkflowError("CP unavailability must identify an active person.")
            identity = "DRAFT-" + hashlib.sha256(normalize_command_id(command_id).encode()).hexdigest()[:32]
            return CpCalculation(identity, 0, reference, start, end, dates, people, leaves, occupied, history, exceptions,
                                 calendar=bind_activity_calendar(self, session, dates, calendar_revisions))
        return self._run_dated_command("dated_draft_created", command_id, payload, create, expected_version=0)


class GuestCpWorkflowMixin:
    def activity_scenario_preview(self, baseline, proposed, **options):
        from nicegui_app.services.activity_scenarios import guest_activity_scenario_preview
        return guest_activity_scenario_preview(self, baseline, proposed, **options)

    def revise_cp_draft(self, schedule_id, policy, start, end, selected_dates, *, expected_version,
                        rooms_confirmed, command_id, leaves=(), exceptions=ScheduleExceptions(), calendar_revisions=None):
        from roster_core.schedule_draft import decode_draft, encode_draft
        from nicegui_app.services.guest_dated_drafts import validate_draft_state
        from nicegui_app.services.guest_publication import require_editable_publication_draft
        self._require_modify()
        draft_identity(schedule_id)
        draft_version(expected_version)
        reference = CpPolicyRevision(start.year if start.month >= 9 else start.year - 1, 1, policy)
        leaves = tuple(leaves)
        payload, dates = activity_payload(reference, start, end, tuple(selected_dates), rooms_confirmed, leaves, exceptions)
        payload.update(scheduleId=schedule_id, expectedVersion=expected_version)
        payload.update(activity_calendar_payload(dates, calendar_revisions))
        def change(view, state):
            require_editable_publication_draft(state, schedule_id)
            documents = validate_draft_state(state).get(schedule_id)
            if documents is None or len(documents) != expected_version:
                raise WorkflowConflictError("The CP draft changed; reload before changing settings.")
            old = decode_draft(documents[-1])
            revised = revised_cp_reference(old, reference)
            require_draft_dates(old, dates)
            people, active_leaves, occupied, history = self._guest_cp_inputs(state, dates, leaves, year_start=revised.year_start)
            if len(active_leaves) != len(leaves):
                raise WorkflowError("CP unavailability must identify an active person.")
            calendar = bind_activity_calendar(self, state, dates, calendar_revisions, prior=old, guest=True)
            value = generate_cp_draft(revised, start=start, end=end, selected_dates=dates, people=people,
                rooms_confirmed=True, leaves=leaves, occupied=occupied, history=history, exceptions=exceptions,
                locked_cells=locked_cells(old), operational_events=calendar.events, operational_calendar_versions=calendar.versions)
            documents.append(encode_draft(value))
            return schedule_id, expected_version + 1
        return self._run_guest_dated("cp_draft_settings_revised", command_id, payload, change, expected_version=expected_version)

    def cp_people_choices(self, *, only_assist=False, dates=None) -> tuple[CpPersonChoice, ...]:
        self._require_read()
        if dates is not None:
            from nicegui_app.services.daily_assist import selection_dates
            selection_dates(dates)
        return tuple(sorted((CpPersonChoice(item["id"], item["nameZh"], item.get("className", ""), item.get("form", "")) for item in self._state().get("prefects", [])
            if item.get("active", True) and (not only_assist or item.get("roleCode", item.get("role")) == "assistant_head")), key=lambda item: (item.name, item.person_id)))

    def _guest_cp_inputs(self, state, dates, leaves, *, year_start, exclude=None):
        people = self._active_prefects(state)
        return cp_inputs(people, self._guest_current_publications(state), dates, leaves,
                         year_start=year_start, exclude=exclude)

    def _guest_generate_cp(self, state, draft, *, preserve_locks=True):
        people, leaves, occupied, history = self._guest_cp_inputs(state, draft.schedule.dates, draft.leaves,
                                                                 year_start=draft.policy_ref.year_start)
        return generate_cp_draft(draft.policy_ref, start=draft.start, end=draft.end, selected_dates=draft.schedule.dates, people=people,
            rooms_confirmed=True, leaves=leaves, occupied=occupied, history=history, exceptions=draft.exceptions,
            locked_cells=locked_cells(draft) if preserve_locks else (), operational_events=draft.operational_events,
            operational_calendar_versions=draft.operational_calendar_versions)

    def create_cp_draft(self, reference, start, end, selected_dates, *, rooms_confirmed, command_id,
                        leaves=(), exceptions=ScheduleExceptions(), calendar_revisions=None):
        from nicegui_app.services.guest_policy import guest_policy_command_id
        from roster_core.schedule_draft import encode_draft
        self._require_modify()
        leaves = tuple(leaves)
        payload, dates = activity_payload(reference, start, end, tuple(selected_dates), rooms_confirmed, leaves, exceptions)
        payload.update(activity_calendar_payload(dates, calendar_revisions))
        def create(view, state):
            people, active_leaves, occupied, history = self._guest_cp_inputs(state, dates, leaves, year_start=reference.year_start)
            if len(active_leaves) != len(leaves):
                raise WorkflowError("CP unavailability must identify an active person.")
            calendar = bind_activity_calendar(self, state, dates, calendar_revisions, guest=True)
            value = generate_cp_draft(reference, start=start, end=end, selected_dates=dates, people=people, rooms_confirmed=True,
                leaves=leaves, occupied=occupied, history=history, exceptions=exceptions, operational_events=calendar.events,
                operational_calendar_versions=calendar.versions)
            identity = "DRAFT-" + hashlib.sha256(guest_policy_command_id(command_id).encode()).hexdigest()[:32]
            state.setdefault("datedDrafts", {})[identity] = [encode_draft(value)]
            return identity, 1
        return self._run_guest_dated("dated_draft_created", command_id, payload, create, expected_version=0)
