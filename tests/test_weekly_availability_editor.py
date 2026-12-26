"""Synthetic weekday interactions with the same editor and review helpers as the application."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from nicegui_app.ui import member_availability_editor as weekdays


class Field:
    def __init__(self, value):
        self.value = value

    def set_value(self, value):
        self.value = value

    def set_visibility(self, visible):
        self.visible = visible


@pytest.fixture
def editor(monkeypatch):
    ui = Mock()
    monkeypatch.setattr(weekdays, 'ui', ui)
    monkeypatch.setattr(weekdays, 'L', lambda zh, en: en)
    monkeypatch.setattr(weekdays, 'days_label', ', '.join)
    monkeypatch.setattr(weekdays, 'run', SimpleNamespace(io_bound=AsyncMock(side_effect=lambda read: read())))
    page = object.__new__(weekdays.AvailabilityEditor)
    for name in ('actions', 'preview', 'recovery', 'reconcile_button', 'edit_status', 'effective',
                 'receipt', 'waiting_label', 'client', 'save_button', 'reset_button', 'portal'):
        setattr(page, name, MagicMock())
    page.mutation = Mock(attempt=None, settled_receipt=None, submit=AsyncMock())
    page.mutation.blocked.return_value = False
    page.mutation.unresolved.return_value = False
    page.mutation.alive.return_value = True
    page.base = {'days': ('MONDAY',), 'version': 7}
    page.checks = {'MONDAY': Field(True), 'TUESDAY': Field(False)}
    page.head = page.busy = page.disposed = page.coordinating = False
    page.coordinate_button = page.coordination = page.coordination_holder = None
    page.remote = page.pending = None
    page.reason = Field('')
    page.selection_id = 0
    page.prefix = 'availability'
    page.waiting = ()
    page.refresh_history = AsyncMock()
    page.timer = ui.timer
    return page


def test_matching_remote_days_refresh_history_without_another_submission(editor):
    editor.checks['TUESDAY'].value = True
    editor.pending_days(('MONDAY',))
    editor.portal.my_availability.return_value = {'days': ('MONDAY', 'TUESDAY'), 'version': 8}
    editor.refresh_history.side_effect = lambda: editor.pending_days(('TUESDAY',))
    editor.set_busy = Mock()
    asyncio.run(editor.compare())
    editor.refresh_history.assert_awaited_once_with()
    assert editor.waiting == ('TUESDAY',)
    assert editor.base['version'] == 8 and editor.remote is None
    editor.edit_status.set_text.assert_called_with('Up to date')
    asyncio.run(editor.save())
    editor.mutation.submit.assert_not_awaited()


def test_undo_invalidates_queued_check_and_preserves_pending_request(editor):
    editor.pending_days(('MONDAY',))
    editor.checks['MONDAY'].value = False
    editor.weekdays_changed()
    queued = editor.timer.call_args.args[1]
    editor.undo()
    asyncio.run(queued())
    assert editor.desired() == ('MONDAY',)
    assert editor.waiting == ('MONDAY',)
    editor.save_button.set_visibility.assert_called_with(False)
    editor.portal.preview_availability.assert_not_called()
    editor.mutation.submit.assert_not_awaited()


def test_mixed_edit_needs_reason_and_explicit_confirmation(editor):
    editor.checks['MONDAY'].value = False
    editor.checks['TUESDAY'].value = True
    editor.portal.preview_availability.return_value = dict(added=['TUESDAY'], removals=['MONDAY'], affected=[])
    editor.weekdays_changed()
    asyncio.run(editor.timer.call_args.args[1]())
    editor.save_button.set_enabled.assert_called_with(False)
    editor.save_button.set_text.assert_called_with('Save and submit')
    asyncio.run(editor.save())
    editor.mutation.submit.assert_not_awaited()
    editor.reason.value = 'Schedule change'
    editor.reason_changed()
    editor.save_button.set_enabled.assert_called_with(True)
    editor.portal.preview_availability.assert_called_once_with(('TUESDAY',), expected_version=7)
    editor.mutation.submit.assert_not_awaited()
    editor.set_busy = Mock()
    asyncio.run(editor.save())
    editor.mutation.submit.assert_awaited_once()
    writer, args, options = editor.mutation.submit.await_args.args
    assert writer == editor.portal.save_availability and args == (('TUESDAY',),)
    assert options['reason'] == 'Schedule change' and options['expected_version'] == 7
