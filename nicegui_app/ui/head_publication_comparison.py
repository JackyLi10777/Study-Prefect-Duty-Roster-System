"""Page-owned, read-only comparison of authorized published roster versions."""
from datetime import date
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.services.head_roster_workspace import HeadRosterWorkspace
from nicegui import run, ui

from nicegui_app.services.publication_transfer import HEAD_REGISTRATION_REASON
from nicegui_app.services.roster_presentation import roster_location_label
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.components import bind_dialog_keyboard, dialog
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.person_labels import person_label
from roster_policy.configurable import BusinessId
from roster_policy.configurable import parse_business_id


def seat_description(value):
    if value is None:
        return L('這個版本沒有這項當值', 'This version has no such duty')
    states = {'vacant': L('空缺', 'Vacant'), 'day_closed': L('全天停開', 'Closed all day'),
        'business_closed': L('崗位停開', 'Post closed'),
        'unavailable': L('批准不設當值', 'Approved unavailable'), 'withdrawn': L('已撤回', 'Withdrawn')}
    if value['state'] == 'assigned':
        return person_label(value['name'], value['className'])
    return states.get(value['state'], value['state'])


def seat_context(value, post):
    if value is None:
        return '', ''
    place = roster_location_label(post, business_label(post, value.get('postLabel')), value['room'],
                                custom_display='postLabel' in value)
    return place, f"{value['start']}–{value['end']}"


async def open_head_comparison(portal, identity, owner, *, before_version=None, after_version=None, return_focus_id=None):
    if not owner.alive() or owner.unresolved() or owner.busy:
        return
    if getattr(owner, '_head_comparison_active', None) is not None:
        return
    state = dict(disposed=False, busy=False, epoch=0, page=1, history_ceiling=None,
                 result=None, setting_options=False, dirty=False)
    with dialog(title=L('比較已發布版本', 'Compare published versions'),
            description=L('選擇兩個版本，查看有變動的當值安排。', 'Select two versions to see what changed.'),
            test_id='head-comparison-dialog') as modal:
        controls = ui.row().classes('w-full items-end gap-3 flex-wrap')
        with controls:
            before = ui.select({}, label=L('較早版本', 'Earlier version')).classes('grow').style('min-width:8rem;flex-basis:8rem').props('data-testid=head-comparison-before')
            after = ui.select({}, label=L('較後版本', 'Later version')).classes('grow').style('min-width:8rem;flex-basis:8rem').props('data-testid=head-comparison-after')
        status = ui.label().classes('mt-3 font-medium').props('role=status aria-live=polite data-testid=head-comparison-status')
        content = ui.column().classes('w-full').props('data-testid=head-comparison-content')
        with ui.expansion(L('修訂歷程', 'Revision history')).classes('w-full').props('data-testid=head-comparison-history') as history:
            history_status = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=head-comparison-history-status')
            history_rows = ui.column().classes('w-full')
            history_actions = ui.row()
        history.set_visibility(False)

        def alive():
            return not state['disposed'] and owner.alive() and not modal.is_deleted

        def sync_controls():
            compare.set_enabled(not state['busy'])
            result = state['result']
            history_ready = result is not None and not state['dirty'] and not state['busy']
            newer.set_enabled(history_ready and result['historyPage'] > 1)
            older.set_enabled(history_ready and result['historyHasNext'])

        def changed():
            if state['setting_options'] or not alive():
                return
            state['epoch'] += 1
            state['dirty'] = True
            if state['result'] is not None:
                status.set_text(L('版本選擇已改變；按「比較所選版本」核對。', 'Selection changed. Compare the selected versions.'))
                content.clear()
                history_status.set_text(L('已顯示的歷程保留。比較所選版本後可繼續翻頁。',
                                          'The current history is retained. Compare the selected versions to continue paging.'))
            sync_controls()

        async def load(*, page=None):
            if not alive() or state['busy'] or (page is not None and (state['dirty'] or state['result'] is None)):
                return
            requested = (before_version, after_version) if state['result'] is None else (before.value, after.value)
            history_ceiling = None if page is None else state['history_ceiling']
            options = dict(before_version=requested[0], after_version=requested[1],
                           history_page=1 if page is None else page)
            if history_ceiling is not None:
                options['history_through_version'] = history_ceiling
            epoch = state['epoch']
            state['busy'] = True
            sync_controls()
            progress = history_status if page is not None else status
            progress.set_text(L('正在核對已儲存版本…', 'Checking saved versions…'))
            try:
                workspace = portal.roster_workspace()
                result = await run.io_bound(lambda: workspace.publication_comparison(identity, **options))
                if alive() and isinstance(workspace, HeadRosterWorkspace):
                    days = tuple(date.fromisoformat(day) for day in result['beforeDates'] + result['afterDates'])
                    await run.io_bound(workspace.require_current_dates, days)
                if not alive() or epoch != state['epoch']:
                    return
                state['setting_options'] = True
                try:
                    options = {v: 'v' + str(v) for v in result['versions']}
                    before.set_options(options, value=result['beforeVersion'])
                    after.set_options(options, value=result['afterVersion'])
                finally:
                    state['setting_options'] = False
                state.update(result=result, page=result['historyPage'], dirty=False,
                             history_ceiling=result['currentVersion'] if history_ceiling is None else history_ceiling)
                render(result)
                if page is not None:
                    history_status.run_method('focus')
            except PermissionError:
                if alive():
                    dispose()
                    owner.deny()
            except Exception:
                if alive() and epoch == state['epoch']:
                    if page is not None:
                        history_status.set_text(L('未能讀取這一頁，原比較及歷程保留。可重試。',
                                                  'Could not load that page. The comparison and history are retained. You can retry.'))
                        history_status.run_method('focus')
                    else:
                        status.set_text(L('未能核對這兩個版本。可按「比較所選版本」重試。',
                                          'Could not compare these revisions. Select Compare selected versions to retry.'))
            finally:
                state['busy'] = False
                if alive():
                    sync_controls()

        def render(result):
            content.clear()
            dates = result['afterDates'] or result['beforeDates']
            count = result['changedSeatCount']
            summary = L(f'{count} 項當值安排有變更', '1 duty changed' if count == 1 else f'{count} duties changed')
            status.set_text(f"v{result['beforeVersion']} → v{result['afterVersion']} · {summary}")
            with content:
                from nicegui_app.ui.date_display import date_selection_text
                period = date_selection_text(dates)
                if result['currentVersion'] != result['afterVersion']:
                    period += L(f" · 最新版本 v{result['currentVersion']}", f" · Latest version v{result['currentVersion']}")
                ui.label(period).style('white-space: pre-line').props('data-testid=head-comparison-dates')
                if not result['changes']:
                    ui.label(L('兩個所選版本的安排相同', 'The two selected revisions have the same arrangement')).props('data-testid=head-comparison-same')
                kinds = {'added': L('新增', 'Added'), 'removed': L('移除安排', 'Assignment removed'),
                    'filled': L('補缺', 'Vacancy filled'), 'vacant': L('留下空缺', 'Made vacant'),
                    'cancelled': L('取消當值', 'Duty cancelled'), 'state': L('當值狀態', 'Duty status'),
                    'person': L('換人', 'Person changed'), 'personDetails': L('人員資料', 'Person details'),
                    'postLabel': L('崗位顯示名稱', 'Post display name'), 'room': L('地點', 'Location changed'),
                    'time': L('時段', 'Time changed')}
                for item in result['changes']:
                    post = parse_business_id(item['post'])
                    earlier, later = item['before'], item['after']
                    old_context, new_context = seat_context(earlier, post), seat_context(later, post)
                    shared_place = old_context[0] if old_context[0] == new_context[0] else ''
                    shared_time = old_context[1] if old_context[1] == new_context[1] else ''
                    old_person, new_person = seat_description(earlier), seat_description(later)
                    with ui.element('section').classes('w-full border-b py-3').props('data-testid=head-comparison-change'):
                        with ui.column().classes('w-full gap-2'):
                            with ui.row().classes('w-full items-baseline gap-x-3 gap-y-1 text-sm'):
                                ui.label(date_range_text(item['date'], item['date']))
                                if shared_time:
                                    ui.label(shared_time).style('white-space:nowrap')
                            with ui.row().classes('w-full items-baseline gap-x-2 gap-y-1'):
                                ui.label(shared_place or business_label(post, (later or earlier).get('postLabel'))).classes('font-semibold break-words')
                                ui.label(L(f"第 {item['seatIndex']} 席", f"Seat {item['seatIndex']}")).classes('text-sm').style('white-space:nowrap')
                            changes = [L('更換同名同班成員', 'Different member with the same name and class')
                                       if key == 'person' and old_person == new_person else kinds[key] for key in item['kinds']]
                            ui.label(L('、', ', ').join(changes)).classes('text-sm')
                            with ui.row().classes('w-full items-start gap-3'):
                                for title, version, person, context in (
                                    (L('較早版本', 'Earlier'), result['beforeVersion'], old_person, old_context),
                                    (L('較後版本', 'Later'), result['afterVersion'], new_person, new_context),
                                ):
                                    with ui.column().classes('col min-w-0 gap-1'):
                                        ui.label(f'{title} · v{version}').classes('text-sm')
                                        ui.label(person).classes('font-semibold break-words')
                                        if not shared_place and context[0]:
                                            ui.label(context[0]).classes('text-sm break-words')
                                        if not shared_time and context[1]:
                                            ui.label(context[1]).classes('text-sm').style('white-space:nowrap')
            history.set_visibility(True)
            history_status.set_text(L(f"修訂歷程第 {result['historyPage']} 頁 · 截至 v{state['history_ceiling']}",
                                      f"Revision history, page {result['historyPage']} · through v{state['history_ceiling']}"))
            history_rows.clear()
            with history_rows:
                from nicegui_app.ui.page_routes.member_availability import _history_time
                for row in result['history']:
                    operation = {'published': L('首次發布', 'First publication'), 'corrected': L('修訂', 'Corrected'),
                        'withdrawn': L('撤回', 'Withdrawn'), 'republished': L('重新發布', 'Republished'),
                        'restored': L('還原當值安排', 'Duty restored')}.get(row['operation'], row['operation'])
                    ui.label(f"v{row['version']} · {operation} · {_history_time(row['recordedAt'])}").classes('text-sm break-words')
                    reason = L('Head 登記已議定調更', 'Agreed change recorded by Head') if row['reason'] == HEAD_REGISTRATION_REASON else row['reason']
                    if reason:
                        ui.label(reason).classes('text-sm break-words')
            newer.set_visibility(result['historyPage'] > 1)
            older.set_visibility(result['historyHasNext'])

        before.on_value_change(lambda _: changed())
        after.on_value_change(lambda _: changed())
        with controls:
            compare = ui.button(L('比較所選版本', 'Compare selected versions'), on_click=lambda: load()).props('data-testid=head-comparison-refresh')
        with history_actions:
            newer = ui.button(L('較新紀錄', 'Newer records'), on_click=lambda: load(page=state['page'] - 1)).props('flat')
            older = ui.button(L('較早紀錄', 'Older records'), on_click=lambda: load(page=state['page'] + 1)).props('flat')
        ui.button(L('關閉', 'Close'), on_click=modal.close).props('flat data-testid=head-comparison-close')

    def dispose():
        state['disposed'] = True
        if getattr(owner, '_head_comparison_active', None) is dispose:
            owner._head_comparison_active = None
        if not modal.is_deleted:
            modal.delete()
    owner._head_comparison_active = dispose
    if not getattr(owner, '_head_comparison_cleanup_bound', False):
        owner._head_comparison_cleanup_bound = True
        def disconnect():
            active = getattr(owner, '_head_comparison_active', None)
            if active is not None:
                active()
        owner.client.on_disconnect(disconnect)
        owner.client.on_delete(disconnect)
    def closed():
        dispose()
        if return_focus_id is not None and owner.alive():
            ui.run_javascript(f"document.getElementById('c{return_focus_id}')?.focus({{preventScroll:true}})")

    bind_dialog_keyboard(modal)
    modal.on('hide', closed)
    modal.open()
    await load()
