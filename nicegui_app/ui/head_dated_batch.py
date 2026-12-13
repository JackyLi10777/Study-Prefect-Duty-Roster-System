"""Batch dated availability, reviewed and committed as one Head operation."""
from datetime import date
from uuid import uuid4
from urllib.parse import urlencode

from nicegui import run, ui
from roster_core.command_backup_policy import receipt_backup_valid
from nicegui_app.ui.components import dialog
from nicegui_app.ui.date_display import applicable_weekdays, date_range_text, weekday_selection_text
from nicegui_app.ui.member_availability_coordination import affected_duty_label
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.person_labels import person_label
from nicegui_app.ui.identity_scheduling import DAY_NAMES
from nicegui_app.services.workflow_types import WorkflowConflictError


async def open_head_dated_batch(portal, parent):
    if parent.blocked():
        return
    with dialog(title=L('批量設定指定日期', 'Set dates for several prefects'),
                description=L('只改所選日期，保留每週可當值日。', 'Recurring availability stays the same.'),
                presentation='sheet',test_id='head-date-batch') as modal:
        state={'busy':False,'review':None,'intent':None,'matches':{},'page':1,'pages':1}
        selected = {}
        person_checks = []

        def invalidate(_=None):
            state['review']=state['intent']=None
            preview.clear()
            confirmed.set_value(False)
            sync()

        def change_scope(_=None):
            existing.set_options({}, value=None)
            invalidate()
        def sync():
            locked=state['busy'] or mutation.blocked()
            for control in (*controls, *person_checks):
                control.set_enabled(not locked)
            count = len(selected)
            selection_count.set_text(L(f'已選 {count} 人', f'{count} selected'))
            only_selected.set_enabled(not locked and bool(count))
            pages.set_visibility(not only_selected.value and (state['pages'] > 1 or len(state['matches']) > 4))
            previous.set_visibility(state['pages'] > 1)
            following.set_visibility(state['pages'] > 1)
            previous.set_enabled(not locked and state['page'] > 1)
            following.set_enabled(not locked and state['page'] < state['pages'])
            offered = applicable_weekdays(start.value, end.value, rule.value)
            days.set_visibility(bool(offered and end.value and start.value != end.value))
            for key, check in weekday_checks.items():
                check.set_visibility(key in offered)
            times.set_visibility(action.value == 'activity')
            existing.set_visibility(action.value == 'cancel' and bool(existing.options))
            ready = state['review'] is not None
            inspect_button.set_visibility(not ready)
            confirmed.set_visibility(ready)
            save.set_visibility(ready)
            save.set_enabled(not locked and ready and bool(confirmed.value))
            if locked:modal.props('persistent')
            else:modal.props(remove='persistent')

        def toggle_person(identity, label, checked):
            if checked:
                selected[identity] = label
            else:
                selected.pop(identity, None)
            if only_selected.value:
                if selected:
                    render_people()
                else:
                    only_selected.set_value(False)
            change_scope()

        def render_people():
            people.clear()
            person_checks.clear()
            matches = selected if only_selected.value else state['matches']
            with people:
                if not matches:
                    ui.label(L('找不到風紀，請更改姓名或班別。', 'No matches. Try a different name or class.'))
                for identity, label in matches.items():
                    check = ui.checkbox(label, value=identity in selected,
                        on_change=lambda e, key=identity, name=label: toggle_person(key, name, e.value))
                    person_checks.append(check)
            sync()

        async def load(page=1):
            if state['busy'] or mutation.blocked():return
            state['busy']=True;sync()
            try:
                result=await run.io_bound(portal.head_availability_people,query=search.value or '',page=page)
                if not mutation.alive():return
                matches = {row['id']: person_label(row['name'], row['className'], match_code=row.get('matchCode'))
                           for row in result['items']}
                state.update(matches=matches, page=result['page'], pages=result['pages'])
                if only_selected.value:
                    only_selected.set_value(False)
                else:
                    render_people()
                total = result['total']
                summary = L(f'共 {total} 人', f'{total} matches')
                if result['pages'] > 1:
                    summary = L(f"第 {result['page']}／{result['pages']} 頁", f"Page {result['page']}/{result['pages']}") + ' · ' + summary
                page_label.set_text(summary)
            except PermissionError:mutation.deny()
            except Exception:
                if mutation.alive():mutation.note(L('未能更新人員清單；原選擇保留。','Could not update people; previous selections are retained.'))
            finally:
                state['busy']=False
                if mutation.alive():sync()
        with ui.row().classes('head-review-search w-full items-center gap-2'):
            search = ui.input(L('搜尋姓名或班別', 'Search name or class')).classes('flex-1 min-w-0').props(
                'clearable enterkeyhint=search data-testid=batch-date-search')
            find = ui.button(L('搜尋', 'Search'), on_click=lambda:load()).props('outline no-caps data-testid=batch-date-find')
        with ui.row().classes('w-full items-center justify-between gap-2'):
            selection_count = ui.label().props('role=status data-testid=batch-date-count')
            only_selected = ui.switch(L('只看已選', 'Selected only'), on_change=lambda: render_people()).props(
                'data-testid=batch-date-selected')
        people = ui.element('div').classes('head-batch-people').props(
            'role=group data-testid=batch-date-people aria-label="' + L('選擇風紀', 'Choose prefects') + '"')
        with ui.row().classes('w-full items-center gap-2') as pages:
            previous=ui.button(icon='chevron_left',on_click=lambda:load(max(1,state['page']-1))).props('flat round aria-label="'+L('上一頁','Previous page')+'"')
            page_label=ui.label().classes('text-sm')
            following=ui.button(icon='chevron_right',on_click=lambda:load(min(state['pages'],state['page']+1))).props('flat round aria-label="'+L('下一頁','Next page')+'"')
        search.on('keydown.enter', lambda: load())
        search.on('clear', lambda: load())
        rule=ui.select({'weekly':L('常規更表','Regular roster'),'cp':'CP Test Revision'},value='weekly',
                       label=L('適用規則','Rules'),on_change=change_scope).classes('w-full').props('data-testid=batch-date-rule')
        with ui.grid(columns=2).classes('w-full gap-2'):
            start = ui.input(L('日期', 'Date'), on_change=change_scope).props(
                'type=date stack-label data-testid=batch-date-start').classes('grow min-w-0')
            end = ui.input(L('至（多日才填）', 'Until (if several days)'), on_change=change_scope).props(
                'type=date stack-label data-testid=batch-date-end').classes('grow min-w-0')
        with ui.row().classes('w-full gap-1 flex-wrap').props(
                'role=group data-testid=batch-date-days aria-label="' + L('適用星期', 'Applicable weekdays') + '"') as days:
            weekday_checks = {key: ui.checkbox(L(zh, en), value=True, on_change=change_scope).classes('min-h-11')
                              for key, zh, en in DAY_NAMES}
        action = ui.select({
            'off': L('整日未能當值', 'Unavailable all day'),
            'on': L('改回可當值', 'Make dates available'),
            'activity': L('登記學校活動時段', 'Add a school activity'),
            'cancel': L('取消學校活動時段', 'Remove a school activity'),
        }, value='off', label=L('設定', 'Change'), on_change=change_scope).classes('w-full').props(
            'data-testid=batch-date-allowed')
        with ui.grid(columns=2).classes('w-full gap-2') as times:
            begins = ui.input(L('活動開始', 'Activity starts'), on_change=invalidate).props(
                'type=time stack-label data-testid=batch-time-start').classes('grow min-w-0')
            finishes = ui.input(L('活動結束', 'Activity ends'), on_change=invalidate).props(
                'type=time stack-label data-testid=batch-time-end').classes('grow min-w-0')
        existing = ui.select({}, label=L('要取消的活動時段', 'Activity to remove'), on_change=invalidate).classes(
            'w-full').props('data-testid=batch-time-remove')
        reason=ui.input(L('原因（選填）','Reason (optional)')).classes('w-full').props('maxlength=1000 data-testid=batch-date-reason')
        status = ui.label().props('role=status aria-live=polite data-testid=batch-date-status')
        preview = ui.column().classes('w-full gap-2').props('data-testid=batch-date-preview')
        def receipt_matches(result,attempt):
            return (isinstance(result,dict) and receipt_backup_valid(result)
                and result.get('operation')=='head_dated_availability_batch'
                and result.get('commandId')==attempt['kwargs']['command_id']
                and result.get('review',{}).get('fingerprint')==attempt['expected']['fingerprint']
                and result.get('personIds')==sorted(attempt['args'][0])
                and result.get('baselineUnchanged') is True and result.get('publishedAction')=='KEEP_EXISTING')
        def describe(result):
            count = len(result['changedPersonIds'])
            if not count:
                return L('設定不變。', 'No changes made.')
            label = L(f'上次儲存 · 已更新 {count} 位風紀', f'Last saved · {count} prefect updated' if count == 1
                      else f'Last saved · {count} prefects updated')
            if window := result['scope'].get('activity'):
                change = L('已取消活動限制', 'Activity removed') if result['allowed'] else L('已登記活動', 'Activity added')
                label += f" · {change} {window['start']}–{window['end']}"
            return label

        mutation=MemberMutation(modal,status,parent=parent,test_id='batch-date',validator=receipt_matches,concise=True,
            retry_backup=True,describe=describe)
        def intent():
            first = date.fromisoformat(start.value or '')
            last = date.fromisoformat(end.value) if end.value else first
            offered = applicable_weekdays(first, last, rule.value)
            weekdays = offered if first == last else tuple(key for key in offered if weekday_checks[key].value)
            options = {'allowed': action.value in ('on', 'cancel'), 'rule_profile': rule.value}
            if action.value == 'activity':
                options['activity'] = {'start': begins.value, 'end': finishes.value}
            elif action.value == 'cancel' and existing.value:
                left, right = existing.value.split('–')
                options['activity'] = {'start': left, 'end': right}
            return (tuple(sorted(selected)), first, last, weekdays), options
        def render_affected(reviewed, *, expand=False):
            affected=[(row,duty) for row in reviewed['people'] for duty in row['affected']]
            if not affected:
                ui.label(L('沒有受影響的已發布當值。','No published duties are affected.'))
                return
            count = len(affected)
            ui.label(L(f'請另行核對 {count} 項已發布當值。人選維持不變。',
                       'Check the published duty separately. The assignment is unchanged.' if count == 1 else
                       f'Check {count} published duties separately. Assignments are unchanged.')).classes('font-medium')
            with ui.expansion(L('查看受影響當值','View affected duties'),value=expand).classes('w-full'):
                for person,duty in affected:
                    query=urlencode({'publication':duty['scheduleId'],'task':'published'})
                    label = person_label(person['name'], person['className'], match_code=person.get('matchCode'))
                    with ui.row().classes('head-batch-duty'):
                        with ui.column().classes('gap-1'):
                            ui.label(label).classes('font-medium')
                            ui.label(affected_duty_label(duty)).classes('text-sm whitespace-pre-line')
                        title = L('核對更表', 'Review roster')
                        link = ui.link(title, '/members/head?' + query).props('data-testid=batch-date-duty-link')
                        link.props['aria-label'] = f"{title} · {label} · {date_range_text(duty['date'], duty['date'])}"
        async def inspect():
            if state['busy'] or mutation.blocked():return
            state['busy']=True;sync()
            try:
                if not selected:
                    mutation.note(L('請先勾選風紀。', 'Select at least one prefect.'))
                    return
                if not start.value or end.value and end.value < start.value:
                    mutation.note(L('請核對開始及結束日期。', 'Check the start and end dates.'))
                    return
                args, kwargs = intent()
                if not args[3]:
                    if applicable_weekdays(args[1], args[2], rule.value):
                        mutation.note(L('請勾選適用星期。', 'Select at least one weekday.'))
                    else:
                        mutation.note(L('常規更表只適用於星期一至五。', 'Regular rosters run Monday to Friday.'))
                    return
                if action.value == 'activity' and (not begins.value or not finishes.value or begins.value >= finishes.value):
                    mutation.note(L('請填寫同日的活動時間，結束時間須遲於開始時間。',
                                    'Set the activity times. It must end later on the same day.'))
                    return
                if action.value == 'cancel' and not existing.value:
                    # Read the current windows for this selection. A cancellation
                    # must never reach the save path as a whole-day change.
                    current = await run.io_bound(lambda: portal.preview_head_dated_batch(*args, **kwargs))
                    if not mutation.alive() or intent() != (args, kwargs):
                        return
                    windows = sorted({time for person in current['people'] for day in person['calendar']
                                      for time in day.get('schoolActivities', ())})
                    if not windows:
                        mutation.note(L('所選風紀在這些日子沒有已登記的學校活動時段。',
                                        'No school activities for these prefects on the selected dates.'))
                        return
                    existing.set_options({time: time for time in windows}, value=windows[0] if len(windows) == 1 else None)
                    if not existing.value:
                        mutation.note(L('請選擇要取消的活動時段，再預覽。', 'Choose the activity to remove, then preview.'))
                        return
                    args, kwargs = intent()
                reviewed = await run.io_bound(lambda: portal.preview_head_dated_batch(*args, **kwargs))
                if not mutation.alive() or intent() != (args, kwargs):
                    return
                changed = any(person['changedDates'] for person in reviewed['people'])
                if changed:
                    state.update(review=reviewed, intent=(args, kwargs))
                confirmed.set_value(False)
                preview.clear()
                with preview:
                    calendar = reviewed['people'][0]['calendar']
                    period = date_range_text(calendar[0]['date'], calendar[-1]['date'])
                    if args[1] != args[2]:
                        period += ' · ' + weekday_selection_text(args[3])
                    ui.label(period + ' · ' + action.options[action.value]).classes('font-semibold mt-3')
                    if window := kwargs.get('activity'):
                        text = f"{window['start']}–{window['end']}"
                        if kwargs['allowed']:
                            ui.label(L(f'只取消 {text} 的活動限制。其他限制不變。',
                                       f'Remove only the {text} activity. Other restrictions stay in place.'))
                        else:
                            ui.label(L(f'只限已確認參加活動的風紀。{text} 以外的當值不受影響。',
                                       f'Include confirmed participants only. Duties outside {text} are unaffected.'))
                    elif any(day.get('restrictionCount') for person in reviewed['people'] for day in person['calendar']):
                        ui.label(L('已登記的活動及個別限制仍然生效。', 'Existing activities and individual restrictions still apply.'))
                    columns=[{'name':'name','field':'name','label':L('風紀','Prefect'),'align':'left'},
                             {'name':'className','field':'className','label':L('班別','Class'),'align':'left'},
                             {'name':'changedDates','field':'changedDates','label':L('變更日數','Changed dates'),'align':'right'}]
                    rows = [{'name': person_label(row['name'], match_code=row.get('matchCode')),
                             'className': row['className'], 'changedDates': row['changedDates'],
                             'personId': row['personId']} for row in reviewed['people']]
                    ui.table(columns=columns, rows=rows, row_key='personId').classes('w-full').props(
                        'dense flat hide-bottom wrap-cells')
                    render_affected(reviewed)
                mutation.note('' if changed else L('所選設定已符合，毋須更改。', 'No changes needed.'))
            except PermissionError:mutation.deny()
            except (ValueError,TypeError,WorkflowConflictError):
                if mutation.alive():mutation.note(L('請選擇人員、有效日期及適用星期；日期須在現行學年隊籍內。','Choose people, valid dates and weekdays within their current school-year memberships.'))
            finally:
                state['busy']=False
                if mutation.alive():sync()
        async def submit():
            if state['busy'] or mutation.blocked() or not state['review'] or not confirmed.value:return
            args,kwargs=state['intent'];reviewed=state['review']
            if intent() != (args,kwargs) or (action.value == 'cancel' and 'activity' not in kwargs):
                invalidate()
                return
            command='head-date-batch:'+uuid4().hex
            async def settled(result):
                if mutation.pending_backup():return
                if not mutation.alive():return
                state['review']=state['intent']=None
                existing.set_options({}, value=None)
                confirmed.set_value(False)
                preview.clear()
                with preview:
                    render_affected(result['review'],expand=True)
                mutation.projection_loaded()
            async def after_retry():
                if mutation.alive():sync()
            state['busy']=True;sync()
            try:
                note=await ui.run_javascript(f"(() => {{const el=document.getElementById('c{reason.id}'); return (el.matches('input')?el:el.querySelector('input')).value;}})()",timeout=5)
                if not mutation.alive() or state['review'] is not reviewed or not confirmed.value:
                    return
                await mutation.submit(portal.save_head_dated_batch,args,
                    {**kwargs,'reason':note,'preview_fingerprint':reviewed['fingerprint'],'command_id':command},
                    expected={'fingerprint':reviewed['fingerprint']},after=settled,after_retry=after_retry,result_path=None)
                if not mutation.blocked() and state['review'] is reviewed:
                    invalidate()
            finally:
                state['busy']=False
                if mutation.alive():sync()
        confirmed=ui.checkbox(L('我已核對人員、日期及已發布安排','I reviewed the people, dates and published duties'),on_change=lambda _:sync()).props('data-testid=batch-date-confirm')
        with ui.row().classes('w-full items-center gap-2 mt-3'):
            inspect_button = ui.button(L('預覽變更','Preview changes'), on_click=inspect).props(
                'no-caps data-testid=batch-date-review')
            save=ui.button(L('確認儲存','Save changes'),on_click=submit).props('no-caps data-testid=batch-date-save')
            close=ui.button(L('關閉','Close'),on_click=modal.close).props('flat no-caps')
        controls=[search,find,previous,following,rule,start,end,*weekday_checks.values(),action,begins,finishes,existing,
                  reason,inspect_button,confirmed,close]
        sync()
        modal.on('hide',modal.delete)
        modal.open()
        await load()
