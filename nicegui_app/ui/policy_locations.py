"""Stage school-year locations in the existing rules editor."""
from dataclasses import replace
from uuid import uuid4

from nicegui import ui
from nicegui.elements.mixins.text_element import TextElement
from roster_policy.configurable import ManagedLocation

from nicegui_app.ui.components import dialog, field
from nicegui_app.ui.roster_ui_common import L


def location_picker(identity, selected, *, locations, manual, on_change):
    with ui.column().classes('w-full gap-1') as wrapper:
        select = field(label=L('選用已設定地點', 'Use a managed location'), control_factory=lambda:
            ui.element('select').classes('sy-native-select w-full').props(f'data-testid=policy-{identity}-location'))

    def refresh(items):
        options = [(item.id, item.name + (L(' · 已封存', ' · Archived') if item.archived else ''))
                   for item in items if not item.archived or item.id == selected]
        select.clear()
        select.props['value'] = selected
        with select:
            TextElement(tag='option', text=L('自行輸入地點', 'Enter a location manually')).props('value=""')
            for key, label in options:
                option = TextElement(tag='option', text=label).props(f'value={key}')
                option.props['selected'] = key == selected
        wrapper.set_visibility(bool(options))
        manual.set_visibility(not selected)

    def changed(event):
        nonlocal selected
        selected = event.args
        select.props['value'] = selected
        manual.set_visibility(not selected)
        on_change()

    select.on('change', changed, js_handler='event => emit(event.target.value)')
    refresh(locations)
    return select, refresh


def edit_locations(locations, *, apply, return_focus_id):
    current = {location.id: location for location in locations}
    editing = None
    with dialog(title=L('管理當值地點', 'Manage duty locations'),
                description=L('可新增、改名或封存地點。返回後儲存學年規則，修改才會生效。',
                              'Add, rename or archive locations, then save the school-year rules.'),
                test_id='policy-location-dialog') as modal:
        name = field(label=L('地點名稱', 'Location name'), control_factory=lambda:
            ui.input().classes('w-full').props('outlined maxlength=80 data-testid=managed-location-name'))
        status = ui.label().classes('text-sm').props('role=status')
        entries = ui.column().classes('w-full gap-2').props('data-testid=managed-location-list')

        def reset_name():
            nonlocal editing
            editing = None
            name.set_value('')
            save_name.set_text(L('新增地點', 'Add location'))
            cancel_name.set_visibility(False)

        def stage(location):
            if not location.archived and any(not other.archived and other.id != location.id
                    and other.name.casefold() == location.name.casefold() for other in current.values()):
                status.set_text(L('已有同名的地點，請使用另一個名稱。', 'An active location has this name. Choose another name.'))
                return False
            updated = {**current, location.id: location}
            if not apply(tuple(updated.values())):
                return False
            current.update(updated)
            with modal:
                render_entries()
                status.set_text(L('地點清單已更新。', 'Location list updated.'))
            return True

        def choose(location):
            nonlocal editing
            editing = location.id
            name.set_value(location.name)
            save_name.set_text(L('套用新名稱', 'Apply name'))
            cancel_name.set_visibility(True)
            name.run_method('focus')

        async def save():
            identifier = editing
            value = await ui.run_javascript(
                f"(() => {{const el=document.getElementById('c{name.id}'); return (el?.matches('input') ? el : el?.querySelector('input'))?.value;}})()")
            if modal.is_deleted or identifier != editing:
                return
            try:
                location = (replace(current[identifier], name=value) if identifier is not None
                            else ManagedLocation('location_' + uuid4().hex, value))
            except ValueError:
                status.set_text(L('請輸入有效的地點名稱。', 'Enter a valid location name.'))
                return
            if stage(location):
                reset_name()

        def render_entries():
            entries.clear()
            with entries:
                if not current:
                    ui.label(L('尚未新增地點。', 'No locations added yet.')).classes('text-sm')
                for index, location in enumerate(current.values()):
                    with ui.row().classes('w-full items-center justify-between gap-2 border-b pb-2'):
                        label = location.name + (L(' · 已封存', ' · Archived') if location.archived else '')
                        ui.label(label).classes('min-w-0 break-words')
                        with ui.row().classes('gap-1'):
                            ui.button(L('改名', 'Rename'), on_click=lambda item=location: choose(item)).props(
                                f'flat data-testid=managed-location-rename-{index}')
                            ui.button(L('還原', 'Restore') if location.archived else L('封存', 'Archive'),
                                on_click=lambda item=location: stage(replace(item, archived=not item.archived))).props(
                                f'flat data-testid=managed-location-state-{index}')

        with ui.row().classes('w-full flex-wrap gap-2'):
            save_name = ui.button(L('新增地點', 'Add location'), on_click=save).props('data-testid=managed-location-save')
            cancel_name = ui.button(L('取消改名', 'Cancel rename'), on_click=reset_name).props('flat')
            cancel_name.set_visibility(False)
            ui.button(L('返回學年規則', 'Back to school-year rules'), on_click=modal.close).props('outline')
        render_entries()
    modal.on('hide', lambda: ui.run_javascript(
        f"document.getElementById('c{return_focus_id}')?.focus({{preventScroll:true}})"))
    from nicegui_app.ui.page_shared import _delete_dialog_after_close
    _delete_dialog_after_close(modal)
    modal.open()
