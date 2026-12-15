"""Administrator-owned presentation profiles over the guarded settings workflow."""
from roster_policy.configurable import parse_business_id
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4
import json

from nicegui import run, ui

from nicegui_app.services.roster_export_profile import FONT_FAMILIES, built_in_profile
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.page_access import is_guest_mode
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _run_with_progress
from nicegui_app.ui.trial_navigation import confirm_page_discard


_POSTS = {
    'assist_in_charge': 'Duty Supervisor', 'study_room': 'Study Room',
    'homework_completion': 'Homework Completion room', 'form_1_study_group': 'F1 Study Group',
    'cp_form_1': 'CP Test Revision - Form 1', 'cp_form_2': 'CP Test Revision - Form 2',
    'cp_form_3': 'CP Test Revision - Form 3',
}


def _profile_name(profile):
    return {'classic_blue': L('經典深藍', 'Classic Blue'),
            'monochrome_print': L('黑白列印', 'Monochrome Print')}.get(profile.profile_id, profile.name)


def _sample_document():
    """A clearly labelled, nonpersistent example for editing presentation only."""
    from roster_policy.configurable import BusinessId
    from nicegui_app.services.roster_presentation import (
        CalendarDay, RosterCellState, RosterRowSpec, RosterScheduleCell,
        RosterScheduleDay, RosterSchedulePresentation, RosterScheduleRow,
    )
    start = date(2027, 1, 11)
    days = tuple(RosterScheduleDay(CalendarDay(index), start + timedelta(days=index)) for index in range(5))
    rows = []
    for identity, count, room in (('assist_in_charge', 1, None), ('study_room', 1, '407'),
                                  ('homework_completion', 2, '406'), ('form_1_study_group', 2, '202')):
        post = parse_business_id(identity)
        for seat in range(1, count + 1):
            spec = RosterRowSpec(post, seat, _POSTS[identity], room=room, business_name=_POSTS[identity])
            cells = tuple(RosterScheduleCell(day.day, post, seat,
                RosterCellState.ROOM_CLOSED if identity == 'form_1_study_group' else RosterCellState.ASSIGNED,
                duty_date=day.duty_date, prefect_name=None if identity == 'form_1_study_group' else '示範' + '甲乙丙丁戊'[index])
                for index, day in enumerate(days))
            rows.append(RosterScheduleRow(spec, cells))
    return SimpleNamespace(presentation=RosterSchedulePresentation(
        None, start, 1, 'draft', days, tuple(rows)))


def render_roster_export_profiles(workflow):
    """Mount the same editing controls for desktop and mobile settings."""
    guest = is_guest_mode()
    state = dict(catalog=None, current=None, busy=False, loading=False, dirty=False, preview_generation=0, refresh=None, writing=False)
    controls, colors, labels, positions, margins = {}, {}, {}, {}, []
    with ui.column().classes('w-full gap-4').style('min-width:0') as root:
        root.props('data-testid=export-profiles data-export-profile-editor data-dirty=false')
        with ui.row().classes('w-full gap-3 items-end flex-wrap'):
            selector = ui.select({}, label=L('匯出款式', 'Export profile')).classes('w-full max-w-sm').props('data-testid=export-profile-select')
            badge = ui.label().classes('text-sm text-[var(--sy-muted)]').props('data-testid=export-profile-kind')
        status = ui.label().classes('text-sm').props('role=status aria-live=polite data-testid=export-profile-status')
        refresh_button = ui.button(L('核對款式儲存結果', 'Check save result'), icon='refresh').props('outline data-testid=export-profile-recheck')
        refresh_button.set_visibility(False)
        if guest:
            ui.label(L('演示模式可預覽內建款式。', 'Preview built-in profiles in demo mode.')).classes('text-sm')
        with ui.row().classes('w-full gap-2 flex-wrap') as tools:
            create_button = ui.button(L('新增款式', 'New profile'), icon='add').props('outline data-testid=export-profile-new')
            duplicate_button = ui.button(L('複製此款式', 'Duplicate profile'), icon='content_copy').props('outline data-testid=export-profile-duplicate')
            default_button = ui.button(L('設為預設', 'Set as default'), icon='check').props('outline data-testid=export-profile-default')
            restore_button = ui.button(L('恢復原始款式', 'Restore original'), icon='restart_alt').props('flat data-testid=export-profile-restore')
            archive_button = ui.button(L('停用款式', 'Archive profile'), icon='archive').props('flat data-testid=export-profile-archive')
        tools.set_visibility(not guest)
        with ui.column().classes('w-full gap-4').style('min-width:0') as editor:
            controls['name'] = ui.input(L('款式名稱', 'Profile name')).classes('w-full max-w-sm').props('maxlength=80 data-testid=export-profile-name')

            def grid():
                return ui.element('div').style('display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:16px;width:100%;min-width:0')

            def text_field(key, zh, en, **props):
                control = ui.input(L(zh, en)).classes('w-full').props(f'data-testid=export-profile-{key}')
                for name, value in props.items():
                    control.props(f'{name}="{value}"')
                controls[key] = control

            def number(key, zh, en, low, high):
                controls[key] = ui.number(L(zh, en), min=low, max=high, step=1).classes('w-full').props(f'data-testid=export-profile-{key}')

            def choice(key, zh, en, options):
                controls[key] = ui.select(options, label=L(zh, en)).classes('w-full').props(f'data-testid=export-profile-{key}')

            def check(key, zh, en):
                controls[key] = ui.checkbox(L(zh, en)).props(f'data-testid=export-profile-{key}')

            with ui.expansion(L('標題與日期', 'Titles and dates'), value=True).classes('w-full').props('data-testid=export-profile-titles'):
                with grid():
                    text_field('title', '更表標題（留空沿用原更表）', 'Roster title (blank uses the saved title)', maxlength=160)
                    text_field('heading', '崗位欄標題', 'Duty column heading', maxlength=80)
                    text_field('sheet_name', '工作表名稱', 'Worksheet name', maxlength=31)
                    choice('language', '日期語言', 'Date language', {'en': 'English', 'zh-HK': '繁體中文'})
                    choice('subtitle_style', '日期範圍', 'Date range', {'long': L('11–15 January 2027', '11–15 January 2027'), 'iso': '2027-01-11 – 2027-01-15'})
                    choice('weekday_style', '星期名稱', 'Weekday names', {'full': L('完整名稱', 'Full names'), 'short': L('簡稱', 'Short names')})
                    choice('date_style', '日期格式', 'Date format', {'day_month': L('日／月', 'Day/month'), 'iso': 'YYYY-MM-DD'})
            with ui.expansion(L('字體與對齊', 'Typography and alignment')).classes('w-full').props('data-testid=export-profile-typography'):
                with grid():
                    choice('font_family', '字體', 'Font', {font: font for font in FONT_FAMILIES})
                    number('title_size', '標題字號', 'Title size', 10, 36)
                    number('subtitle_size', '日期範圍字號', 'Date range size', 8, 24)
                    number('body_size', '內容字號', 'Content size', 8, 20)
                    alignments = {'left': L('靠左', 'Left'), 'center': L('置中', 'Center'), 'right': L('靠右', 'Right')}
                    choice('name_alignment', '名字對齊', 'Name alignment', alignments)
                    choice('label_alignment', '崗位對齊', 'Duty alignment', alignments)
                    choice('vertical_alignment', '垂直對齊', 'Vertical alignment', {'top': L('頂端', 'Top'), 'center': L('置中', 'Center'), 'bottom': L('底端', 'Bottom')})
                with ui.row().classes('gap-3 flex-wrap'):
                    for key, zh, en in (('title_bold', '標題粗體', 'Bold title'), ('subtitle_bold', '日期範圍粗體', 'Bold date range'),
                            ('heading_bold', '欄標題粗體', 'Bold headings'), ('label_bold', '崗位粗體', 'Bold duties'),
                            ('name_bold', '所有名字粗體', 'All names bold'), ('wrap_text', '自動換行', 'Wrap text')):
                        check(key, zh, en)
            with ui.expansion(L('配色與邊框', 'Colors and borders')).classes('w-full').props('data-testid=export-profile-colors'):
                with grid():
                    for key, zh, en in (('title', '標題背景', 'Title background'), ('subtitle', '日期範圍背景', 'Date range background'),
                            ('header', '欄標題背景', 'Heading background'), ('label', '崗位背景', 'Duty background'),
                            ('body', '名字背景', 'Name background'), ('edge', '兩側日期背景', 'Outer date background'),
                            ('ink', '內容文字', 'Content text'), ('line', '邊框', 'Borders'), ('white', '標題文字', 'Heading text')):
                        colors[key] = ui.color_input(L(zh, en), preview=True).classes('w-full').props(f'data-testid=export-profile-color-{key}')
                    choice('border_mode', '邊框位置', 'Border placement', {'outer': L('外框及崗位分界', 'Outline and duty divider'), 'grid': L('所有格線', 'All grid lines'), 'none': L('無邊框', 'No borders')})
                    choice('border_style', '邊框粗幼', 'Border weight', {'thin': L('細', 'Thin'), 'medium': L('中', 'Medium')})
            with ui.expansion(L('欄寬與列高', 'Column widths and row heights')).classes('w-full').props('data-testid=export-profile-dimensions'):
                with grid():
                    for key, zh, en, low, high in (
                        ('label_width', '崗位欄寬', 'Duty column width', 12, 80), ('date_width', '日期欄寬', 'Date column width', 8, 40),
                        ('title_height', '標題列高（點）', 'Title height (pt)', 20, 100), ('subtitle_height', '日期範圍列高（點）', 'Date range height (pt)', 16, 80),
                        ('spacer_height', '空白列高（點）', 'Spacer height (pt)', 0, 40), ('heading_height', '欄標題列高（點）', 'Heading height (pt)', 20, 100),
                        ('row_height', '當值列高（點）', 'Duty row height (pt)', 20, 180)):
                        number(key, zh, en, low, high)
            with ui.expansion(L('顯示日期與崗位', 'Visible dates and duties')).classes('w-full').props('data-testid=export-profile-rows'):
                controls['visible_weekdays'] = ui.select(
                    {i: L('星期' + '一二三四五六日'[i], ('Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday')[i]) for i in range(7)},
                    label=L('顯示星期', 'Visible weekdays'), multiple=True).classes('w-full').props('use-chips data-testid=export-profile-visible_weekdays')
                check('show_inactive_rows', '保留整段期間未開放的崗位', 'Keep duties inactive throughout the period')
                choice('grouping', '崗位分組', 'Duty grouping', {'none': L('原更表順序', 'Saved roster order'), 'duty': L('同一崗位放在一起', 'Group the same duty')})
                ui.label(L('別稱留空便沿用更表；排序留空便維持原順序。', 'Leave aliases and order blank to use the saved roster.')).classes('text-sm text-[var(--sy-muted)]')
                with ui.element('div').style('width:100%;overflow-x:auto').props('tabindex=0 role=region aria-label="' + L('崗位顯示設定', 'Duty display settings') + '"'):
                    with ui.element('table').style('width:100%;min-width:460px;border-collapse:collapse'):
                        with ui.element('thead'), ui.element('tr'):
                            for heading in (L('崗位', 'Duty'), L('顯示別稱', 'Display alias'), L('排序', 'Order')):
                                with ui.element('th').props('scope=col').style('text-align:left;padding:8px'):
                                    ui.label(heading)
                        with ui.element('tbody'):
                            for key, label in _POSTS.items():
                                with ui.element('tr'):
                                    with ui.element('td').style('padding:8px'):
                                        ui.label(label)
                                    with ui.element('td').style('padding:8px'):
                                        labels[key] = ui.input().props(f'aria-label="{attr(label + " " + L("別稱", "alias"))}" maxlength=160 data-testid=export-profile-label-{key}').classes('w-full')
                                    with ui.element('td').style('padding:8px;width:90px'):
                                        positions[key] = ui.number(min=1, max=100, step=1).props(f'aria-label="{attr(label + " " + L("排序", "order"))}" data-testid=export-profile-order-{key}').classes('w-full')
            with ui.expansion(L('列印與分頁', 'Printing and pagination')).classes('w-full').props('data-testid=export-profile-printing'):
                with grid():
                    choice('paper_size', '紙張', 'Paper size', {value: value for value in ('A4','A3','Letter')})
                    choice('orientation', '方向', 'Orientation', {'landscape': L('橫向', 'Landscape'), 'portrait': L('直向', 'Portrait')})
                    number('dates_per_page', '列印每頁日期數', 'Dates per printed page', 1, 31)
                with ui.row().classes('gap-3 flex-wrap'):
                    check('fit_width', '配合頁面寬度', 'Fit page width')
                    check('repeat_headers', '每頁重複標題', 'Repeat headings on each page')
                with grid():
                    for side, zh, en in (('left', '左', 'Left'), ('right', '右', 'Right'), ('top', '上', 'Top'), ('bottom', '下', 'Bottom'), ('header', '頁首', 'Header'), ('footer', '頁尾', 'Footer')):
                        margins.append(ui.number(L(zh + '邊距（英吋）', en + ' margin (in)'), min=0, max=2, step=.05).classes('w-full').props(f'data-testid=export-profile-margin-{side}'))
        with ui.row().classes('gap-3 flex-wrap'):
            preview_button = ui.button(L('預覽目前設定', 'Preview settings'), icon='preview').props('outline data-testid=export-profile-preview')
            save_button = ui.button(L('儲存款式', 'Save profile'), icon='save').props('data-testid=export-profile-save')
            discard_button = ui.button(L('放棄本次修改', 'Discard edits')).props('flat data-testid=export-profile-discard')
        save_button.set_visibility(not guest)
        discard_button.set_visibility(not guest)
        preview = ui.column().classes('w-full gap-2').style('min-width:0').props('data-testid=export-profile-preview-area')

    def dirty(value):
        state['dirty'] = value
        if root.is_deleted:
            return
        root.props(f'data-dirty={str(value).lower()}')
        ui.run_javascript("const root=document.querySelector('[data-export-profile-editor]'); if(root){root.dataset.dirty=" + json.dumps(str(value).lower()) + "; document.body.dataset.syFormDirty=String(!!document.querySelector('.sy-policy-settings[data-dirty=true],[data-export-profile-editor][data-dirty=true]') || window.__syDraftDirty===true);}")
        save_button.set_enabled(bool(value and not guest and not state['busy']))
        discard_button.set_enabled(bool(value and not state['busy']))

    def mark_changed(_=None):
        if not state['loading'] and not state['busy'] and state['refresh'] is None and state['current'] is not None:
            state['preview_generation'] += 1
            dirty(True)
            status.set_text(L('尚未儲存修改', 'Unsaved changes'))
            preview.clear()

    for control in (*controls.values(), *colors.values(), *labels.values(), *positions.values(), *margins):
        control.on_value_change(mark_changed)
    editor.on('input', js_handler="event => {if(event.isTrusted){const root=event.currentTarget.closest('[data-export-profile-editor]');root.dataset.dirty='true';document.body.dataset.syFormDirty='true';}}")
    editor.on('change', js_handler="event => {if(event.isTrusted){const root=event.currentTarget.closest('[data-export-profile-editor]');root.dataset.dirty='true';document.body.dataset.syFormDirty='true';}}")

    def paint(record):
        state['loading'] = True
        state['current'] = record
        state['preview_generation'] += 1
        profile = record.profile
        try:
            selector.set_value(profile.profile_id)
            for key, control in controls.items():
                value = getattr(profile, key)
                control.set_value(list(value) if key == 'visible_weekdays' else value)
            for key, control in colors.items():
                control.set_value(dict(profile.palette)[key])
            for key, control in labels.items():
                control.set_value(dict(profile.row_labels).get(key, ''))
            for key, control in positions.items():
                control.set_value(profile.row_order.index(key) + 1 if key in profile.row_order else None)
            for control, value in zip(margins, profile.margins, strict=True):
                control.set_value(value)
            controls['name'].set_enabled(not record.built_in and not guest)
            badge.set_text(' · '.join((L('內建款式', 'Built-in') if record.built_in else L('自訂款式', 'Custom'), f'v{record.version}',
                L('預設', 'Default') if state['catalog'].default_id == profile.profile_id else L('可選用', 'Available'))))
            default_button.set_enabled(state['catalog'].default_id != profile.profile_id)
            archive_button.set_visibility(not record.built_in and not guest)
            archive_button.set_enabled(state['catalog'].default_id != profile.profile_id)
            restore_button.set_visibility(record.built_in and not guest)
            preview.clear()
            dirty(False)
        finally:
            state['loading'] = False

    async def load(selected=None):
        catalog = await run.io_bound(workflow.export_profiles)
        if root.is_deleted:
            return
        state['catalog'] = catalog
        records = {record.profile.profile_id: record for record in catalog.profiles}
        selector.set_options({key: _profile_name(record.profile) for key, record in records.items()})
        target = selected if selected in records else catalog.default_id
        paint(records[target])

    async def confirm_discard():
        return not state['dirty'] or await confirm_page_discard(L(
            '此款式有未儲存修改。放棄修改並繼續？', 'This profile has unsaved changes. Discard them and continue?'))

    async def selected(event):
        if state['loading'] or state['refresh'] is not None or state['busy'] or state['current'] is None or event.value == state['current'].profile.profile_id:
            return
        current = state['current']
        target = event.value
        if not await confirm_discard():
            state['loading'] = True
            selector.set_value(current.profile.profile_id)
            state['loading'] = False
            return
        record = next(item for item in state['catalog'].profiles if item.profile.profile_id == target)
        paint(record)
        status.set_text('')
    selector.on_value_change(selected)

    def edited_profile():
        base = state['current'].profile
        values = {key: control.value for key, control in controls.items()}
        values['visible_weekdays'] = tuple(values['visible_weekdays'])
        if type(values['dates_per_page']) not in (float, int) or not float(values['dates_per_page']).is_integer():
            raise ValueError(L('每頁日期數須為整數。', 'Dates per page must be a whole number.'))
        values['dates_per_page'] = int(values['dates_per_page'])
        values['palette'] = tuple((key, control.value) for key, control in colors.items())
        values['margins'] = tuple(control.value for control in margins)
        values['row_labels'] = tuple((key, value) for key, value in base.row_labels if key not in labels) + tuple(
            (key, control.value) for key, control in labels.items() if control.value.strip())
        ordered = [(control.value, key) for key, control in positions.items() if control.value is not None]
        if any(type(order) not in (int,float) or not float(order).is_integer() or not 1 <= order <= 100 for order, _ in ordered) or len({order for order, _ in ordered}) != len(ordered):
            raise ValueError(L('崗位排序須使用不重複的正整數。', 'Duty order requires distinct positive whole numbers.'))
        values['row_order'] = tuple(key for _, key in sorted(ordered)) + tuple(key for key in base.row_order if key not in positions)
        return replace(base, **values)

    async def preview_now():
        if state['busy'] or state['refresh'] is not None or state['current'] is None:
            return
        try:
            profile = edited_profile()
            state['preview_generation'] += 1
            generation = state['preview_generation']
            from nicegui_app.services.weekly_output import preview_roster_svg
            svg = await run.io_bound(lambda: preview_roster_svg(_sample_document(), profile=profile))
            if root.is_deleted or generation != state['preview_generation']:
                return
            preview.clear()
            with preview:
                ui.label(L('合成資料示意', 'Synthetic example')).classes('font-semibold')
                ui.html(svg).classes('w-full').style('overflow-x:auto').props('data-testid=export-profile-preview-svg')
            status.set_text(L('預覽已更新；尚未儲存。', 'Preview updated; not saved.') if state['dirty'] else L('款式預覽', 'Profile preview'))
        except ValueError as error:
            status.set_text(L('請核對設定：', 'Review the settings: ') + str(error))

    def lock_editor(locked):
        if locked:
            editor.props('inert')
        else:
            editor.props(remove='inert')
        selector.set_enabled(not locked)
        for button in (create_button, duplicate_button, restore_button, preview_button):
            button.set_enabled(not locked)
        current = state['current']
        can_change_default = not locked and current is not None and state['catalog'].default_id != current.profile.profile_id
        default_button.set_enabled(can_change_default)
        archive_button.set_enabled(can_change_default)
        save_button.set_enabled(not locked and state['dirty'])
        discard_button.set_enabled(not locked and state['dirty'])

    async def mutate(action=None, *, command=None, message=''):
        pending = state['refresh']
        if state['busy'] or guest:
            return
        if action is None:
            if not pending:
                return
            command, receipt, result = pending
        else:
            if pending:
                return
            receipt = message or L('款式已儲存。', 'Profile saved.')
            result = None
        state['busy'] = True
        state['preview_generation'] += 1
        root.props('aria-busy=true')
        lock_editor(True)
        refresh_button.disable()
        try:
            if action is not None:
                errors = []
                def settled(_result):
                    state['writing'] = False
                state['writing'] = True
                # Retain this command until its receipt and the refreshed editor agree.
                state['refresh'] = command, receipt, None
                value = await _run_with_progress(action, title_key='settings', working_key='progress_policy_working',
                    icon='table_chart', success_feedback=False, on_conflict=errors.append, on_failure=errors.append, on_settled=settled)
                if root.is_deleted:
                    return
                if errors and isinstance(errors[0], PermissionError):
                    raise errors[0]
                if value is not _OPERATION_FAILED and getattr(value, 'command_id', None) == command:
                    result = value

            # A read started before the worker settles can miss its commit.
            if state['writing']:
                return
            if result is None or (pending and result.backup_status == 'pending'):
                checked = await run.io_bound(workflow.export_profile_command_result, command_id=command)
                if checked is None and result is None:
                    # The awaited command has returned and the current store has no commit.
                    state['refresh'] = None
                    status.set_text(L('未有儲存紀錄，請核對最新款式及修改。', 'No saved change found. Check the current profile and your edits.'))
                    return
                if checked is None or checked.command_id != command:
                    raise ValueError('Profile receipt unavailable')
                result = checked
            state['refresh'] = command, receipt, result
            dirty(False)
            await load(result.profile_revision.profile.profile_id)
        except PermissionError:
            if not root.is_deleted:
                root.clear()
                with root:
                    ui.label(L('權限已變更，請重新登入核對款式。', 'Access changed. Sign in again to check the profile.')).props('role=alert')
                    ui.link(L('重新登入', 'Sign in again'), '/auth/member')
            return
        except Exception:
            if result is None:
                receipt = L('尚未確認儲存結果，請核對原操作。', 'Result unconfirmed. Check the original save.')
            else:
                receipt += L(' 暫時未能更新清單。', ' The list could not refresh.')
        else:
            if result.backup_status != 'pending':
                state['refresh'] = None
        finally:
            state['busy'] = False
            if not root.is_deleted:
                root.props(remove='aria-busy')
                if not refresh_button.is_deleted:
                    lock_editor(state['refresh'] is not None)
                    refresh_button.set_visibility(state['refresh'] is not None)
                    refresh_button.enable()
                    if state['writing']:
                        status.set_text(L('正在儲存，請稍後再核對。', 'Saving. Check again in a moment.'))
        if result is not None and result.backup_status == 'pending':
            receipt += L(' 備份待修復，修復後請再核對。', ' Backup repair is pending. Check again after repair.')
        if not status.is_deleted:
            status.set_text(receipt)

    refresh_button.on_click(lambda: mutate())

    async def save():
        if not state['dirty'] or state['busy']:
            return
        try:
            profile = edited_profile()
        except ValueError as error:
            status.set_text(L('請核對設定：', 'Review the settings: ') + str(error))
            return
        version = state['current'].version
        command = 'export-profile-save:' + uuid4().hex
        await mutate(lambda: workflow.update_export_profile(profile, expected_version=version, command_id=command), command=command)

    async def create(duplicate=False):
        if state['busy'] or not await confirm_discard():
            return
        current = state['current']
        command = 'export-profile-create:' + uuid4().hex
        if duplicate:
            name = _profile_name(current.profile) + L('（副本）', ' (copy)')
            await mutate(lambda: workflow.duplicate_export_profile(current.profile.profile_id, version=current.version, name=name[:80], command_id=command), command=command)
        else:
            profile = replace(built_in_profile(), profile_id='custom_' + uuid4().hex, name=L('新款式', 'New profile'))
            await mutate(lambda: workflow.create_export_profile(profile, command_id=command), command=command)

    async def set_default():
        if state['busy']:
            return
        if state['dirty']:
            status.set_text(L('請先儲存此款式的修改，再設為預設。', 'Save this profile’s changes before setting it as default.'))
            return
        identity, revision = state['current'].profile.profile_id, state['catalog'].default_revision
        command = 'export-profile-default:' + uuid4().hex
        await mutate(lambda: workflow.set_default_export_profile(identity, expected_default_revision=revision, command_id=command), command=command,
                     message=L('已設為預設匯出款式。', 'Default export profile updated.'))

    async def restore():
        if state['busy'] or not await confirm_discard():
            return
        current = state['current']
        command = 'export-profile-restore:' + uuid4().hex
        await mutate(lambda: workflow.restore_builtin_export_profile(current.profile.profile_id, expected_version=current.version, command_id=command), command=command,
                     message=L('已恢復原始款式。', 'Original built-in profile restored.'))

    async def archive():
        if state['busy'] or not await confirm_discard():
            return
        current = state['current']
        command = 'export-profile-archive:' + uuid4().hex
        await mutate(lambda: workflow.archive_export_profile(current.profile.profile_id, expected_version=current.version, command_id=command), command=command,
                     message=L('款式已停用；既有版本仍保留。', 'Profile archived; earlier versions are retained.'))

    async def discard():
        if not state['busy'] and state['refresh'] is None and await confirm_discard():
            paint(state['current'])
            status.set_text(L('已放棄未儲存的修改。', 'Unsaved edits discarded.'))

    create_button.on_click(lambda: create(False))
    duplicate_button.on_click(lambda: create(True))
    default_button.on_click(set_default)
    restore_button.on_click(restore)
    archive_button.on_click(archive)
    preview_button.on_click(preview_now)
    save_button.on_click(save)
    discard_button.on_click(discard)

    async def initialize():
        status.set_text(L('正在讀取款式…', 'Loading profiles…'))
        try:
            await load()
            status.set_text('')
            for button in (create_button, duplicate_button, restore_button, preview_button):
                button.enable()
        except PermissionError:
            status.set_text(L('此帳戶未獲授權管理匯出款式。', 'This account cannot manage export profiles.'))
            editor.props('inert')
            tools.set_visibility(False)
        except Exception:
            status.set_text(L('未能讀取款式，請重新載入本頁。', 'Profiles could not be loaded. Reload this page.'))
            editor.props('inert')
            tools.set_visibility(False)
    if guest:
        editor.props('inert')
    save_button.disable()
    discard_button.disable()
    for button in (create_button, duplicate_button, restore_button, preview_button):
        button.disable()
    ui.timer(.05, initialize, once=True)
