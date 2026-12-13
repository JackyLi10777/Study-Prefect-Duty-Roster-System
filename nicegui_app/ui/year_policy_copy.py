"""Preview selected operational settings before initializing an authorized year."""
from uuid import uuid4
from nicegui import ui
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.page_shared import _OPERATION_FAILED


def render_year_policy_copy(workflow, year, *, run_action, on_saved, begin, end):
    if year <= 1:
        return
    with ui.expansion(L('沿用過往學年設定', 'Reuse an earlier year’s settings')).classes('w-full').style('min-width:0;max-width:100%').props('data-testid=policy-copy'):
        ui.label(L('勾選要沿用的設定，其餘採用預設值。人選及當值紀錄留在原學年。',
            'Choose which settings to reuse. The rest use defaults. People and duty records stay in the original year.'))
        source = ui.input(L('來源學年開始年份', 'Source school-year start'), value=str(year - 1)).props('type=number min=1 data-testid=policy-copy-year').classes('w-full')
        labels = {'posts': ('崗位名稱及所需人數', 'Post names and staffing'), 'locations': ('地點', 'Locations'),
                  'calendar': ('開放星期與啟用狀態', 'Open weekdays and enabled posts'), 'hours': ('開放與服務時段', 'Opening and service hours')}
        options = {key: ui.checkbox(L(*label), value=True).props(f'data-testid=policy-copy-{key}') for key, label in labels.items()}
        feedback = ui.label().props('role=status data-testid=policy-copy-status')
        preview_body = ui.column().classes('w-full').style('min-width:0;max-width:100%;align-items:stretch')
        state = {'preview': None, 'command': None, 'busy': False}

        def changed(_=None):
            state.update(preview=None, command=None)
            preview_body.clear()
        source.on_value_change(changed)
        for control in options.values():
            control.on_value_change(changed)

        async def preview():
            if state['busy'] or not begin():
                return
            state['busy'] = True
            for control in (source, *options.values(), preview_button):
                control.disable()
            preview_body.clear()
            try:
                source_year = int(source.value)
                selected = tuple(key for key, control in options.items() if control.value)
                if not 1 <= source_year < year or not selected:
                    feedback.set_text(L('請選擇較早的學年及至少一項設定。', 'Choose an earlier year and at least one setting.'))
                    return
                result = await run_action(lambda: workflow.policy_copy_preview(source_year, year, selected))
                if result is _OPERATION_FAILED or preview_body.is_deleted:
                    return
                state.update(preview=result, command=f'policy-configure:{uuid4().hex}')
                feedback.set_text(L(f'預覽 {year}–{year + 1} 學年 · 來源 {source_year}–{source_year + 1} 規則 v{result.source_revision}；尚未建立。',
                    f'Preview {year}–{year + 1} from {source_year}–{source_year + 1} rules v{result.source_revision}. Not created yet.'))
                with preview_body:
                    with ui.element('div').style('width:100%;min-width:0;max-width:100%;overflow-x:auto').props('tabindex=0 role=region aria-label="' + L('新學年規則預覽', 'New-year rules preview') + '"'):
                        with ui.element('table').style('width:100%;min-width:560px;border-collapse:collapse'):
                            with ui.element('tr'):
                                for heading in (L('崗位', 'Post'), L('地點', 'Location'), L('所需人數', 'Prefects required'), L('開放星期', 'Open weekdays'), L('服務時段', 'Service hours')):
                                    with ui.element('th').props('scope=col').style('text-align:left;padding:8px;white-space:nowrap'):
                                        ui.label(heading)
                            for post in result.policy.businesses:
                                with ui.element('tr'):
                                    days = '/'.join(L(('一','二','三','四','五')[day], ('Mon','Tue','Wed','Thu','Fri')[day]) for day in post.open_weekdays) if post.enabled else L('停用', 'Disabled')
                                    for value in (business_label(post.business, post.display_name, post.display_name_zh), post.room or '—', post.capacity, days or L('停開','Closed'), f'{post.times.service.start}–{post.times.service.end}'):
                                        with ui.element('td').style('padding:8px;border-top:1px solid var(--sy-border)'):
                                            ui.label(str(value))
                    ui.label(L('建立後請重新設定固定負責人、星期五候選名單及各服務的指定／排除人員。', 'After creation, review fixed owners, Friday candidates and each service’s named inclusions/exclusions.')).style('width:100%;min-width:0;white-space:normal;overflow-wrap:break-word')
                    ui.button(L('確認建立本學年規則', 'Create these year rules'), on_click=create).props('data-testid=policy-copy-create')
            except ValueError:
                feedback.set_text(L('請輸入有效學年及設定選項。', 'Enter a valid year and settings selection.'))
            finally:
                state['busy'] = False
                end()
                if not preview_button.is_deleted:
                    for control in (source, *options.values(), preview_button):
                        control.enable()

        async def create():
            reviewed = state['preview']
            if reviewed is None or state['busy'] or not begin():
                return
            state['busy'] = True
            command = state['command']
            for control in (source, *options.values(), preview_button):
                control.disable()
            preview_body.props('inert')
            try:
                result = await run_action(lambda: workflow.initialize_configured_policy(year, reviewed.policy, command_id=command))
                if result is not _OPERATION_FAILED:
                    await on_saved(result)
            finally:
                state['busy'] = False
                end()
                if not preview_body.is_deleted:
                    preview_body.props(remove='inert')
                    for control in (source, *options.values(), preview_button):
                        control.enable()
        preview_button = ui.button(L('預覽選定設定', 'Preview selected settings'), on_click=preview).props('outline data-testid=policy-copy-preview')
