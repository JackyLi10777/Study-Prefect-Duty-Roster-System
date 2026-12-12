"""Append-only calendar decisions inside the existing bounded demo workspace."""
from copy import deepcopy

from nicegui_app.persistence.policy_calendars import (
    CALENDAR_OPERATION, calendar_document, calendar_scope, read_calendar_document,
)
from nicegui_app.services.guest_policy import guest_policy_command_id, policy_reference_revision, validate_policy_state
from nicegui_app.services.guest_workspace import GuestCommandConflict
from nicegui_app.services.policy_calendars import PolicyCalendarResult, PolicyCalendarSnapshot, _review_activity_calendars
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError
from roster_core.command_identity import operation_fingerprint
from roster_core.effective_policy import PolicyCalendar
from roster_core.policy_settings import PolicyNotFound, PolicyRevision, PolicyStorageError
from roster_policy.policy_codec import decode_weekly_policy


def _read_policy(state, year, revision):
    stored = policy_reference_revision(state, (year, revision))
    return PolicyRevision(year, revision, decode_weekly_policy(stored.document))


def validate_calendar_state(state):
    histories = state.get('policyCalendars', {})
    if type(histories) is not dict:
        raise PolicyStorageError('Guest policy calendar history is invalid.')
    for year, documents in histories.items():
        if (type(year) is not str or not year.isascii() or not year.isdigit()
                or len(year) > 4 or year != str(int(year))
                or type(documents) is not list or not documents):
            raise PolicyStorageError('Guest policy calendar history is invalid.')
        calendar_scope(int(year))
        _read_policy(state, int(year), 1)
        for raw in documents:
            if type(raw) is not str:
                raise PolicyStorageError('Guest policy calendar documents must be text.')
            read_calendar_document(raw, int(year), lambda y, r: _read_policy(state, y, r))
    return histories


def validate_calendar_transition(before, after):
    old, new = validate_calendar_state(before), validate_calendar_state(after)
    if any(year not in new or new[year][:len(documents)] != documents for year, documents in old.items()):
        raise PolicyStorageError('Existing Guest policy calendar history cannot be changed or removed.')


def calendar_snapshot(state, year, revision=None):
    calendar_scope(year, revision)
    if str(year) not in validate_policy_state(state)['years']:
        raise PolicyNotFound('Initialize the school-year policy before configuring its calendar.')
    documents = validate_calendar_state(state).get(str(year), [])
    selected = len(documents) if revision is None else revision
    if selected > len(documents):
        raise WorkflowError('This policy calendar version was not found.')
    calendar = read_calendar_document(documents[selected-1], year, lambda y, r: _read_policy(state, y, r)) if selected else None
    return PolicyCalendarSnapshot(year, selected, calendar)


def calendar_reference_snapshot(state, reference):
    if (type(reference) is not tuple or len(reference) != 2
            or type(reference[1]) is not int or reference[1] < 1):
        raise PolicyStorageError('Guest policy calendar receipt is invalid.')
    return calendar_snapshot(state, *reference)


class GuestPolicyCalendarMixin:
    def activity_calendar_review(self, dates):
        self._require_read()
        return _review_activity_calendars(self, self._view().state, dates, guest=True)

    def policy_calendar(self, year_start, *, revision=None):
        return calendar_snapshot(self._view().state, year_start, revision)

    def save_policy_calendar(self, year_start, calendar, *, expected_revision, command_id):
        self._require_modify()
        calendar_scope(year_start, expected_revision)
        if type(expected_revision) is not int or expected_revision >= 2**63-1:
            raise ValueError('Choose the reviewed policy calendar version.')
        if calendar is not None and (not isinstance(calendar, PolicyCalendar) or calendar.baseline.year_start != year_start):
            raise ValueError('Choose a policy calendar for this school year.')
        command_id = guest_policy_command_id(command_id)
        if not self._bound:
            raise WorkflowError('The demo workspace is still connecting.')
        raw = calendar_document(calendar)
        digest = operation_fingerprint(CALENDAR_OPERATION,
            {'yearStart': year_start, 'expectedRevision': expected_revision, 'calendar': raw})
        view = self._view()
        try:
            replay = self._registry.replay_command(session_id=view.session_id, workspace_id=view.workspace_id,
                tab_id=view.tab_id, command_id=command_id, request_digest=digest)
        except GuestCommandConflict as error:
            raise WorkflowConflictError('This command was already used for a different action.') from error
        if replay is None:
            current = calendar_snapshot(view.state, year_start)
            if current.revision != expected_revision:
                raise WorkflowConflictError('The policy calendar changed. Review the current periods before saving.')
            if read_calendar_document(raw, year_start, lambda y, r: _read_policy(view.state, y, r)) != calendar:
                raise WorkflowConflictError('The selected policy differs from its saved revision.')
            state = deepcopy(view.state)
            state.setdefault('policyCalendars', {}).setdefault(str(year_start), []).append(raw)
            replay = self._commit(view, state, CALENDAR_OPERATION, command_id=command_id, request_digest=digest,
                                  calendar_result_reference=(year_start, expected_revision+1))
        snapshot = calendar_reference_snapshot(replay.state, replay.calendar_result_reference)
        if (snapshot.year_start, snapshot.revision, calendar_document(snapshot.calendar)) != (year_start, expected_revision+1, raw):
            raise PolicyStorageError('Guest policy calendar receipt differs from the requested version.')
        return PolicyCalendarResult(command_id, snapshot, 'not_applicable', replay.replayed)

    def policy_calendar_command_result(self, *, command_id):
        command_id = guest_policy_command_id(command_id)
        view = self._view()
        receipt = self._registry.command_result(session_id=view.session_id, workspace_id=view.workspace_id,
            tab_id=view.tab_id, command_id=command_id)
        if receipt is None or receipt.calendar_result_reference is None:
            return None
        return PolicyCalendarResult(command_id, calendar_reference_snapshot(receipt.state, receipt.calendar_result_reference),
                                    'not_applicable', True)
