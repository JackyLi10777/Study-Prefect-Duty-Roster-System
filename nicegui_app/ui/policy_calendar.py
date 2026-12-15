"""Edit effective-date rules without replacing the surrounding policy editor."""
from collections import Counter
from datetime import date
import json
from uuid import uuid4

from nicegui import ui

from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.components import dialog
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from roster_core.effective_policy import OperationalEvent, PolicyCalendar, PolicyPeriod
from roster_policy.configurable import BusinessId, TimeWindow, parse_business_id


def L(zh, en):
    return en if current_locale() == 'en' else zh


def event_kinds():
    return {
        'public_holiday': L('公眾假期', 'Public holiday'),
        'school_holiday': L('學校假期', 'School holiday'),
        'special_timetable': L('特別時間表', 'Special timetable'),
        'examination': L('測驗或考試', 'Test or examination'),
        'school_activity': L('學校活動', 'School activity'),
    }


def calendar_service_names(policies):
    """Keep one option per service, retaining names in effective date order."""
    labels = {}
    for policy in policies:
        posts = [post for post in getattr(policy, 'display_businesses', policy.businesses) if not post.archived]
        names = [business_label(post.business, post.display_name, post.display_name_zh) for post in posts]
        counts = Counter(names)
        titles = [f'{name} · {post.room}' if counts[name] > 1 and post.room else name
                  for name, post in zip(names, posts)]
        duplicates = Counter(titles)
        for index, (post, title) in enumerate(zip(posts, titles), 1):
            if duplicates[title] > 1:
                title += L(f' · 第 {index} 項', f' · Service {index}')
            labels.setdefault(post.business.value, {})[title] = None
    return {key: ' → '.join(versions) for key, versions in labels.items()}


def event_rule_versions(start, end, baseline, periods):
    """Only include rules that can cover this event, including gaps between periods."""
    if not start or (end and end < start):
        return tuple(dict.fromkeys([baseline, *(v for _, _, v in periods)]))
    stop = end or start
    versions = []
    covered = None
    for left, right, revision in sorted(periods):
        if not left or not right or right < left or right < start or left > stop:
            continue
        if (not covered and left > start) or (covered and (date.fromisoformat(left) - date.fromisoformat(covered)).days > 1):
            versions.append(baseline)
        versions.append(revision)
        covered = max(covered or right, right)
    if not covered or covered < stop:
        versions.append(baseline)
    return tuple(dict.fromkeys(versions))


def calendar_from_fields(year, baseline, periods, read_revision, *, events=()):
    references = {}
    def reference(revision):
        if revision not in references:
            references[revision] = read_revision(year, revision)
        return references[revision]
    return PolicyCalendar(reference(baseline), tuple(
        PolicyPeriod(date.fromisoformat(start), date.fromisoformat(end), reference(revision))
        for start, end, revision in periods), tuple(
        OperationalEvent(date.fromisoformat(start), date.fromisoformat(end or start), kind, name.strip(),
                         effect == 'all_day', tuple(parse_business_id(service) for service in services),
                         TimeWindow(start_time, end_time) if effect == 'window' else None)
        for start, end, kind, name, effect, services, start_time, end_time in events))


async def submit_calendar(workflow, year, calendar, revision, command, run_action):
    """Recover a committed result before exposing an uncertain save for retry."""
    def write():
        try:
            return 'saved', workflow.save_policy_calendar(year, calendar, expected_revision=revision, command_id=command)
        except WorkflowConflictError:
            return 'conflict', None
        except ValueError:
            return 'invalid', None
    outcome = await run_action(write)
    if outcome is not _OPERATION_FAILED:
        return outcome
    receipt = await run_action(lambda: workflow.policy_calendar_command_result(command_id=command))
    return ('saved', receipt) if receipt is not _OPERATION_FAILED and receipt is not None else ('unknown', None)


async def open_policy_calendar(workflow, *, year, run_action, return_to_planning=None):
    loaded = await run_action(lambda: (workflow.policy_current(year), workflow.policy_calendar(year)))
    if loaded is _OPERATION_FAILED:
        return
    latest, snapshot = loaded
    versions = {revision: L(f'規則 v{revision}', f'Rules v{revision}') for revision in range(1, latest.revision+1)}
    state = {'snapshot': snapshot, 'busy': False, 'dirty': False, 'intent': None, 'blocked': False}
    policies = {latest.revision: latest.policy}
    period_controls = []
    event_controls = []
    bounds = f'min={year}-09-01 max={year+1}-08-31'
    effects = {'note': L('沿用當日規則', 'Use the day’s rules'),
               'all_day': L('常規服務整日停開', 'Close regular services all day'),
               'services': L('停開指定服務', 'Close selected services'),
               'window': L('按時段停開', 'Close duties that overlap a time range')}
    with dialog(title=L('校務日曆', 'School calendar') if return_to_planning else L('規則生效日期', 'Rule effective dates'),
                description=L('按當值日期選用已儲存的規則。已發布更表不會改變；現有草稿須明確採用。',
                              'Use saved rules by duty date. Published rosters stay unchanged; existing drafts require explicit adoption.'),
                persistent=True, presentation='sheet', test_id='policy-calendar-dialog') as modal:
        modal.classes('sy-policy-calendar-modal')
        ui.add_css('''
        .sy-policy-calendar-modal .sy-dialog{max-width:760px}
        .sy-calendar-fields .q-field{min-width:0;width:100%}
        .sy-calendar-fields input{font-size:16px;min-width:0}
        .sy-calendar-period{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;align-items:center;padding:16px 0;border-bottom:1px solid var(--sy-border,#d6dce0)}
        .sy-calendar-period .q-btn{justify-self:end;min-width:44px;min-height:44px}
        .sy-calendar-event{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;align-items:center;padding:12px 0;border-bottom:1px solid var(--sy-border,#d6dce0)}
        .sy-calendar-event .sy-calendar-event-name{grid-column:1/-1}
        .sy-calendar-event .sy-calendar-event-scope{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;grid-column:1/-1}
        .sy-calendar-event .sy-calendar-event-scope .q-select,.sy-calendar-event .sy-calendar-event-note{grid-column:1/-1}
        .sy-calendar-event-scope .q-chip{height:auto;min-height:1.75em;max-width:100%;margin-inline:0}
        .sy-calendar-event-scope .q-chip__content,.sy-calendar-event-scope .q-chip__content .ellipsis{white-space:normal;overflow-wrap:anywhere;line-height:1.4}
        .sy-calendar-event .q-btn{grid-column:1/-1;justify-self:end;min-width:44px;min-height:44px}
        @media(max-width:560px){.sy-calendar-event .sy-calendar-event-choice{grid-column:1/-1}}
        @media(max-width:380px){.sy-calendar-event{grid-template-columns:minmax(0,1fr)}}
        @media(min-width:700px){.sy-calendar-period{grid-template-columns:minmax(0,1fr) minmax(0,1fr) minmax(0,1fr) 44px}}
        ''')
        status = ui.label().classes('w-full whitespace-pre-line').props('role=status aria-live=polite data-testid=calendar-status')
        from nicegui_app.ui.picture_guide import picture_guide_button
        picture_guide_button('head-calendar')
        with ui.column().classes('sy-calendar-fields w-full gap-3') as fields:
            baseline = ui.select(versions, label=L('其餘日期使用的規則', 'Rules outside these periods'),
                                 value=latest.revision).props('outlined data-testid=calendar-baseline').classes('w-full')
            ui.label(L('指定期間（包括開始及結束日期）', 'Specific periods (both dates included)')).classes('font-medium')
            rows = ui.column().classes('w-full gap-0')
            empty = ui.label(L('沒有指定期間，所有日期使用上方規則。', 'No specific periods; every date uses the rules above.')).classes('text-sm')
            add = ui.button(L('新增期間', 'Add period'), icon='add').props('outline data-testid=calendar-add')
            ui.label(L('校務日程', 'School events')).classes('font-medium mt-3')
            event_rows = ui.column().classes('w-full gap-0')
            add_event_button = ui.button(L('新增校務日程', 'Add school event'), icon='add').props('outline data-testid=calendar-add-event')
        with ui.row().classes('w-full gap-2 flex-wrap mt-4'):
            save = ui.button(L('儲存日曆', 'Save calendar')).props('data-testid=calendar-save')
            impact = ui.button(L('預覽更表影響', 'Preview roster impact'), icon='compare_arrows').props(
                'outline no-caps data-testid=calendar-impact')
            disable = ui.button(L('停用日曆', 'Disable calendar')).props('outline data-testid=calendar-disable')
            reload_button = ui.button(L('重新讀取', 'Reload')).props('flat data-testid=calendar-reload')
            close = ui.button(L('返回排表', 'Back to roster planning') if return_to_planning else
                              L('返回規則設定', 'Back to rule settings')).props('flat data-testid=calendar-close')

    def refresh_buttons():
        editing = not state['busy'] and not state['blocked'] and state['intent'] is None
        fields.props(remove='inert') if editing else fields.props('inert')
        save.set_enabled(not state['busy'] and not state['blocked'] and
                         (state['dirty'] or state['intent'] is not None or state['snapshot'].calendar is None))
        save.set_text(L('重試並核對結果', 'Retry and check result') if state['intent'] is not None else L('儲存日曆', 'Save calendar'))
        impact.set_enabled(editing)
        disable.set_enabled(editing and state['snapshot'].calendar is not None)
        reload_button.set_enabled(editing)
        close.set_enabled(not state['busy'])

    def changed(_=None):
        state['dirty'] = True
        refresh_buttons()

    def service_options(item, chosen):
        periods = [(p['start'].value or '', p['end'].value or '', p['revision'].value) for p in period_controls]
        selected = event_rule_versions(item['start'].value, item['end'].value, baseline.value, periods)
        names = calendar_service_names(policies[v] for v in selected if v in policies)
        names.update({service.value: business_label(service)
                      for service in (BusinessId.CP_FORM_1, BusinessId.CP_FORM_2, BusinessId.CP_FORM_3)})
        for service in chosen:
            if service not in names:
                old = calendar_service_names(policies.values()).get(service, L('已停用服務', 'Inactive service'))
                names[service] = old + L('（請核對日期）', ' (check dates)')
        return names

    def refresh_services():
        for item in event_controls:
            field = item['services']
            options = service_options(item, field.value)
            if options != field.options:
                field.set_options(options)

    def dates_changed():
        changed()
        refresh_services()

    def revision_changed(event):
        changed()
        revision = event.value
        if revision in policies:
            refresh_services()
            return

        async def read_selected_rule():
            reference = await run_action(lambda: workflow.policy_revision(year, revision))
            if modal.is_deleted:
                return
            if reference is _OPERATION_FAILED:
                status.set_text(L('未能讀取服務名稱。請重新選擇規則。', 'Could not load service names. Select the rules again.'))
                return
            policies[revision] = reference.policy
            refresh_services()
        return read_selected_rule()

    def add_period(start='', end='', revision=None, *, mark=True):
        item = {}
        with rows:
            with ui.element('div').classes('sy-calendar-period w-full') as row:
                item['start'] = ui.input(L('開始日期', 'Start date'), value=start, on_change=dates_changed).props(f'type=date outlined {bounds} data-testid=calendar-start')
                item['end'] = ui.input(L('結束日期', 'End date'), value=end, on_change=dates_changed).props(f'type=date outlined {bounds} data-testid=calendar-end')
                item['revision'] = ui.select(versions, label=L('使用規則', 'Use rules'), value=revision or latest.revision, on_change=revision_changed).props('outlined data-testid=calendar-period-version')
                def remove():
                    period_controls.remove(item)
                    row.delete()
                    empty.set_visibility(not period_controls)
                    dates_changed()
                ui.button(icon='delete_outline', on_click=remove).props(f'flat round aria-label="{attr(L("移除此期間", "Remove period"))}" data-testid=calendar-remove')
        period_controls.append(item)
        empty.set_visibility(False)
        if mark:
            dates_changed()

    def add_event(event=None):
        item = {}

        def choose_kind(change):
            if item['effect'].value in ('note', 'all_day'):
                item['effect'].set_value('all_day' if change.value in ('public_holiday', 'school_holiday', 'special_timetable') else 'note')
            changed()

        def show_scope(_=None):
            effect = item['effect'].value
            item['scope'].set_visibility(effect in ('services', 'window'))
            for input_name in ('time_start', 'time_end', 'time_note'):
                item[input_name].set_visibility(effect == 'window')

        def choose_effect():
            show_scope()
            changed()

        def remove():
            event_controls.remove(item)
            row.delete()
            changed()

        with event_rows, ui.element('div').classes('sy-calendar-event w-full') as row:
            item['name'] = ui.input(L('日程名稱', 'Event name'), value=event.name if event else '', on_change=changed).props(
                'outlined maxlength=120 data-testid=calendar-event-name').classes('sy-calendar-event-name')
            item['start'] = ui.input(L('日期', 'Date'), value=event.start.isoformat() if event else '', on_change=dates_changed).props(
                f'type=date outlined {bounds} data-testid=calendar-event-start')
            end = event.end.isoformat() if event and event.end != event.start else ''
            item['end'] = ui.input(L('結束日（選填）', 'End (optional)'), value=end, on_change=dates_changed).props(
                f'type=date outlined {bounds} data-testid=calendar-event-end')
            item['kind'] = ui.select(event_kinds(), label=L('類別', 'Category'), value=event.kind if event else 'school_activity',
                                     on_change=choose_kind).props('outlined data-testid=calendar-event-kind').classes('sy-calendar-event-choice')
            initial_effect = ('all_day' if event.close_all else 'window' if event.window else
                              'services' if event.services else 'note') if event else 'note'
            item['effect'] = ui.select(effects, label=L('服務安排', 'Service operation'), value=initial_effect, on_change=choose_effect).props(
                'outlined data-testid=calendar-event-operation').classes('sy-calendar-event-choice')
            chosen = [service.value for service in event.services] if event else []
            service_names = service_options(item, chosen)
            with ui.element('div').classes('sy-calendar-event-scope') as item['scope']:
                item['services'] = ui.select(service_names, value=chosen, multiple=True, label=L('服務', 'Services'),
                                             on_change=changed).props('outlined use-chips data-testid=calendar-event-services')
                from_time = event.window.start if event and event.window else ''
                to_time = event.window.end if event and event.window else ''
                item['time_start'] = ui.input(L('開始時間', 'Start time'), value=from_time, on_change=changed).props(
                    'outlined type=time data-testid=calendar-event-time-start')
                item['time_end'] = ui.input(L('結束時間', 'End time'), value=to_time, on_change=changed).props(
                    'outlined type=time data-testid=calendar-event-time-end')
                item['time_note'] = ui.label(L('未選服務即套用至全部。相撞的當值會整項停開。',
                                              'Leave services blank to cover all services. An overlapping duty closes in full.')).classes(
                                                  'sy-calendar-event-note text-sm')
            ui.button(icon='delete_outline', on_click=remove).props(
                f'flat round aria-label="{attr(L("移除此日程", "Remove event"))}" data-testid=calendar-event-remove')
        event_controls.append(item)
        show_scope()
        if event is None:
            item['name'].run_method('focus')
            changed()

    def show(value):
        state.update(snapshot=value, intent=None, dirty=False)
        rows.clear()
        period_controls.clear()
        event_rows.clear()
        event_controls.clear()
        policies[latest.revision] = latest.policy
        if value.calendar:
            for ref in (value.calendar.baseline, *(period.policy_ref for period in value.calendar.periods)):
                policies[ref.revision] = ref.policy
        baseline.set_value(value.calendar.baseline.revision if value.calendar else latest.revision)
        for period in value.calendar.periods if value.calendar else ():
            add_period(period.start.isoformat(), period.end.isoformat(), period.policy_ref.revision, mark=False)
        for event in value.calendar.events if value.calendar else ():
            add_event(event)
        empty.set_visibility(not period_controls)
        state['dirty'] = False
        status.set_text(L('日期安排已啟用。', 'Date schedule is enabled.') if value.calendar else
                        L('日期安排未啟用。可選擇規則及期間後儲存。', 'Date schedule is off. Choose rules and periods, then save.'))
        refresh_buttons()

    async def handle_calendar(*, preview=False, disabling=False):
        if state['busy'] or state['blocked'] or (preview and state['intent'] is not None):
            return
        state['busy'] = True
        refresh_buttons()
        try:
            if state['intent'] is None:
                if disabling:
                    calendar = None
                else:
                    # Read date inputs at click time, including the last native edit.
                    ids = [(item['start'].id, item['end'].id) for item in period_controls]
                    ids.extend(tuple(item[key].id for key in ('start', 'end', 'name', 'time_start', 'time_end')) for item in event_controls)
                    values = await ui.run_javascript('(() => ' + json.dumps(ids) +
                        '.map(pair => pair.map(id => {const el=document.getElementById("c"+id); return (el.matches("input") ? el : el.querySelector("input")).value;})))()')
                    count = len(period_controls)
                    periods = tuple((pair[0], pair[1], item['revision'].value) for pair, item in zip(values[:count], period_controls, strict=True))
                    events = []
                    for entry, item in zip(values[count:], event_controls, strict=True):
                        effect = item['effect'].value
                        services = item['services'].value if effect in ('services', 'window') else ()
                        if effect == 'services' and not services:
                            status.set_text(L('請為「停開指定服務」選擇至少一項服務。', 'Select at least one service to close.'))
                            return
                        if effect == 'window':
                            try:
                                TimeWindow(*entry[3:])
                            except ValueError:
                                status.set_text(L('請填寫停開的開始及結束時間，開始須早於結束。', 'Enter a closure start and a later end time.'))
                                return
                        events.append((*entry[:2], item['kind'].value, entry[2], effect, services, *entry[3:]))
                    def resolve():
                        try:
                            return calendar_from_fields(year, baseline.value, periods, workflow.policy_revision, events=events)
                        except ValueError:
                            return None
                    calendar = await run_action(resolve)
                    if calendar is _OPERATION_FAILED:
                        return
                    if calendar is None:
                        status.set_text(L('請填齊日程名稱和日期。日期須在本學年內，規則期間不可重疊，日程不可重複。',
                                          'Enter event names and dates within this school year. Rule periods must not overlap and events must be distinct.'))
                        return
                if preview:
                    from nicegui_app.ui.policy_impact import open_policy_impact
                    open_policy_impact(workflow, latest, calendar, run_action=run_action, return_focus_id=impact.id)
                    return
                state['intent'] = (calendar, state['snapshot'].revision, f'policy-calendar:{uuid4().hex}')
            calendar, revision, command = state['intent']
            outcome, result = await submit_calendar(workflow, year, calendar, revision, command, run_action)
            if outcome == 'saved':
                state['blocked'] = result.backup_status == 'pending'
                show(result.snapshot)
                status.set_text(L('日曆已儲存。', 'Calendar saved.') if calendar else
                                L('日期安排已停用；歷史版本及現有更表保留。', 'Date schedule disabled; history and existing rosters are retained.'))
                if state['blocked']:
                    status.set_text(status.text + L(' 備份待修復，暫時不能再儲存。', ' Backup repair is pending; further saves are paused.'))
            elif outcome in {'conflict', 'invalid'}:
                state['intent'] = None
                status.set_text(L('規則或生效日期已變更，請重新讀取後再儲存。原頁輸入保留。',
                                  'Rules or effective dates changed. Reload before saving; original page inputs remain.'))
            else:
                status.set_text(L('尚未確認儲存結果。請留在本頁，按「重試並核對結果」查核原來的修改。',
                                  'Result unconfirmed. Stay here and choose “Retry and check result” to check the original change.'))
        finally:
            state['busy'] = False
            if not modal.is_deleted:
                refresh_buttons()

    async def reload_calendar():
        nonlocal latest, versions
        if state['busy'] or state['intent'] is not None:
            return
        state['busy'] = True
        refresh_buttons()
        try:
            result = await run_action(lambda: (workflow.policy_current(year), workflow.policy_calendar(year)))
            if modal.is_deleted:
                return
            if result is _OPERATION_FAILED:
                status.set_text(L('未能讀取日曆，已保留你的修改。', 'Could not reload. Your edits are intact.')
                                if state['dirty'] else L('未能讀取日曆，請再試。', 'Could not reload. Please try again.'))
                return
            latest, current = result
            versions = {revision: L(f'規則 v{revision}', f'Rules v{revision}') for revision in range(1, latest.revision+1)}
            baseline.set_options(versions)
            show(current)
        finally:
            state['busy'] = False
            if not modal.is_deleted:
                refresh_buttons()

    add_event_button.on_click(lambda: add_event())

    async def leave(action='close'):
        pending = state['intent'] is not None
        if state['busy'] or (action != 'close' and (state['blocked'] or pending)):
            return

        async def proceed():
            if action == 'reload':
                await reload_calendar()
            elif action == 'disable':
                await handle_calendar(disabling=True)
            else:
                modal.close()

        if not state['dirty'] and not pending:
            await proceed()
            return
        title = L('放棄未儲存的日曆修改？', 'Discard unsaved calendar changes?')
        if pending:
            title = L('尚未確認儲存結果，仍要離開？', 'Leave before checking the result?')
            detail = L('離開後便無法在此處重試原操作。下次請先核對已儲存的日曆。', 'Leaving closes this retry. Check the saved calendar before editing again.')
            label = L('離開日曆', 'Leave calendar')
        elif action == 'reload':
            detail = L('重新讀取會以已儲存的日曆取代本頁修改。', 'Reloading replaces these edits with the saved calendar.')
            label = L('放棄並重新讀取', 'Discard and reload')
        elif action == 'disable':
            detail = L('停用後會沿用學年規則，現有更表維持不變。', 'New rosters will use the school year rules. Existing rosters stay unchanged.')
            label = L('放棄並停用日曆', 'Discard and disable calendar')
        else:
            detail = L('原頁的規則編輯內容會保留。', 'Rule edits on the original page are retained.')
            label = L('放棄並返回', 'Discard and return')
        with dialog(title=title, description=detail, presentation='alert', test_id='calendar-discard-dialog') as confirm:
            async def discard():
                confirm.close()
                await proceed()
            ui.button(label, on_click=discard).props('data-testid=calendar-discard')
            ui.button(L('留在日曆', 'Stay here') if pending else L('繼續編輯', 'Keep editing'), on_click=confirm.close).props('flat')
        confirm.on('hide', confirm.delete)
        confirm.open()

    baseline.on_value_change(revision_changed)
    add.on_click(lambda: add_period())
    save.on_click(lambda: handle_calendar())
    impact.on_click(lambda: handle_calendar(preview=True))
    disable.on_click(lambda: leave('disable'))
    reload_button.on_click(lambda: leave('reload'))
    close.on_click(lambda: leave())
    modal.on('keydown', lambda: leave(), js_handler="event => {if(event.key==='Escape' && !event.defaultPrevented){event.preventDefault();event.stopPropagation();emit();}}")
    def closed():
        modal.delete()
        if return_to_planning:
            return_to_planning()

    modal.on('hide', closed)
    show(snapshot)
    modal.open()
