"""Custom document settings reuse weekly/CP calculations and dated transactions."""
from dataclasses import dataclass, replace
from datetime import date, timedelta
import hashlib

from sqlalchemy import select

from roster_core.command_identity import normalize_command_id
from roster_core.cp_draft import CpPolicyRevision, generate_cp_draft
from roster_core.dated_draft import DutyCommitment, generate_draft, locked_cells
from roster_core.policy_settings import PolicyRevision
from roster_core.publication import effective_occupancy
from roster_core.schedule_draft import encode_draft
from roster_policy import AssistAssignmentMode, SchoolDay
from roster_policy.configurable import ScheduleExceptions, ScheduleMode
from roster_policy.custom import CustomSchedule, compile_custom, custom_payload
from roster_policy.policy_codec import encode_cp_policy, encode_weekly_policy
from nicegui_app.persistence.models import LeaveDeclarationRecord
from nicegui_app.services.dated_draft_types import draft_identity, draft_version, exception_payload, require_draft_dates
from nicegui_app.services.publication_types import people_with_publication_fairness
from nicegui_app.services.ordinary_history import ordinary_history_arguments, series_for_source
from nicegui_app.services.policy_calendars import ActivityCalendarReview, activity_calendar_payload, bind_activity_calendar
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError
from nicegui_app.services.custom_templates import CustomTemplateWorkflowMixin
from nicegui_app.services.guest_custom_templates import GuestCustomTemplateMixin


def settings_payload(reference, custom, leaves, exceptions, assist_mode, multiplier):
    if not isinstance(reference, (PolicyRevision, CpPolicyRevision)) or reference.revision != 1:
        raise WorkflowError("Review an explicit first custom policy revision.")
    schedule = compile_custom(reference.policy, custom, year_start=reference.year_start, exceptions=exceptions)
    if not isinstance(assist_mode, AssistAssignmentMode):
        raise WorkflowError("Select a supported Assist mode.")
    if any(type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str or pair[1] not in schedule.dates for pair in leaves):
        raise WorkflowError("Custom unavailability requires a person and a selected date.")
    codec = encode_cp_policy if isinstance(reference, CpPolicyRevision) else encode_weekly_policy
    return {"mode": "custom", "ruleProfile": schedule.mode.value, "year": reference.year_start,
        "policy": codec(reference.policy), "custom": custom_payload(custom),
        "leaves": sorted([[person, day.isoformat()] for person, day in leaves]),
        "exceptions": exception_payload(exceptions), "assistMode": assist_mode.value, "multiplier": multiplier}


def context_dates(dates):
    return frozenset(day + timedelta(days=offset) for day in dates for offset in (-1, 0, 1)
                     if date.min.toordinal() <= day.toordinal() + offset <= date.max.toordinal())


def weekly_inputs(people, current, dates, leaves, *, exclude=None, session=None):
    active = {person.id for person in people}
    horizon = context_dates(dates)
    occupied = tuple(DutyCommitment.from_occupied(item)
        for item in effective_occupancy(current)
        if item.schedule_id != exclude and item.person_id in active and item.duty_date in horizon)
    leaves = tuple(sorted(set(pair for pair in leaves if pair[0] in active and pair[1] in dates)))
    return people_with_publication_fairness(people, current, session=session), leaves, occupied


@dataclass(frozen=True)
class CustomCalculation:
    identity: str
    expected_version: int
    reference: PolicyRevision | CpPolicyRevision
    custom: CustomSchedule
    people: tuple
    leaves: tuple
    occupied: tuple
    history: tuple
    exceptions: ScheduleExceptions
    assist_mode: AssistAssignmentMode
    history_multiplier: float
    fixed_cells: tuple = ()
    rebuild: tuple | None = None
    assist_choices: tuple = ()
    generation_seed: str | None = None
    ordinary_history: object | None = None
    calendar: ActivityCalendarReview = ActivityCalendarReview()

    def calculate(self):
        args = dict(people=self.people, leaves=self.leaves, occupied=self.occupied,
            exceptions=self.exceptions, locked_cells=self.fixed_cells, custom=self.custom,
            operational_events=self.calendar.events, operational_calendar_versions=self.calendar.versions)
        if isinstance(self.reference, CpPolicyRevision):
            draft = generate_cp_draft(self.reference, start=self.custom.start, end=self.custom.end,
                selected_dates=self.custom.dates, rooms_confirmed=True, history=self.history, **args)
        else:
            draft = generate_draft(self.reference, self.custom.dates[0], assist_mode=self.assist_mode,
                history_multiplier=self.history_multiplier, assist_choices=self.assist_choices,
                generation_seed=self.generation_seed, **args,
                **({"ordinary_history": self.ordinary_history} if self.ordinary_history is not None else {}))
        # A custom calculation must not assign new global Assist ownership.
        return draft, {}


def saved_custom_policy(storage, year, *, guest):
    # Custom forms choose their own hours and posts. Training proof still
    # comes from the school's saved directory, not the request or a template.
    if guest:
        from nicegui_app.services.guest_policy import validate_policy_state
        stored = validate_policy_state(storage)["years"].get(str(year))
        document = stored["revisions"][-1] if stored else None
    else:
        from nicegui_app.services.sqlite_policy_repository import _read_policy_revision
        saved = _read_policy_revision(storage.connection(), year, None)
        document = saved.document if saved else None
    from roster_policy.policy_codec import decode_weekly_policy
    return decode_weekly_policy(document) if document else None


def bind_custom_reference(reference, active, saved_policy):
    from roster_core.policy_settings import validate_service_eligibility_people, validate_service_assignment_people
    validate_service_eligibility_people(reference.policy, active)
    validate_service_assignment_people(reference.policy, active, saved_policy)
    saved_posts = {post.business: post for post in saved_policy.businesses} if saved_policy else {}
    posts = []
    for post in reference.policy.businesses:
        saved_post = saved_posts.get(post.business)
        if saved_post is None:
            posts.append(replace(post, training_records=()) if post.training_records else post)
        else:
            posts.append(replace(post, training_required=post.training_required or saved_post.training_required,
                                 training_records=saved_post.training_records))
    return replace(reference, policy=replace(reference.policy, businesses=tuple(posts)))


def prepare_custom(owner, storage, identity, expected, reference, custom, leaves, exceptions,
                   assist_mode, multiplier, *, guest=False, old=None, rebuild=None, assist_choices=None, generation_seed=None,
                   calendar_revisions=None):
    publications = owner._guest_current_publications(storage) if guest else owner._current_publications(storage)
    live = {} if guest else {"publications": publications}
    if isinstance(reference, CpPolicyRevision):
        read = owner._guest_cp_inputs if guest else owner._cp_inputs
        people, active_leaves, occupied, history = read(storage, custom.dates, leaves, year_start=reference.year_start, **live)
    else:
        read = owner._guest_custom_weekly_inputs if guest else owner._custom_weekly_inputs
        people, active_leaves, occupied = read(storage, custom, leaves=leaves, **live)
        history = ()
    active = {person.id for person in people}
    if isinstance(reference, PolicyRevision):
        saved = saved_custom_policy(storage, reference.year_start, guest=guest)
        reference = bind_custom_reference(reference, active, saved)
    if any(person not in active for person, _ in leaves):
        raise WorkflowError("Custom unavailability must identify an active person.")
    if old is not None and (old.custom is None or type(old.policy_ref) is not type(reference)
                           or old.policy_ref.year_start != reference.year_start):
        raise WorkflowError("Custom settings cannot change the document kind, rule profile or school year.")
    return CustomCalculation(identity, expected, reference, custom, people, active_leaves, occupied, history,
        exceptions, assist_mode, multiplier, locked_cells(old) if old is not None and rebuild is None else (), rebuild,
        (getattr(old, "assist_choices", ()) if assist_choices is None else assist_choices),
        (getattr(old, "generation_seed", None) if assist_choices is None else generation_seed),
        calendar=bind_activity_calendar(owner, storage, custom.dates, calendar_revisions, prior=old, guest=guest),
        **ordinary_history_arguments(reference, publications, session=None if guest else storage,
            exclude=series_for_source(publications, identity)))


class CustomWorkflowMixin(CustomTemplateWorkflowMixin):
    def _custom_weekly_inputs(self, session, custom, *, leaves=(), exclude=None, publications=None):
        from nicegui_app.services.effective_availability import project_people
        people = project_people(session, self._active_prefects(session, dates=custom.dates), custom.dates)
        horizon = context_dates(custom.dates)
        first = min(horizon) - timedelta(days=min(horizon).weekday())
        last = max(horizon) - timedelta(days=max(horizon).weekday())
        declared = session.execute(select(LeaveDeclarationRecord.prefect_id, LeaveDeclarationRecord.day, LeaveDeclarationRecord.week_start)
            .where(LeaveDeclarationRecord.week_start.between(first, last), LeaveDeclarationRecord.active.is_(True)))
        all_leaves = tuple(leaves) + tuple((person, monday + timedelta(days=int(SchoolDay[day]))) for person, day, monday in declared)
        return weekly_inputs(people, self._current_publications(session) if publications is None else publications,
            custom.dates, all_leaves, exclude=exclude, session=session)

    def create_custom_draft(self, reference, custom, *, command_id, leaves=None, exceptions=ScheduleExceptions(),
                            assist_mode=AssistAssignmentMode.LEGACY_FIXED_WEEKDAY, history_multiplier=1.0, calendar_revisions=None):
        self._require_policy_actor()
        leaves = custom.unavailability if leaves is None else tuple(leaves)
        custom = replace(custom, unavailability=leaves)
        payload = settings_payload(reference, custom, leaves, exceptions, assist_mode, history_multiplier)
        payload.update(activity_calendar_payload(custom.dates, calendar_revisions))
        identity = "DRAFT-" + hashlib.sha256(normalize_command_id(command_id).encode()).hexdigest()[:32]
        def create(session):
            return prepare_custom(self, session, identity, 0, reference, custom, leaves, exceptions, assist_mode, history_multiplier,
                                  calendar_revisions=calendar_revisions)
        return self._run_dated_command("dated_draft_created", command_id, payload, create, expected_version=0)

    def revise_custom_draft(self, schedule_id, reference, custom, *, expected_version, command_id, leaves=None,
                            exceptions=ScheduleExceptions(), assist_mode=AssistAssignmentMode.LEGACY_FIXED_WEEKDAY,
                            history_multiplier=1.0, calendar_revisions=None):
        self._require_policy_actor()
        draft_identity(schedule_id)
        draft_version(expected_version)
        leaves = custom.unavailability if leaves is None else tuple(leaves)
        custom = replace(custom, unavailability=leaves)
        payload = settings_payload(reference, custom, leaves, exceptions, assist_mode, history_multiplier)
        payload.update(scheduleId=schedule_id, expectedVersion=expected_version)
        payload.update(activity_calendar_payload(custom.dates, calendar_revisions))
        def revise(session):
            self._require_editable_publication_draft(session, schedule_id)
            old = self._read_dated_draft(session, schedule_id)
            if old.version != expected_version:
                raise WorkflowConflictError("Custom settings changed; reload before editing.")
            require_draft_dates(old.draft, custom.dates)
            return prepare_custom(self, session, schedule_id, expected_version,
                replace(reference, revision=old.draft.policy_ref.revision + 1), custom, leaves, exceptions,
                assist_mode, history_multiplier, old=old.draft, calendar_revisions=calendar_revisions)
        return self._run_dated_command("custom_draft_settings_revised", command_id, payload, revise, expected_version=expected_version)


class GuestCustomWorkflowMixin(GuestCustomTemplateMixin):
    def _guest_custom_weekly_inputs(self, state, custom, *, leaves=(), exclude=None):
        people = tuple(self._active_prefects(state))
        all_leaves = tuple(leaves) + tuple((row["prefectId"], date.fromisoformat(row["weekStart"]) + timedelta(days=int(SchoolDay[row["day"]])))
            for row in state.get("preGenerationLeave", []) if row.get("active", True))
        return weekly_inputs(people, self._guest_current_publications(state), custom.dates, all_leaves, exclude=exclude)

    def create_custom_draft(self, reference, custom, *, command_id, leaves=None, exceptions=ScheduleExceptions(),
                            assist_mode=AssistAssignmentMode.LEGACY_FIXED_WEEKDAY, history_multiplier=1.0, calendar_revisions=None):
        self._require_modify()
        leaves = custom.unavailability if leaves is None else tuple(leaves)
        custom = replace(custom, unavailability=leaves)
        payload = settings_payload(reference, custom, leaves, exceptions, assist_mode, history_multiplier)
        payload.update(activity_calendar_payload(custom.dates, calendar_revisions))
        identity = "DRAFT-" + hashlib.sha256(normalize_command_id(command_id).encode()).hexdigest()[:32]
        def create(view, state):
            draft, _ = prepare_custom(self, state, identity, 0, reference, custom, leaves, exceptions,
                assist_mode, history_multiplier, guest=True, calendar_revisions=calendar_revisions).calculate()
            state.setdefault("datedDrafts", {})[identity] = [encode_draft(draft)]
            return identity, 1
        return self._run_guest_dated("dated_draft_created", command_id, payload, create, expected_version=0)

    def revise_custom_draft(self, schedule_id, reference, custom, *, expected_version, command_id, leaves=None,
                            exceptions=ScheduleExceptions(), assist_mode=AssistAssignmentMode.LEGACY_FIXED_WEEKDAY,
                            history_multiplier=1.0, calendar_revisions=None):
        from roster_core.schedule_draft import decode_draft
        from nicegui_app.services.guest_dated_drafts import validate_draft_state
        from nicegui_app.services.guest_publication import require_editable_publication_draft
        self._require_modify()
        draft_identity(schedule_id)
        draft_version(expected_version)
        leaves = custom.unavailability if leaves is None else tuple(leaves)
        custom = replace(custom, unavailability=leaves)
        payload = settings_payload(reference, custom, leaves, exceptions, assist_mode, history_multiplier)
        payload.update(scheduleId=schedule_id, expectedVersion=expected_version)
        payload.update(activity_calendar_payload(custom.dates, calendar_revisions))
        def revise(view, state):
            require_editable_publication_draft(state, schedule_id)
            documents = validate_draft_state(state).get(schedule_id)
            if documents is None or len(documents) != expected_version:
                raise WorkflowConflictError("Custom settings changed; reload before editing.")
            old = decode_draft(documents[-1])
            require_draft_dates(old, custom.dates)
            draft, _ = prepare_custom(self, state, schedule_id, expected_version,
                replace(reference, revision=old.policy_ref.revision + 1), custom, leaves, exceptions,
                assist_mode, history_multiplier, guest=True, old=old, calendar_revisions=calendar_revisions).calculate()
            documents.append(encode_draft(draft))
            return schedule_id, expected_version + 1
        return self._run_guest_dated("custom_draft_settings_revised", command_id, payload, revise, expected_version=expected_version)
