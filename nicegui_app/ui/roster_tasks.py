"""Shared page-level destinations for the existing dated roster workflows."""
from urllib.parse import quote, urlencode
from nicegui import ui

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
    """Describe one already-authorised summary, without another snapshot query."""
    from nicegui_app.ui.roster_ui_common import status_text
    mode = mode_labels()[item.mode]
    title = item.title or mode
    state = L('待核對', 'Review needed') if item.status == 'draft' else status_text(item.status)
    context = ' · '.join((date_range_text(item.week_start, item.week_start), *([mode] if mode != title else []), state))
    versions = [L(f'草稿 v{item.draft_version}', f'Draft v{item.draft_version}')]
    if item.publication_version is not None:
        published_state = status_text(item.publication_status)
        version = L(f'發布 v{item.publication_version}', f'Publication v{item.publication_version}')
        versions.append(version if item.publication_status == item.status else f'{version} · {published_state}')
    return title, context, ' / '.join(versions)


def render_summary_identity(item):
    with ui.column().classes('gap-1 min-w-0').props('data-testid=roster-summary-identity'):
        for index, text in enumerate(summary_identity(item)):
            ui.label(text).classes('font-semibold break-words' if index == 0 else 'text-sm break-words')


def dates_text(plan):
    dates = tuple(plan.schedule.dates)
    label = date_selection_text(dates)
    if len(dates) <= 1 or (max(dates) - min(dates)).days + 1 == len(dates):
        return label
    return label + L(f'\n共 {len(dates)} 天', f'\n{len(dates)} days in total')


def snapshot_version_text(snapshot):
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
            ('history', L('草稿與歷史', 'Drafts and history'), hub_destination(mode, history=True)),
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


def render_saved_heading(*, history=False):
    ui.label(L('已儲存的草稿與發布版本', 'Saved drafts and publications') if history else
             L('最近一份排表', 'Most recent roster')).classes('text-lg font-semibold').props(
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
    """Explain the current editor stage; never imply a commit from navigation."""
    with ui.element('section').classes('sy-roster-stage-context').props(
            'aria-label="' + L('目前操作階段', 'Current workflow stage') +
            '" data-testid=roster-editor-stage data-roster-mode='+mode):
        ui.label(mode_labels()[mode]).classes('text-sm font-semibold')
        if status != 'draft':
            hint = {
                'published': L('已發布版本 · 匯出或明確登記變更', 'Published version · export or explicitly record changes'),
                'withdrawn': L('已撤回版本 · 查看紀錄或明確重建草稿', 'Withdrawn version · review history or explicitly rebuild a draft'),
            }[status]
            ui.label(hint).classes('text-sm')
