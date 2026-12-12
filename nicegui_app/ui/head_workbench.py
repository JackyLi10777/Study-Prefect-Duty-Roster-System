"""Head-owned presentation; existing services and mutation owners retain authority."""
import json
import inspect
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from nicegui import run, ui
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.brand import render_service_weave_mark
from nicegui_app.ui.html_safety import attr


def full_workspace_destination(*, draft='', week=''):
    """Keep only the known draft/week context on the canonical Head route."""
    if draft:
        from nicegui_app.services.dated_draft_types import draft_identity
        return '/members/head/rosters/' + draft_identity(draft)
    if week:
        selected = date.fromisoformat(week)
        if selected.weekday() != 0:
            raise ValueError('Select a Monday before opening the roster workspace.')
        return '/members/head/rosters?' + urlencode({'week':selected.isoformat()})
    return '/members/head/rosters'


async def open_full_workspace(owner, destination, *, editor=lambda: None):
    """Leave a Head task only after its real recovery and native dirty guard."""
    root = owner
    while root.parent is not None:
        root = root.parent
    def blocked():
        return (not owner.alive() or needs_visible_recovery(root, editor())
            or any(needs_visible_recovery(child) for child in root.children))
    if blocked() or getattr(root, '_opening_full_workspace', False):
        return
    root._opening_full_workspace = True
    try:
        route = destination()
        if inspect.isawaitable(route):
            route = await route
        if blocked():
            return
        if not isinstance(route, str) or not (route in {
                '/members/head', '/members/head?task=published', '/members/head?task=settings',
                '/members/head/rosters'}
                or route.startswith(('/members/head/rosters?', '/members/head/rosters/'))):
            raise ValueError('Use a fixed Head task destination.')
        warning = L('本頁有未儲存的修改。要放棄修改並切換 Head 工作區嗎？',
            'Discard the unsaved changes and switch Head work areas?')
        from nicegui_app.ui.trial_navigation import confirm_native_page_leave
        if not await confirm_native_page_leave(warning) or blocked():
            return
        ui.run_javascript('''(() => {
          sessionStorage.setItem('sy:route-focus','main');
          window.__syRouteProgress?.start();
          window.location.assign('''+json.dumps(route)+''');return true;
        })()''')
    except (ValueError, TimeoutError):
        if owner.alive():
            owner.note(L('未能確認目前日期或畫面狀態；原內容保留，請核對後再開啟。',
                'The date or current page state could not be confirmed. Inputs are retained; review before opening.'))
    finally:
        root._opening_full_workspace = False


def needs_visible_recovery(owner, editor=None):
    if not owner.alive():
        return False
    if owner.busy or owner.unresolved():
        return True
    if owner.settled_receipt and owner.settled_receipt.get('backupStatus') == 'pending':
        return True
    if editor is not None:
        attempt = editor.attempt
        return bool(editor.busy or attempt and (
            attempt.outcome in {'in_flight', 'unknown'} or
            attempt.receipt and attempt.receipt.get('backupStatus') == 'pending'))
    return False


def keep_recovery_visible(section, owner, editor=lambda: None):
    def changed():
        if owner.alive() and not section.is_deleted and not section.value and needs_visible_recovery(owner, editor()):
            section.set_value(True)
    section.on_value_change(lambda _: changed())


def reveal(section, owner):
    if not owner.alive() or section.is_deleted:
        return
    section.set_value(True)
    # Focus the surviving disclosure header, never summon a text keyboard.
    identifier = json.dumps(section.html_id)
    ui.run_javascript(f'''const section=document.getElementById({identifier});
      const header=section?.querySelector('.q-expansion-item__container > .q-item');
      header?.focus();section?.scrollIntoView({{block:'nearest',behavior:'instant'}});''')


def desk_roster_model(plan, *, version, generation):
    from nicegui_app.ui.roster_workspace import workspace_model
    model = workspace_model(plan, version=version, generation=generation)
    rows = {row['id']: row for row in model['rows']}
    times = {(cell.get('context') or rows[cell['row']])['time'] for cell in model['cells']
             if cell['state'] != 'not_applicable'}
    if len(times) == 1:
        model['sharedServiceTime'] = next(iter(times))
    model['showVersion'] = False
    return model


class HeadDesk:
    def __init__(self, protected):
        # Native export dialogs/selects still use the established component layer.
        ui.add_head_html('<link rel="stylesheet" href="/assets/css/sing-yin-components-v1.css">')
        ui.add_css(Path(__file__).with_suffix('.css').read_text(encoding='utf8'))
        protected.classes('head-workbench', remove='max-w-3xl')
        # This selects presentation only; existing Head services still authorize
        # every read and command. Synthetic identity selection is kept separate.
        self.trial = bool(getattr(protected, '_trial_navigation_enabled', False))
        if self.trial:
            protected.classes('head-desk-trial')
        with ui.element('header').classes('head-desk-header') as own_header:
            with ui.row().classes('head-desk-brand'):
                render_service_weave_mark(test_id='head-desk-mark')
                with ui.column().classes('gap-0'):
                    ui.label('服事經緯').classes('head-desk-brand-name')
                    ui.label('Service Weave').classes('head-desk-brand-en')
            with ui.element('nav').props('aria-label="'+L('主要導覽', 'Main navigation')+'"').classes('head-desk-nav'):
                ui.link(L('我的當值', 'My duties'), '/members').props('tabindex=0')
                ui.link(L('Head 工作台', 'Head workbench'), '/members/head').props('aria-current=page tabindex=0')
                ui.link(L('通知', 'Notifications'), '/members/notifications').props('tabindex=0')
                ui.link(L('使用說明', 'Help'), '/members/help').props('tabindex=0')
        own_header.set_visibility(not self.trial)
        ui.label(L('Head 工作台', 'Head workbench')).classes('head-desk-title').props('role=heading aria-level=1')
        self.year = ui.label().classes('head-desk-year')
        self.status = ui.column().classes('head-desk-status')
        self.viewbar = ui.row().classes('head-task-navigation').props('aria-label="'+L('Head 工作區', 'Head work areas')+'"')
        self.overview = ui.column().classes('head-task-overview w-full').props('data-testid=head-overview')
        self.views, self.owner, self.settings_editor = {}, None, lambda: None
        query = ui.context.client.request.query_params
        task = query.get('task', 'published' if query.get('publication') else 'overview')
        self.task = task if task in {'overview', 'published', 'settings'} else 'overview'
        self.viewbar.set_visibility(self.trial);self.overview.set_visibility(self.trial)
        with ui.element('div').classes('head-desk-grid'):
            self.main = ui.column().classes('head-desk-main')
            self.rail = ui.column().classes('head-desk-rail')

    def actions(self, generation, registration, owner, *, workspace_destination=None):
        self.owner = owner
        self.workspace_destination = workspace_destination or getattr(
            generation, '_full_workspace_destination', full_workspace_destination)
        if generation is not None:
            generation._open_full_workspace = self.open_workspace
        self.views['overview'] = self.overview
        if registration is not None:
            self.views['published'] = registration
        self.viewbar.set_visibility(True)
        with self.viewbar:
            self.view_buttons = {}
            for task, label in (
                    ('overview', L('Head 概覽', 'Head overview')),
                    ('published', L('已發布更表', 'Published rosters')),
                    ('prepare', L('排表與發布', 'Prepare and publish')),
                    ('settings', L('聯絡資料與設定', 'Contact and settings'))):
                self.view_buttons[task] = ui.button(label,
                    on_click=lambda _event, value=task:self.select_view(value)).props(
                        f'flat no-caps data-testid=head-view-{task}')
        with self.overview:
            with ui.element('section').classes('head-roster-start'):
                ui.label(L('更表工作', 'Roster tasks')).props('role=heading aria-level=2')
                with ui.row().classes('head-overview-actions'):
                    ui.button(L('建立／繼續草稿', 'Create / continue a draft'), icon='edit_calendar',
                        on_click=self.open_workspace).props('no-caps data-testid=head-desk-generate')
                    ui.button(L('查看已發布更表', 'Review published rosters'), icon='calendar_month',
                        on_click=lambda:self.select_view('published')).props('outline no-caps data-testid=head-desk-published')
                    ui.button(L('登記已議定安排', 'Record an agreed change'), icon='swap_horiz',
                        on_click=lambda:self.open_registration(registration)).props('flat no-caps data-testid=head-desk-register')
        with self.rail:
            management_title = L('其他 Head 管理工作', 'Other Head management')
            with ui.expansion(management_title).classes('w-full head-desk-management'):
                with ui.element('nav').classes('head-desk-task-links').props(f'aria-label="{attr(management_title)}"'):
                    ui.link(L('調更審批', 'Review exchanges'), '/members/head/exchanges')
                    ui.link(L('審核可當值日申請', 'Review availability requests'), '/members/head/availability').props('data-testid=head-desk-availability')
                    ui.link(L('學年隊籍與分類', 'School-year memberships and classification'), '/members/head/memberships').props('data-testid=head-desk-memberships')
                    ui.link(L('問卷收集與進度', 'Questionnaire collections and progress'), '/members/head/availability-collections')
            from nicegui_app.ui.devotional import render_daily_summary
            render_daily_summary()
        self.select_view(self.task, initial=True)

    def bind_settings(self, section, editor=lambda: None):
        self.views['settings'] = section
        self.settings_editor = editor
        section.set_visibility(self.task == 'settings')
        section.set_value(self.task == 'settings')

    async def review_queue(self, portal, mutation):
        from nicegui_app.ui.head_review_workbench import head_exchange_destination, review_groups
        from nicegui_app.ui.trial_navigation import guarded_navigation_link
        try:
            queue = await run.io_bound(portal.head_work_queue)
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            queue = None
        if not mutation.alive():
            return

        with self.overview, ui.element('section').classes('head-review-start'):
            ui.label(L('待處理申請', 'Requests to handle')).props('role=heading aria-level=2')
            with ui.element('nav').classes('head-desk-task-links').props(
                    f'aria-label="{attr(L("Head 待處理事項", "Head work queue"))}" data-testid=head-work-queue'):
                def link(label, route, key, count=None):
                    text = label if count is None else L(f'{label} · {count} 項', f'{label} · {count}')
                    with guarded_navigation_link(ui.link(target=route).props(
                            f'data-testid=head-queue-{key} aria-label="{attr(text)}"')):
                        ui.label(label)
                        if count is not None:
                            ui.label(L(f'{count} 項', str(count))).classes(
                                'head-queue-count' + (' has-work' if count else ''))

                if queue is None:
                    ui.label(L('未能更新待辦數目，可直接開啟審核頁。', 'Counts are unavailable. You can open the review pages.')).props('role=status')
                elif not (sum(queue['reviews'].values()) or queue['application'] or queue['availability']):
                    ui.label(L('目前沒有待處理申請。', 'No requests need your attention.')).props('role=status')
                if queue is not None:
                    for key, label in review_groups().items():
                        if queue['reviews'][key]:
                            link(L(f'審核{label}', f'Review {label.lower()}'),
                                head_exchange_destination('review', key), key, queue['reviews'][key])
                else:
                    link(L('調更審核', 'Review duty changes'), head_exchange_destination('review'), 'review')
                link(L('待發布或套用', 'Awaiting publication or application'), head_exchange_destination('apply'),
                    'apply', queue['application'] if queue is not None else None)
                link(L('可當值日申請', 'Availability requests'), '/members/head/availability',
                    'availability', queue['availability'] if queue is not None else None)
                link(L('排表前請假', 'Pre-generation leave'), '/members/head/rosters?task=leave', 'leave')

    async def open_workspace(self):
        await open_full_workspace(self.owner, self.workspace_destination, editor=self.settings_editor)

    def select_view(self, task, *, initial=False):
        if task not in {'overview', 'published', 'prepare', 'settings'}:
            return
        if task == 'prepare':
            return self.open_workspace()
        if not initial and self.owner and (needs_visible_recovery(self.owner, self.settings_editor())
                or any(needs_visible_recovery(child) for child in self.owner.children)):
            ui.notify(L('請先處理目前操作的結果或復原，再切換工作區。',
                'Resolve the current result or recovery before changing work areas.'), type='warning')
            return
        if not initial and task != self.task:
            destination = '/members/head' if task == 'overview' else '/members/head?' + urlencode({'task':task})
            return open_full_workspace(self.owner, lambda:destination, editor=self.settings_editor)
        self.task = task
        for name, section in self.views.items():section.set_visibility(name == task)
        self.rail.set_visibility(task == 'overview')
        for name, button in self.view_buttons.items():
            button.props('aria-pressed='+str(name == task).lower())
            button.classes('head-task-current' if name == task else '', remove='' if name == task else 'head-task-current')
        self.view_buttons['overview'].set_text(L('Head 概覽', 'Head overview'))
        # This is presentation state only. Reload still re-authorizes every read.
        ui.run_javascript('''const url=new URL(location.href);
            if(url.pathname==='/members/head'){url.searchParams.set('task', '''+json.dumps(task)+''');
            history.replaceState(null,'',url.pathname+url.search+url.hash);}''')

    async def open_registration(self, registration):
        if self.task != 'published':
            outcome = self.select_view('published')
            if inspect.isawaitable(outcome):
                await outcome
            return
        if registration is None:
            return
        identifier = json.dumps(registration.html_id)
        ui.run_javascript('''const root=document.getElementById('''+identifier+''');
            const editor=root?.querySelector('[data-testid="head-registration-editor"]');
            const header=editor?.querySelector('.q-item');
            if(header?.getAttribute('aria-expanded')!=='true')header?.click();
            header?.focus();editor?.scrollIntoView({block:'nearest'});''')
