"""Read-only CP/custom comparisons captured through existing scheduling inputs."""
from dataclasses import replace
from datetime import date, timedelta

from sqlalchemy import select

from roster_core.cp_draft import CpPolicyRevision
from roster_core.policy_scenarios import ScenarioSource
from roster_core.publication import PublicationId
from roster_policy import SchoolDay
from nicegui_app.persistence.models import LeaveDeclarationRecord
from nicegui_app.services.dated_draft_types import draft_identity, draft_version
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError


def _validate_pair(baseline, proposed):
    from roster_core.activity_scenarios import validate_activity_spec
    validate_activity_spec(baseline)
    validate_activity_spec(proposed)
    if (type(baseline.reference) is not type(proposed.reference)
            or baseline.reference.year_start != proposed.reference.year_start
            or (baseline.custom is None) != (proposed.custom is None)):
        raise WorkflowError('Compare the same activity type, rule profile and school year.')


def _source(source_id, expected_version, expected_publication_version, publications, read_draft):
    if source_id is None:
        if expected_version is not None or expected_publication_version is not None:
            raise WorkflowError('A reviewed version needs its explicit source roster.')
        return None
    draft_version(expected_version)
    if expected_publication_version is not None:
        draft_version(expected_publication_version)
    if type(source_id) is not str:
        raise WorkflowError('Choose an existing draft or published roster.')
    if source_id.startswith('ROSTER-'):
        identity = PublicationId(source_id)
        publication = next((item for item in publications if item.identity == identity), None)
        if (publication is None or publication.status != 'published'
                or publication.version != expected_version
                or expected_publication_version not in (None, expected_version)):
            raise WorkflowConflictError('The published source changed. Open its current version before comparing.')
        return ScenarioSource(source_id, publication.version, 'published', publication.plan, source_id)
    draft_identity(source_id)
    draft = read_draft(source_id)
    if draft.version != expected_version:
        raise WorkflowConflictError('The source draft changed. Reload it before comparing.')
    publication = next((item for item in publications if item.source.identity == source_id), None)
    if publication is not None and publication.status == 'published':
        if type(expected_publication_version) is not int or publication.version != expected_publication_version:
            raise WorkflowConflictError('This draft has a published version. Review that version before comparing.')
        return ScenarioSource(publication.identity.value, publication.version, 'published',
                              publication.plan, publication.identity.value)
    if expected_publication_version is not None:
        raise WorkflowConflictError('The reviewed publication is no longer current. Reload before comparing.')
    return ScenarioSource(source_id, draft.version, 'draft', draft.draft)


def _dates(baseline, proposed, source):
    if source is not None:
        plan = source.plan
        if (type(plan.policy_ref) is not type(proposed.reference)
                or plan.policy_ref.year_start != proposed.reference.year_start
                or (plan.custom is None) != (proposed.custom is None)):
            raise WorkflowError('The source belongs to a different activity type, rule profile or school year.')
    return tuple(sorted(set(proposed.dates) | set(source.plan.schedule.dates if source else baseline.dates)))


def _capture(people, publications, dates, baseline, proposed, source, declared=(), *, storage, guest=False):
    from roster_core.activity_scenarios import ActivityScenarioInputs
    from nicegui_app.services.cp_workflow import cp_inputs
    from nicegui_app.services.custom_workflow import weekly_inputs, bind_custom_reference, saved_custom_policy

    remaining = tuple(item for item in publications
                      if source is None or item.identity.value != source.publication_id)
    active = {person.id for person in people}
    ordinary_history = None
    requested = (proposed,) if source is not None else (baseline, proposed)
    if any(person not in active for spec in requested for person, _ in spec.leaves):
        raise WorkflowError('Unavailability must identify a current person in this activity.')
    if isinstance(proposed.reference, CpPolicyRevision):
        people, _, occupied, history = cp_inputs(people, remaining, dates, (),
                                                year_start=proposed.reference.year_start)
    else:
        session = None if guest else storage
        people, stored_leaves, occupied = weekly_inputs(people, remaining, dates, declared, session=session)
        saved = saved_custom_policy(storage, proposed.reference.year_start, guest=guest)
        history = ()
        from nicegui_app.services.ordinary_history import capture_ordinary_history, series_for_source, has_published_limits
        if (source is not None or any(spec.reference.policy.uses_allocation for spec in requested)
                or has_published_limits(publications)):
            ordinary_history = capture_ordinary_history(publications, session=session,
                exclude=series_for_source(publications, source.identity) if source else None)
        def with_declared(spec):
            leaves = tuple(sorted(set(spec.leaves) | {pair for pair in stored_leaves if pair[1] in spec.dates}))
            # Custom.unavailability remains the user's explicit selection;
            # actual declared leave belongs only to the calculation snapshot.
            return replace(spec, leaves=leaves, reference=bind_custom_reference(spec.reference, active, saved))
        # A saved source remains its exact historical arrangement.
        if source is None:
            baseline = with_declared(baseline)
        proposed = with_declared(proposed)
    return ActivityScenarioInputs(tuple(people), occupied, history, source, ordinary_history), baseline, proposed


def activity_scenario_preview(workflow, baseline, proposed, *, source_id=None,
                              expected_version=None, expected_publication_version=None):
    from roster_core.activity_scenarios import build_activity_comparison
    from nicegui_app.services.effective_availability import project_people

    workflow._require_policy_actor()
    _validate_pair(baseline, proposed)
    year = proposed.reference.year_start
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        workflow._require_calendar_actor(year, session=session)
        publications = workflow._current_publications(session)
        source = _source(source_id, expected_version, expected_publication_version, publications,
                         lambda identity: workflow._read_dated_draft(session, identity))
        dates = _dates(baseline, proposed, source)
        profile = 'cp' if isinstance(proposed.reference, CpPolicyRevision) else 'weekly'
        people = project_people(session, workflow._active_prefects(session, dates=dates), dates, rule_profile=profile)
        declared = ()
        if profile == 'weekly':
            first, last = dates[0] - timedelta(days=dates[0].weekday()), dates[-1] - timedelta(days=dates[-1].weekday())
            rows = session.execute(select(LeaveDeclarationRecord.prefect_id, LeaveDeclarationRecord.day, LeaveDeclarationRecord.week_start)
                .where(LeaveDeclarationRecord.week_start.between(first, last), LeaveDeclarationRecord.active.is_(True)))
            declared = tuple((person, monday + timedelta(days=int(SchoolDay[day]))) for person, day, monday in rows)
        inputs, baseline, proposed = _capture(people, publications, dates, baseline, proposed, source, declared, storage=session)
        stamp = workflow._dated_input_stamp(session)
    result = build_activity_comparison(inputs, baseline, proposed)
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        workflow._require_calendar_actor(year, session=session)
        if stamp != workflow._dated_input_stamp(session):
            raise WorkflowConflictError('People or arrangements changed during the comparison. Compare again.')
    return result


def guest_activity_scenario_preview(workflow, baseline, proposed, *, source_id=None,
                                    expected_version=None, expected_publication_version=None):
    from roster_core.activity_scenarios import build_activity_comparison
    from nicegui_app.services.guest_dated_drafts import draft_reference_snapshot, validate_draft_state

    workflow._require_read()
    _validate_pair(baseline, proposed)
    view = workflow._view()
    state = view.state
    publications = workflow._guest_current_publications(state)
    def read_draft(identity):
        documents = validate_draft_state(state).get(identity)
        if not documents:
            raise WorkflowError('The selected source draft was not found.')
        return draft_reference_snapshot(state, (identity, len(documents)))
    source = _source(source_id, expected_version, expected_publication_version, publications, read_draft)
    dates = _dates(baseline, proposed, source)
    declared = tuple((row['prefectId'], date.fromisoformat(row['weekStart']) + timedelta(days=int(SchoolDay[row['day']])))
        for row in state.get('preGenerationLeave', ()) if row.get('active', True))
    inputs, baseline, proposed = _capture(tuple(workflow._active_prefects(state)), publications,
                                         dates, baseline, proposed, source, declared, storage=state, guest=True)
    result = build_activity_comparison(inputs, baseline, proposed)
    workflow._require_read()
    if view.revision != workflow._view().revision:
        raise WorkflowConflictError('Inputs changed during the comparison. Compare again.')
    return result
