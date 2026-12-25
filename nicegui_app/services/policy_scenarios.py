"""Capture one authorized database view, then simulate without a held session."""
from sqlalchemy import select

from roster_core.policy_scenarios import (
    ScenarioInputs, build_scenario_comparison, select_scenario_source, validate_scenario_request,
)
from roster_core.policy_settings import PolicySettings, PolicyVersionConflict
from roster_policy import AssistAssignmentMode
from roster_policy.configurable import ScheduleExceptions
from nicegui_app.persistence.models import DatedDraftCurrentRecord
from nicegui_app.services.policy_calendars import calendar_years, select_calendar_week
from nicegui_app.services.transaction_policy_repository import TransactionPolicyRepository
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.ordinary_history import capture_ordinary_history, fairness_occupancy, series_for_source


def policy_scenario_preview(workflow, year_start, proposed_policy, week_start, *, expected_revision,
                            history_multiplier=1.0, proposed_history_multiplier=1.0):
    workflow._require_policy_actor()
    validate_scenario_request(year_start, proposed_policy, week_start, history_multiplier, proposed_history_multiplier)
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        workflow._require_calendar_actor(year_start, session=session)
        current = PolicySettings(TransactionPolicyRepository(session, workflow)).current(year_start)
        if type(expected_revision) is not int or current.revision != expected_revision:
            raise PolicyVersionConflict('Review the current policy before comparing scenarios.')
        identities = session.scalars(select(DatedDraftCurrentRecord.schedule_id).where(
            DatedDraftCurrentRecord.mode == 'weekly', DatedDraftCurrentRecord.week_start == week_start))
        snapshots = tuple(workflow._read_dated_draft(session, identity) for identity in identities)
        publications = workflow._current_publications(session)
        source = select_scenario_source(week_start,
            tuple((item.schedule_id, item.version, item.draft) for item in snapshots), publications)
        calendars = tuple(workflow._policy_calendar_snapshot(session, year) for year in calendar_years(week_start))
        reference, effective, events = select_calendar_week(current, week_start, calendars,
            tuple((item.year_start, item.revision) for item in calendars))
        retained_publications = tuple(item for item in publications
            if source is None or item.identity.value != source.publication_id)
        capture = workflow._capture_dated_calculation(session, '', 0, reference, week_start,
            exceptions=ScheduleExceptions(), assist_mode=AssistAssignmentMode.LEGACY_FIXED_WEEKDAY,
            history_multiplier=history_multiplier, effective_policies=effective, publications=retained_publications)
        inputs = ScenarioInputs(reference, week_start, capture.people, capture.leaves, capture.occupied,
            capture.previous, fairness_occupancy(retained_publications, session=session), effective, source,
            ordinary_history=capture_ordinary_history(publications, session=session,
                exclude=series_for_source(publications, source.identity) if source else None),
            operational_events=events)
        stamp = workflow._dated_input_stamp(session)
    result = build_scenario_comparison(inputs, proposed_policy, history_multiplier=history_multiplier,
                                       proposed_history_multiplier=proposed_history_multiplier)
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        workflow._require_calendar_actor(year_start, session=session)
        if stamp != workflow._dated_input_stamp(session):
            raise WorkflowConflictError('The people, arrangements or settings changed. Compare the scenarios again.')
    return result
