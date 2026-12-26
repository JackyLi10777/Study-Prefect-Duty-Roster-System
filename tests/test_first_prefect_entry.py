"""Exercise the actual directory/editor callbacks; double only browser/worker edges."""
import asyncio
import inspect
from types import SimpleNamespace

import pytest
from nicegui import ui
from nicegui.client import Client
from nicegui.page import page

from nicegui_app.access_context import AccessMode, PageContext, Principal
from nicegui_app.ui import preferences
from nicegui_app.ui.page_routes import people


class Reply:
    def __init__(self, value):
        self.value = value

    def __await__(self):
        if False:
            yield
        return self.value


def control(client, identifier):
    return next(node for node in client.elements.values()
                if node.props.get('data-testid') == identifier)


def click(node):
    listener = next(item for item in node._event_listeners.values() if item.type == 'click')
    return inspect.getclosurevars(listener.handler).nonlocals['callback']()


def run(scenario):
    client = Client(page('/__people_dialog_boundary'))

    async def bound():
        with client:
            await scenario(client)
    try:
        asyncio.run(bound())
    finally:
        client.delete()


def use_local_maintenance_preferences(monkeypatch):
    principal = Principal(mode=AccessMode.LOCAL_MAINTENANCE, subject='synthetic-operator')
    context = PageContext.create(principal, preference_store={})
    monkeypatch.setattr(preferences, 'current_page_context', lambda: context)
    monkeypatch.setattr(people, 'current_page_context', lambda: context)


async def build(monkeypatch, client, *, runner=None, on_saved=None, on_first_return=None, parent_dirty=True):
    use_local_maintenance_preferences(monkeypatch)
    scripts, writes = [], []
    flags = {'dirty': False, 'composing': False}
    captured = {'name': '虛構甲', 'english': "O'Example", 'className': '4A', 'remarks': 'synthetic'}

    def javascript(source, **_kwargs):
        scripts.append(source)
        if "focus:document.activeElement" in source:
            return Reply({'dirty': parent_dirty, 'focus': 'c17', 'x': 0, 'y': 23})
        if 'return r ? {dirty:' in source:
            return Reply(dict(flags))
        if 'return {name:read(' in source:
            return Reply(dict(captured))
        return Reply(None)

    def create(values, **kwargs):
        writes.append((values, kwargs))
        return {'id': 'synthetic-person', 'version': 1, 'yearStart': values.year_start or 2026}

    async def immediate(action, **kwargs):
        value = action()
        kwargs['on_settled'](value)
        return value

    monkeypatch.setattr(people, 'get_workflow', lambda: SimpleNamespace(create_prefect=create, directory_school_year=lambda: 2026))
    monkeypatch.setattr(ui, 'run_javascript', javascript)
    monkeypatch.setattr(ui, 'notify', lambda *args, **kwargs: None)
    monkeypatch.setattr(people, '_run_with_progress', runner or immediate)
    await people._show_prefect_dialog(on_saved=on_saved, on_first_return=on_first_return)
    return SimpleNamespace(flags=flags, captured=captured, writes=writes, scripts=scripts)


@pytest.mark.parametrize('parent_dirty', [False, True])
def test_new_head_receipt_protects_pending_directory_edits(monkeypatch, parent_dirty):
    async def scenario(client):
        returns = []

        async def show_latest():
            returns.append('latest')

        case = await build(monkeypatch, client, parent_dirty=parent_dirty, on_first_return=show_latest)
        control(client, 'prefect-role').set_value('head')
        control(client, 'prefect-head-term').set_value(2027)
        save = control(client, 'prefect-full-save')
        link = control(client, 'prefect-setup-email')
        assert not link.visible
        await click(save)
        assert len(case.writes) == 1 and case.writes[0][0].year_start == 2027
        assert not save.visible and not save.enabled
        assert link.visible == (not parent_dirty)
        assert '2027/2028' in control(client, 'prefect-full-editor-status').text
        assert not returns
        await click(control(client, 'prefect-full-return'))
        assert returns == ([] if parent_dirty else ['latest']) and len(case.writes) == 1
    run(scenario)


@pytest.mark.parametrize('bad_name', ['Alex', '   ', '甲', '甲乙丙丁戊己庚辛壬'])
def test_save_keeps_invalid_name_editable_before_creating_an_intent(monkeypatch, bad_name):
    async def scenario(client):
        case = await build(monkeypatch, client)
        save = control(client, 'prefect-full-save')
        dialog = control(client, 'prefect-full-editor')
        field = next(node for node in client.elements.values() if node.props.get('name') == 'name-zh')
        case.captured['name'] = bad_name
        await click(save)
        assert field.error and field.enabled and save.enabled and not case.writes
        assert dialog._sy_prefect_submission_state['intent'] is None
        assert not dialog._sy_prefect_submission_state['unresolved']
        case.captured['name'] = '合成新任'
        field.set_value(case.captured['name'])
        assert not field.error
        await click(save)
        assert len(case.writes) == 1
        person = case.writes[0][0]
        assert (person.name_zh, person.name_en, person.class_name) == ('合成新任', "O'Example", '4A')
    run(scenario)
