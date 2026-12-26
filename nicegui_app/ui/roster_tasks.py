"""Shared page-level destinations for the existing dated roster workflows."""
from datetime import timedelta
from urllib.parse import quote, urlencode
from nicegui import ui

from nicegui_app.ui.i18n import t
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.date_display import date_range_text, date_selection_text
from nicegui_app.ui.roster_context import navigate_to
from nicegui_app.ui.workflow_navigation import render_task_navigation


def hub_destination(mode, *, history=False):
    if mode not in {'weekly', 'cp', 'custom'}:
        raise ValueError('Unknown roster mode.')
    from nicegui_app.ui.roster_context import roster_route
    route = roster_route('/rosters/history' if history else '/rosters')
    return route if mode == 'weekly' else route + '?mode=' + mode


def mode_labels():
    return {'weekly': L('常規週表', 'Regular roster'), 'cp': 'CP Test Revision',
            'custom': L('自訂更表', 'Custom roster')}


def history_context(from_task='', page=1):
    """Only a known local list task can own a return destination."""
    if from_task not in {'', 'history'} or type(page) is not int or not 1 <= page <= 10000:
        raise ValueError('Choose a known roster task and valid history page.')
    return from_task, page


def detail_destination(identity, *, from_task='', page=1):
    from_task, page = history_context(from_task, page)
    from nicegui_app.ui.roster_context import roster_route
    route = roster_route('/rosters/' + quote(str(identity), safe=''))
    return route + '?' + urlencode({'from_task': from_task, 'page': page}) if from_task else route


def return_destination(mode, *, from_task='', page=1):
    from_task, page = history_context(from_task, page)
    route = hub_destination(mode, history=from_task == 'history')
    return route + ('&' if '?' in route else '?') + urlencode({'page': page}) if from_task else route


def summary_identity(item):
    """Describe the record that opens first, then its related revision."""
    from nicegui_app.ui.roster_ui_common import status_text
    start = item.week_start
    if item.mode == 'weekly':
        period = date_range_text(start, start + timedelta(days=4))
    else:
        first = date_range_text(start, start)
        period = L(f'{first}起', f'From {first}')

    if item.status == 'draft':
        current = L(f'草稿 v{item.draft_version} · 待核對', f'Draft v{item.draft_version} · Review needed')
        related = (L(f'發布版 v{item.publication_version} 已撤回', f'Publication v{item.publication_version} withdrawn')
                   if item.rebuilt else '')
    else:
        current = f'{status_text(item.status)} v{item.publication_version}'
        related = L(f'原草稿 v{item.draft_version}', f'Source draft v{item.draft_version}')
    return period, current, related


def _saved_row(workflow, item, *, navigate, history, page):
    period, current, related = summary_identity(item)
    name = ' · '.join(part for part in (item.title, period, current) if part)
    with ui.element('li').classes('sy-history-row'):
        with ui.element('div').classes('sy-history-identity').props('data-testid=roster-summary-identity'):
            with ui.element('div'):
                if item.title:
                    ui.label(item.title).classes('sy-history-name')
                first, separator, last = period.partition('至')
                with ui.element('div').classes('sy-history-period'):
                    ui.label(first)
                    if separator:
                        ui.label(separator + last)
            with ui.element('div'):
                ui.label(current)
                if related:
                    ui.label(related).classes('sy-history-reference')
        view = L('查看', 'View')
        button = ui.button(view, on_click=lambda: navigate(
            detail_destination(item.route_id, from_task='history' if history else '', page=page)
        )).props('outline no-caps data-testid=roster-open-summary')
        button.props['aria-label'] = f'{view} {name}'
        if item.mode == 'custom':
            from nicegui_app.ui.custom_templates import template_dialog
            with ui.element('div').classes('sy-history-tools'):
                reuse = L('重用設定', 'Reuse settings')
                copy = ui.button(reuse, on_click=lambda: navigate(
                    f'/rosters?mode=custom&custom_edit={item.draft_id}&custom_version={item.draft_version}&custom_copy=true'
                )).props('flat no-caps')
                copy.props['aria-label'] = f'{reuse} · {name}'
                save = L('存為範本', 'Save as template')
                template = ui.button(save, on_click=lambda: template_dialog(
                    workflow, source=(item.draft_id, item.draft_version, item.title)
                )).props('flat no-caps data-testid=custom-save-template')
                template.props['aria-label'] = f'{save} · {name}'


def render_saved_rosters(workflow, mode, *, page, history, navigate):
    """Use one extra summary to tell a full last page from a page with more records."""
    entries = workflow.dated_roster_summaries(mode=mode, page=page, lookahead=history)
    if not history and not entries:
        return
    with ui.element('section').classes('sy-saved-rosters w-full'):
        if not history:
            render_saved_heading()
        if not entries:
            render_empty_history(mode)
        else:
            with ui.element('ul').classes('sy-history-list').props('role=list') as records:
                records.props['aria-label'] = mode_labels()[mode]
                for item in entries[:20] if history else entries[:1]:
                    _saved_row(workflow, item, navigate=navigate, history=history, page=page)
        if history and (page > 1 or len(entries) > 20):
            with ui.row().classes('items-center'):
                if page > 1:
                    ui.button(L('上一頁', 'Previous'), on_click=lambda: navigate(
                        return_destination(mode, from_task='history', page=page - 1))).props('flat no-caps')
                ui.label(L(f'第 {page} 頁', f'Page {page}')).props('aria-current=page')
                if len(entries) > 20:
                    ui.button(L('下一頁', 'Next'), on_click=lambda: navigate(
                        return_destination(mode, from_task='history', page=page + 1))).props('flat no-caps')


def dates_text(plan):
    dates = tuple(plan.schedule.dates)
    label = date_selection_text(dates)
    if len(dates) <= 1 or (max(dates) - min(dates)).days + 1 == len(dates):
        return label
    return label + L(f'\n共 {len(dates)} 天', f'\n{len(dates)} days in total')


def snapshot_version_text(snapshot):
    if getattr(snapshot, 'status', None) == 'withdrawn':
        return L(f'已撤回 v{snapshot.version}', f'Withdrawn v{snapshot.version}')
    return L(f'草稿 v{snapshot.version}', f'Draft v{snapshot.version}') if hasattr(snapshot, 'schedule_id') else L(
        f'發布 v{snapshot.version}', f'Publication v{snapshot.version}')


def render_snapshot_identity(snapshot, *, test_id='roster-snapshot-identity'):
    """Use the selected immutable revision, never a latest-record lookup."""
    from roster_core.schedule_draft import draft_kind
    plan = snapshot.draft if hasattr(snapshot, 'schedule_id') else snapshot.plan
    mode = draft_kind(plan)
    title = f'{mode_labels()[mode]} · {plan.custom.title}' if plan.custom else mode_labels()[mode]
    with ui.column().classes('gap-1 w-full').props(f'data-testid={test_id}'):
        ui.label(title).classes('font-semibold break-words')
        ui.label(dates_text(plan)).classes('text-sm').style('white-space: pre-line; overflow-wrap: normal')
        ui.label(snapshot_version_text(snapshot)).classes('text-sm')


def render_hub_navigation(mode, *, history=False, settings=False):
    """Present one mode/task vocabulary without changing domain callbacks."""
    labels = mode_labels()
    request = ui.context.client.request
    with ui.column().classes('sy-roster-task-header w-full').props('data-testid=roster-task-header data-roster-mode='+mode):
        with ui.row().classes('sy-roster-title'):
            ui.label(L('排表與發布', 'Prepare and publish')).classes('text-2xl font-semibold').props(
                'role=heading aria-level=1')
            if not history and not settings and request is not None and request.url.path == '/members/head/rosters':
                from nicegui_app.ui.picture_guide import picture_guide_button
                picture_guide_button("head-rosters")
        controls = render_task_navigation(
            ((key, text, hub_destination(key, history=history)) for key, text in labels.items()),
            current=mode, label=L('排表模式', 'Roster mode'), test_id='roster-mode-navigation')
        # Retain existing caller/collector selectors on the shared controls.
        controls['cp'].props('data-testid=cp-mode')
        controls['custom'].props('data-testid=custom-mode')
        tasks = render_task_navigation((
            ('create', L('建立草稿', 'Create a draft'), hub_destination(mode)),
            ('history', t('roster_workflow_history'), hub_destination(mode, history=True)),
        ), current='settings' if settings else 'history' if history else 'create',
            label=L('排表工作', 'Roster task'), test_id='roster-task-navigation')
        if mode == 'weekly' and request is not None and (request.url.path == '/members/head/rosters'
                or request.url.path.startswith('/members/head/rosters/')):
            from nicegui_app.ui.trial_navigation import guarded_navigation_link
            with tasks['create'].parent_slot:
                guarded_navigation_link(ui.link(L('已發布更表', 'Published rosters'),
                    '/members/head?task=published').classes(
                        'sy-task-navigation-button inline-flex items-center no-underline').props(
                            'data-testid=roster-task-published data-task-key=published'))


def render_saved_heading():
    ui.label(L('最近一份更表', 'Most recent roster')).classes('text-lg font-semibold').props(
                 'role=heading aria-level=2 data-testid=roster-saved-heading')


def render_empty_history(mode):
    """An empty, successfully loaded page has a safe mode-preserving next step."""
    from nicegui_app.ui.components import empty_state
    empty_state(
        title=L('本頁沒有排表記錄', 'No rosters on this page'),
        body=L('可切換排表模式，查看其他更表紀錄。', 'Switch roster mode to view other records.'),
        icon='event_note', action_text=L('建立草稿', 'Create a draft'),
        on_action=lambda: navigate_to(hub_destination(mode)),
        action_test_id='roster-empty-create', test_id='roster-empty-history')


def render_editor_context(mode, *, status='draft'):
    """Use the main heading for regular and CP rosters. Keep withdrawal guidance visible."""
    if mode != 'custom' and status != 'withdrawn':
        return
    with ui.element('section').classes('sy-roster-stage-context').props(
            'aria-label="' + L('目前操作階段', 'Current workflow stage') +
            '" data-testid=roster-editor-stage data-roster-mode='+mode):
        if mode == 'custom':
            ui.label(mode_labels()[mode]).classes('text-sm font-semibold')
        if status == 'withdrawn':
            ui.label(L('這份更表已撤回。重新發布前須先重建草稿。',
                       'Withdrawn version. To publish again, rebuild a draft first.')).classes('text-sm')
