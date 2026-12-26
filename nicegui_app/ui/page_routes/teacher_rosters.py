"""One authenticated, grant-bound published-roster page; no export surface."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.services.teacher_readers import TeacherRosterUnavailable
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import toggle_locale
from nicegui_app.ui.member_live import MemberLive
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.member_workbench import member_chrome
from nicegui_app.ui.shell import _sign_out
from nicegui_app.ui.date_display import date_selection_text


def _school_day():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def reader_order(publications, today):
    # Only count real service dates. CP and custom rosters can have gaps.
    def priority(index):
        days = publications[index]['days']
        upcoming = min((day for day in days if day >= today), default=None)
        if upcoming:
            return 0, upcoming
        return 1, -int(max(days).replace('-', ''))
    return sorted(range(len(publications)), key=priority)


@ui.page('/members/rosters')
async def teacher_rosters(identity: str | None = None):
    from nicegui_app.ui.trial_navigation import register_page_leave_guard
    # This reader has no business editor; service and live-grant checks stay intact.
    register_page_leave_guard(lambda: True)
    with surface(L('已發布更表', 'Published rosters'), home=True) as protected:
        actions = member_chrome(protected)
        protected.classes('teacher-workbench')
        ui.add_css(Path(__file__).parents[1].joinpath('teacher_workbench.css').read_text(encoding='utf8'))
        ui.label(L('已發布更表', 'Published rosters')).classes('text-2xl font-semibold').props('role=heading aria-level=1')
        def language():
            toggle_locale()
            ui.navigate.reload()
        with actions:
            if not getattr(protected, '_trial_navigation_enabled', False):
                ui.button(L('English', '中文'), on_click=language).props('flat data-testid=reader-language')
                ui.button(L('登出', 'Sign out'), on_click=_sign_out).props('outline data-testid=reader-sign-out')
        content = ui.column().classes('member-live w-full').props('data-testid=reader-content')
        live_host = ui.column().classes('w-full')
        client = ui.context.client
        state = {'disposed': False, 'denied': False, 'loading': False, 'selection': identity}
        def dispose():
            state['disposed'] = True
        client.on_delete(dispose)
        def alive():
            return not state['disposed'] and not state['denied'] and not content.is_deleted and not protected.is_deleted
        def denied():
            if not alive():
                return
            state['denied'] = True
            content.clear()
            with content:
                ui.label(L('登入或閱表權限已失效。請重新登入，如仍未能閱表，請聯絡 Head。',
                    'Sign in again. If you still cannot view rosters, contact a Head.')).props('role=alert data-testid=reader-denied')
                ui.link(L('重新登入', 'Sign in again'), '/auth/member')
        def stale(*, initial=False):
            if alive():
                content.clear()
                with content:
                    ui.label(L('未能核對最新授權與更表；請重新核對。',
                        'Current access and roster could not be verified. Refresh to retry.')).props('role=alert data-testid=reader-stale')
                    if initial:
                        ui.button(L('重新核對', 'Retry'), on_click=initialize).props('outline data-testid=reader-initial-retry')
        def unavailable():
            if alive():
                content.clear()
                with content:
                    ui.label(L('這份更表目前不可查閱。',
                        'This roster is currently unavailable.')).props(
                        'role=status data-testid=reader-roster-unavailable')
                    from nicegui_app.ui.trial_navigation import guarded_navigation_link
                    guarded_navigation_link(ui.link(L('查看已發布更表清單', 'View the published rosters list'),
                        '/members/rosters')).classes('min-h-11')
        def render(snapshot, can_record):
            if not alive():
                return
            today = state['school_day'] = _school_day()
            content.clear()
            with content:
                with ui.row().classes('teacher-reader-actions w-full') as reader_actions:
                    ui.label(snapshot['name']).classes('teacher-reader-name').props('data-testid=reader-name')
                    from nicegui_app.ui.trial_navigation import guarded_navigation_link
                    if identity is not None:
                        guarded_navigation_link(ui.link(L('所有更表', 'All rosters'),
                            '/members/rosters')).classes('min-h-11').props('data-testid=reader-all-rosters')
                    if can_record:
                        guarded_navigation_link(ui.link(L('記錄出席例外', 'Record attendance exceptions'),
                            '/members/attendance')).classes('min-h-11')
                    elif can_record is None:
                        ui.label(L('暫時未能核對出席紀錄權限，請重新載入。',
                            'Could not check attendance access. Reload to try again.')).props('role=status')
                    # Reader-only navigation already includes this guide. Mixed roles have a team menu.
                    if getattr(client, '_sy_navigation_role_key', (None,))[0] != 'teacher':
                        guarded_navigation_link(ui.link(L('閱表說明', 'Reader guide'),
                            '/members/help?reader=true#published-rosters')).props('data-testid=reader-help-link')
                rosters = snapshot['publications']
                if not rosters:
                    ui.label(L('暫時沒有已發布的更表。',
                        'There are no published rosters at the moment.')).props('data-testid=reader-empty')
                    return

                def roster_title(item):
                    return item['title'] or {'weekly': L('常規週表', 'Weekly roster'),
                        'cp': L('CP 更表', 'CP roster'), 'custom': L('自訂更表', 'Custom roster')}[item['mode']]

                order = reader_order(rosters, today)
                selected = next((i for i in order if rosters[i]['id'] == state['selection']), order[0])
                panels = []
                if len(rosters) > 1:
                    def switch(event):
                        if not alive() or event.sender.is_deleted or event.value not in order:
                            return
                        state['selection'] = rosters[event.value]['id']
                        for i, panel in enumerate(panels):
                            panel.set_visibility(i == event.value)

                    options = {i: roster_title(rosters[i]) + ' · ' +
                        date_selection_text(rosters[i]['days'], include_weekdays=False).replace('\n', ' / ') for i in order}
                    with reader_actions:
                        label = L('切換更表', 'Switch roster')
                        ui.select(options, value=selected, on_change=switch).classes('teacher-roster-picker').props(
                            f'outlined dense options-dense data-testid=reader-picker display-value="{attr(label)}" aria-label="{attr(label)}"')
                for index, roster in enumerate(rosters):
                    with ui.element('section').classes('teacher-publication').props(
                            f'id=reader-publication-{index} aria-labelledby=reader-title-{index}') as panel:
                        panels.append(panel)
                        panel.set_visibility(index == selected)
                        title = roster_title(roster)
                        with ui.element('header').classes('teacher-publication-heading'):
                            with ui.column().classes('gap-1'):
                                ui.label(title).classes('teacher-publication-title').props(
                                    f'role=heading aria-level=2 id=reader-title-{index}')
                                dates = roster['days']
                                span = date_selection_text(dates, include_weekdays=False)
                                ui.label(span).classes('teacher-publication-dates').style('white-space: pre-line').props('data-testid=reader-period')
                            ui.label(L('已發布', 'Published') + f" · v{roster['version']}").classes(
                                'teacher-publication-version').props('data-testid=reader-publication-status')
                        from nicegui_app.ui.roster_workspace import RosterWorkspace, reader_workspace_model, with_period_heading
                        def refuse_action(_event):
                            # A forged client action never obtains a workflow writer.
                            raise PermissionError('Published-roster reader controls are read-only.')
                        model = with_period_heading(reader_workspace_model(roster))
                        RosterWorkspace(model, on_action=refuse_action, reader_today=today).props('data-testid=reader-roster')
        async def initialize():
            if not alive() or state['loading']:
                return
            state['loading'] = True
            try:
                portal = get_member_portal()
                service = portal.teacher_readers()

                def read_page():
                    roster = service.snapshot(identity=identity)
                    try:
                        can_record = portal.attendance_exceptions().can_record()
                    except PermissionError:
                        raise
                    except Exception:
                        # Attendance is optional. A failed check must not hide the roster.
                        can_record = None
                    return roster, can_record

                snapshot, can_record = await run.io_bound(read_page)
            except TeacherRosterUnavailable:
                unavailable()
                return
            except PermissionError:
                denied()
                return
            except Exception:
                stale(initial=True)
                return
            finally:
                state['loading'] = False
            if not alive():
                return
            render(snapshot, can_record)

            async def refresh(_revision):
                try:
                    current, allowed = await run.io_bound(read_page)
                except TeacherRosterUnavailable:
                    unavailable()
                    return
                if alive():
                    render(current, allowed)

            # Foreground and socket reconnect still check the grant even
            # when the selected publication does not change.
            with live_host:
                MemberLive(service, {'readVersion': snapshot['readVersion']}, home=False,
                    refresh_due=lambda: state['school_day'] != _school_day(),
                    on_change=refresh, on_denied=denied, on_stale=stale).classes('w-full').props('data-testid=reader-live')

        await initialize()
