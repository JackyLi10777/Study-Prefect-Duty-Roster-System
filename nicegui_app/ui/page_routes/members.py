"""Member reads and fixed Head actions; no administrative workflow forwarding."""
from roster_core.command_backup_policy import receipt_backup_valid
from dataclasses import replace
from uuid import UUID, uuid4
from urllib.parse import urlencode

from nicegui_app.ui.date_display import date_range_text
from nicegui import run, ui

from roster_core.collaboration_policy import CollaborationPolicy
from nicegui_app.access_context import AccessMode
from nicegui_app.runtime import current_page_context, get_member_portal
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.page_shared import _next_monday
from nicegui_app.ui.i18n import day_label, t, toggle_locale
from nicegui_app.ui.member_surface import L, surface as _surface
from nicegui_app.ui.reference_details import reference_details
from nicegui_app.ui.shell import _reload_after_preference_change, _sign_out
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.trial_navigation import guarded_navigation_link
from nicegui_app.ui.workflow_navigation import page_shortcuts
from roster_policy.configurable import BusinessId


def _head_roster_receipt(result):
    import hashlib
    from roster_core.command_backup_policy import receipt_fields
    from roster_core.dated_draft import encode_draft
    from roster_core.publication import encode_publication
    snapshot = result.snapshot
    is_draft = hasattr(snapshot, 'schedule_id')
    document = encode_draft(snapshot.draft) if is_draft else encode_publication(snapshot)
    return {'commandId': result.command_id,
        'scheduleId': snapshot.schedule_id if is_draft else snapshot.identity.value,
        'version': snapshot.version, 'documentDigest': hashlib.sha256(document.encode('utf8')).hexdigest(),
        'replayed': result.replayed,
        **receipt_fields(result.backup_policy_version or 1, result.backup_status)}


def _head_roster_receipt_matches(result, attempt):
    import hashlib
    import re
    command = attempt['kwargs']['command_id']
    identity = ('DRAFT-'+hashlib.sha256(command.encode()).hexdigest()[:32]
        if attempt['expected']['kind']=='generate' else 'ROSTER-'+attempt['args'][0][6:])
    return (type(result) is dict and result.get('commandId')==command and result.get('scheduleId')==identity
        and type(result.get('version')) is int and result['version']==1
        and type(result.get('replayed')) is bool and receipt_backup_valid(result)
        and type(result.get('documentDigest')) is str and re.fullmatch('[0-9a-f]{64}',result['documentDigest']) is not None)


def _head_roster_panel(portal, protected, parent):
    """Review existing opening policy, generate, review, then explicitly publish."""
    from datetime import date, timedelta
    from nicegui_app.ui.roster_workspace import RosterWorkspace, workspace_model
    # The guided workspace is shared presentation, not synthetic authority.
    trial = bool(getattr(protected, '_trial_navigation_enabled', False))
    with ui.expansion(L('排表與發布', 'Prepare and publish a roster')).classes('w-full').props('data-testid=head-roster-panel') as section:
        panel = ui.column().classes('w-full')
        with panel:
            state = {'epoch':0, 'policy':None, 'draft':None, 'publication':None, 'published':False, 'receiptEpoch':None, 'loading':False}
            stage = ui.label(L('1 選週與開放規則 → 2 核對草稿 → 3 明確發布',
                '1 Week and opening rules → 2 Review draft → 3 Explicit publication')).classes('head-flow-stage').props('role=status data-testid=head-roster-stage')
            stage.set_visibility(trial)
            if trial:
                with ui.expansion(L('操作提示與教學', 'Guidance and tutorial'),value=True).classes('head-flow-help w-full') as flow_help:
                    flow_hint = ui.label().classes('text-sm head-task-intro').props('data-testid=head-roster-hint')
                    ui.link(L('排表、發布與調換教學（另開分頁）', 'Roster preparation, publication and swaps (opens in a new tab)'),
                        '/members/help#head-rosters', new_tab=True).props('data-testid=head-roster-guide')
                saved_button = ui.button(L('開啟已儲存草稿', 'Open a saved draft'),
                    on_click=lambda:saved_drafts()).props('outline data-testid=trial-list-drafts')
                saved = ui.column().classes('w-full').props('data-testid=trial-saved-drafts')
                new_draft_label = ui.label(L('新建週草稿', 'Create a new weekly draft')).classes('font-semibold').props('role=heading aria-level=2')
            selected_week = ui.label().classes('head-flow-week').props('data-testid=head-roster-selected-week')
            selected_week.set_visibility(False)
            status = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=head-roster-status')
            mutation = MemberMutation(panel, status, parent=parent, validator=_head_roster_receipt_matches,
                describe=lambda r: L('草稿已建立，請核對後才發布。', 'Draft created; review before publishing.')
                    if r['scheduleId'].startswith('DRAFT-') else L('發布操作已完成。', 'Publication action committed.'),
                test_id='head-roster', concise=True)
            async def full_destination():
                from nicegui_app.ui.head_workbench import full_workspace_destination
                if state['draft'] is not None:
                    return full_workspace_destination(draft=state['draft'].schedule_id)
                requested = ui.context.client.request.query_params
                if not state['epoch'] and requested.get('draft'):
                    return full_workspace_destination(draft=requested['draft'])
                value = await ui.run_javascript(f'''(() => {{
                  const node=document.getElementById('c{monday.id}');
                  const input=node?.matches('input')?node:node?.querySelector('input');
                  return input?.value??null;
                }})()''')
                if not isinstance(value, str) or not value:
                    raise ValueError('The displayed Monday is unavailable.')
                return full_workspace_destination(week=value)
            section._full_workspace_destination = full_destination
            async def open_full():
                callback = getattr(section, '_open_full_workspace', None)
                if callback is not None:
                    await callback()
            ui.button(L('開啟完整排表工作區', 'Open full roster workspace'), on_click=open_full).props(
                'outline data-testid=head-open-full-workspace')
            def changed():
                if not mutation.alive() or state['loading']:return
                state.update(epoch=state['epoch']+1, policy=None, draft=None, publication=None, published=False)
                opening_confirm.set_value(False);publish_confirm.set_value(False)
                policy_view.clear();workspace.clear()
                if trial:present_phase('setup')
            monday_value = _next_monday()
            monday = ui.input(L('週一日期', 'Monday'), value=monday_value.isoformat(), on_change=changed).props('type=date data-testid=head-roster-week').classes('w-full')
            closed_dates, offered_dates, closed_checks = set(), set(), []
            closed_week, updating_closed = None, False
            with ui.column().classes('head-closed-dates w-full').props('role=group data-testid=head-roster-closed') as closed:
                closed_title = ui.label(L('整日停開日期', 'Full-day closures')).classes('font-semibold')
                ui.label(L('點選本週需要整日停開的日期，可選多天；不選則沿用開放規則。',
                    'Select any dates that must close for the whole day. Leave all unselected to keep the opening rules.')).classes('text-sm head-task-intro')
                closed_grid = ui.row().classes('head-closed-grid w-full').props('data-testid=head-roster-closed-grid')
                closed_summary = ui.label().classes('text-sm').style('white-space: pre-line').props('role=status aria-live=polite data-testid=head-roster-closed-summary')
                clear_closed_button = ui.button(L('全部取消', 'Clear selection'), on_click=lambda:clear_closed()).props('flat data-testid=head-roster-closed-clear')
            closed.props(f'aria-labelledby={closed_title.html_id} aria-describedby={closed_summary.html_id}')

            def closed_summary_changed():
                if offered_dates:
                    from nicegui_app.ui.date_display import date_selection_text
                    closed_summary.set_text(L('已選：\n', 'Selected:\n') + date_selection_text(closed_dates) if closed_dates else
                        L('未選取額外停開日期。', 'No additional full-day closures selected.'))
                clear_closed_button.set_visibility(bool(closed_dates))

            def clear_closed():
                nonlocal updating_closed
                if not closed_dates:return
                updating_closed = True
                try:
                    closed_dates.clear()
                    for check in closed_checks:check.set_value(False)
                finally:updating_closed = False
                closed_summary_changed();changed()

            def closed_day_changed(event, day):
                if (updating_closed or not mutation.alive() or event.sender.is_deleted
                        or day not in offered_dates):return
                if (day in closed_dates) == (event.value is True):return
                if event.value is True:closed_dates.add(day)
                else:closed_dates.discard(day)
                closed_summary_changed();changed()

            def refresh_closed_dates():
                nonlocal closed_week
                if not mutation.alive():return
                try:
                    week = date.fromisoformat(monday.value)
                    if week.weekday()!=0 or week>date.max-timedelta(days=4):raise ValueError('Monday required')
                except (TypeError, ValueError):week = None
                if week==closed_week and offered_dates:return
                previous_week = closed_week
                closed_dates.clear();offered_dates.clear();closed_checks.clear();closed_grid.clear()
                # Native date entry can report an empty value before the new
                # date. Retain the last valid week for the change explanation.
                if week is not None:closed_week=week
                if week is None:
                    closed_summary.set_text(L('先選擇有效的週一日期，再選停開日。', 'Choose a valid Monday before selecting closed dates.'))
                else:
                    names=(L('週一','Mon'),L('週二','Tue'),L('週三','Wed'),L('週四','Thu'),L('週五','Fri'))
                    with closed_grid:
                        for index, name in enumerate(names):
                            day=week+timedelta(days=index);offered_dates.add(day)
                            closure_label = f"{date_range_text(day, day)} {name} " + L("整日停開", "closed all day")
                            closed_checks.append(ui.checkbox(name+'\n'+f'{day.month}/{day.day}',
                                on_change=lambda event, value=day:closed_day_changed(event,value)).classes('head-closed-day').props(
                                    f'data-testid=head-closed-day-{day.isoformat()} aria-label="{attr(closure_label)}"'))
                    closed_summary_changed()
                    if previous_week is not None and week!=previous_week:
                        closed_summary.set_text(L('週次已更改；請重新選擇停開日期。', 'Week changed; select the closed dates again.'))
                clear_closed_button.set_visibility(False)

            monday.on_value_change(refresh_closed_dates)
            refresh_closed_dates()
            policy_view = ui.column().classes('w-full')
            workspace = ui.column().classes('w-full')
            opening_confirm = ui.checkbox(L('我已核對本週開放規則及停開日期', 'I have checked this week’s opening rules and closed dates')).props('data-testid=head-roster-opening-confirm')
            publish_confirm = ui.checkbox(L('我已核對此版本，包括所有空缺，確認發布', 'I have reviewed this version, including all vacancies, and confirm publication')).props('data-testid=head-roster-publish-confirm')

            async def preview():
                if mutation.unresolved() or mutation.busy or not mutation.alive():return
                epoch = state['epoch']
                try:
                    week = date.fromisoformat(monday.value)
                    if week.weekday()!=0:raise ValueError('Monday required')
                    year = week.year if week.month>=9 else week.year-1
                    policy = await run.io_bound(lambda: portal.head_roster_policy(year))
                    if not mutation.alive() or epoch!=state['epoch']:return
                    state['policy'] = policy;opening_confirm.set_value(False)
                    if trial:
                        flow_hint.set_text(L('開放規則已載入。核對後勾選確認，再按「生成草稿」；這一步不會發布。',
                            'Opening rules loaded. Review them, check the confirmation, then Generate draft. This does not publish the roster.'))
                    # A fresh explicit review may start new work after settlement;
                    # an unknown original command is never released this way.
                    mutation.projection_loaded()
                    policy_view.clear()
                    with policy_view:
                        ui.label(L('本週採用的開放規則', 'Opening rules for this week')+f' · {year}–{year+1} · v{policy.revision}')
                        names = (L('一','Mon'),L('二','Tue'),L('三','Wed'),L('四','Thu'),L('五','Fri'),L('六','Sat'),L('日','Sun'))
                        for post in policy.policy.businesses:
                            days = '、'.join(names[d] for d in post.open_weekdays or ()) if post.enabled else L('停開','Closed')
                            ui.label(f'{business_label(post.business, post.display_name, post.display_name_zh)} · {post.room or ""} · {days} · '+L(f'{post.capacity} 人',f'{post.capacity} people'))
                except PermissionError:mutation.deny()
                except Exception:
                    state['policy']=None
                    mutation.note(L('未能核對開放規則。請檢查週一日期；未設定的學年須先由受信任管理入口設定。',
                        'Could not verify opening rules. Check the Monday date; an unconfigured year needs trusted administrative setup.'))

            async def refreshed(receipt, epoch):
                if not mutation.alive():return
                state['receiptEpoch'] = epoch
                await load_snapshot(receipt['scheduleId'], epoch)

            async def load_snapshot(identity, epoch):
                if not mutation.alive():return
                if epoch!=state['epoch']:
                    mutation.note(L('結果已儲存；較新的輸入未被取代。', 'Result saved; newer input has not been replaced.'))
                    return
                is_draft = identity.startswith('DRAFT-')
                snapshot = await run.io_bound(lambda: portal.head_roster_draft(identity) if is_draft
                    else portal.head_roster_publication(identity))
                if not mutation.alive() or epoch!=state['epoch']:return
                prior = state['draft'] if is_draft else state['publication']
                prior_id = (prior.schedule_id if is_draft else prior.identity.value) if prior else None
                if prior and (prior_id != identity or snapshot.version<prior.version):
                    raise ValueError('A historical receipt cannot replace a newer view')
                state.update(draft=snapshot if is_draft else None, publication=None if is_draft else snapshot,
                    published=not is_draft and snapshot.status=='published')
                publish_confirm.set_value(False);workspace.clear()
                with workspace:
                    if not trial:
                        ui.label((L('待核對草稿', 'Draft for review') if is_draft else L('目前已發布', 'Currently published')
                            if snapshot.status=='published' else L('目前已撤回', 'Currently withdrawn'))+f' · v{snapshot.version}').props('role=heading aria-level=3')
                    plan = snapshot.draft if is_draft else snapshot.plan
                    vacant = sum(cell.state=='vacant' for cell in plan.cells)
                    ui.label(L(f'空缺 {vacant} 個；停開與未達人手要求的時段不可視為正常開放。',
                        f'{vacant} vacancies. Closed or understaffed periods must not be treated as normally operable.')).props('data-testid=head-roster-vacancies')
                    def refuse(_event):raise PermissionError('This review does not accept draft edits')
                    model = workspace_model(plan,version=snapshot.version)
                    if trial:model['readOnly'] = True
                    RosterWorkspace(model, on_action=refuse)
                    if is_draft or snapshot.status == 'published':
                        from nicegui_app.ui.head_sharing import share_image_button, published_sharing
                        if is_draft:
                            share_image_button(portal, mutation, lambda: (identity, snapshot.version), draft=True)
                        else:
                            with ui.row().classes('sy-published-sharing'):
                                published_sharing(portal, mutation, snapshot)
                    documents = ui.expansion(L('文件與版本資料', 'Documents and version details')).classes('head-flow-technical w-full').props('data-testid=head-roster-documents') if trial else ui.column()
                    with documents:
                        if is_draft or snapshot.status=='published':
                            from nicegui_app.ui.head_exports import open_head_exports
                            ui.button(L('下載核對 PDF','Download review PDF') if is_draft else L('匯出／下載','Export / download'),
                                on_click=lambda:open_head_exports(portal,identity,snapshot.version,mutation)).props('outline data-testid=head-roster-export')
                        from nicegui_app.ui.weekly_output import render_weekly_preview
                        render_weekly_preview(snapshot, read_current=lambda: portal.head_roster_draft(identity)
                            if is_draft else portal.head_roster_publication(identity),
                            read_profile=portal.roster_workspace().export_profile, on_denied=mutation.deny)
                        if trial:
                            reference_details((L('更表參考編號', 'Roster reference'), identity)).props(
                                'data-testid=trial-roster-identity')
                mutation.projection_loaded()
                if trial:
                    plan = snapshot.draft if is_draft else snapshot.plan
                    actual_week = plan.schedule.dates[0].isoformat()
                    if monday.value != actual_week:
                        state['loading'] = True
                        try:monday.set_value(actual_week)
                        finally:state['loading'] = False
                    from nicegui_app.ui.date_display import date_selection_text
                    selected_week.style('white-space: pre-line').set_text(date_selection_text(plan.schedule.dates) + '\n' +
                        (L('草稿待核對', 'Draft for review') if is_draft else L('已發布', 'Published'))+f' · v{snapshot.version}')
                    selected_week.set_visibility(True)
                    present_phase('review' if is_draft else 'published')
                    ui.run_javascript('''const url=new URL(location.href);
                        if(url.pathname==='/members/head'){
                        url.searchParams.set('task','prepare');url.searchParams.set('week','''+repr(actual_week)+''');
                        url.searchParams.set('draft','''+repr(identity if is_draft else '')+''');
                        history.replaceState(null,'',url.pathname+url.search+url.hash);}''')
                await ui.run_javascript("document.querySelector('[data-testid=head-roster-status]')?.focus()")

            async def generate():
                if mutation.blocked() or not state['policy'] or not opening_confirm.value:return
                try:
                    week = date.fromisoformat(monday.value)
                    dates = tuple(sorted(closed_dates))
                except ValueError:
                    mutation.note(L('請使用有效日期。', 'Enter valid dates.'));return
                policy, epoch = state['policy'], state['epoch']
                def writer(*args,**kwargs):return _head_roster_receipt(portal.head_generate_roster(*args,**kwargs))
                await mutation.submit(writer,(policy.year_start,policy.revision,week),
                    dict(confirmed=True,command_id='head-draft:'+uuid4().hex,closed_dates=dates),
                    expected={'kind':'generate'},after=lambda r:refreshed(r,epoch),result_path=None)

            async def publish():
                snapshot = state['draft']
                if mutation.blocked() or snapshot is None or state['published'] or not publish_confirm.value:return
                epoch = state['epoch']
                def writer(*args,**kwargs):return _head_roster_receipt(portal.head_publish_roster(*args,**kwargs))
                await mutation.submit(writer,(snapshot.schedule_id,),
                    dict(expected_draft_version=snapshot.version,confirmed=True,command_id='head-publish:'+uuid4().hex),
                    expected={'kind':'publish'},after=lambda r:refreshed(r,epoch),result_path=None)

            preview_button = ui.button(L('核對開放規則', 'Review opening rules'),on_click=preview).props('outline data-testid=head-roster-review-policy')
            generate_button = ui.button(L('生成草稿', 'Generate draft'),on_click=generate).props('data-testid=head-roster-generate')
            publish_button = ui.button(L('確認發布', 'Confirm publication'),on_click=publish).props('data-testid=head-roster-publish')
            async def read_again():
                if mutation.unresolved() or not mutation.alive() or mutation.settled_receipt is None:return
                try:await refreshed(mutation.settled_receipt,state['receiptEpoch'])
                except PermissionError:mutation.deny()
                except Exception:mutation.note(L('讀取失敗，已提交結果仍保留。', 'Read failed; the committed result is retained.'))
            ui.button(L('重新讀取已提交結果', 'Reload committed result'),on_click=read_again).props('flat')
            if trial:
                async def open_saved(identity, week):
                    if mutation.unresolved() or mutation.busy or not mutation.alive():return
                    monday.set_value(week)
                    state.update(epoch=state['epoch']+1, draft=None, publication=None, published=False)
                    try:
                        await load_snapshot(identity, state['epoch'])
                    except PermissionError:mutation.deny()
                    except Exception:mutation.note(L('未能讀取已儲存草稿；未作更改。', 'Saved draft could not be read; nothing changed.'))
                async def saved_drafts():
                    if mutation.unresolved() or mutation.busy or not mutation.alive():return
                    try:
                        rows = await run.io_bound(portal.trial_head_saved_drafts)
                        if not mutation.alive():return
                        saved.clear()
                        with saved:
                            if not rows:
                                ui.label(L('目前沒有已儲存草稿；請在下方新建。',
                                    'No saved drafts yet. Create one below.'))
                            for row in rows:
                                ui.button(L(f'開啟已儲存草稿：{date_range_text(row.week_start, row.week_start)}', f'Open saved draft: {date_range_text(row.week_start, row.week_start)}'),
                                    on_click=lambda _event, identity=row.draft_id, week=row.week_start.isoformat():open_saved(identity, week)).props(
                                        f'outline data-testid=trial-head-draft data-draft-id={row.draft_id} data-week={row.week_start}')
                    except PermissionError:mutation.deny()
                    except Exception:mutation.note(L('未能列出已儲存草稿；未作更改。', 'Saved drafts could not be listed; nothing changed.'))
                def choose_another_week():
                    if mutation.unresolved() or mutation.busy or not mutation.alive():return
                    present_phase('setup')
                another_week = ui.button(L('返回選週／已儲存草稿', 'Back to week / saved drafts'),
                    on_click=choose_another_week).props('flat data-testid=head-roster-back-setup')
                def present_phase(phase):
                    setup = phase == 'setup'
                    flow_help.set_value(setup)
                    for item in (monday, closed, policy_view, opening_confirm, preview_button, generate_button, saved, saved_button, new_draft_label):
                        item.set_visibility(setup)
                    workspace.set_visibility(not setup)
                    publish_confirm.set_visibility(phase == 'review');publish_button.set_visibility(phase == 'review')
                    another_week.set_visibility(not setup)
                    stage.set_text(L('1 選週與開放規則', '1 Week and opening rules') if setup else
                        L('2 核對草稿 → 3 勾選確認並發布', '2 Review draft → 3 Confirm and publish') if phase=='review' else
                        L('發布結果已儲存', 'Publication result saved'))
                    flow_hint.set_text(L('已有草稿：先選「開啟已儲存草稿」。新建：填週一日期，核對開放規則後生成草稿。',
                        'Already have a draft? Open a saved draft above. For a new week, enter Monday and review opening rules before generating it.') if setup else
                        L('核對姓名、日期、房間、時間及所有空缺，再勾選此版本的確認，按「確認發布」。',
                        'Check names, dates, rooms, times and all vacancies, then confirm this version and choose Confirm publication.') if phase=='review' else
                        L('發布結果已儲存。如需調整現行安排，請到「已發布週表」。',
                        'The publication result is saved. To change current duties, open Published rosters.'))
                    if setup:selected_week.set_visibility(False)
                present_phase('setup')
                requested = ui.context.client.request.query_params
                import re
                draft_id = requested.get('draft', '')
                week = requested.get('week', '')
                if re.fullmatch(r'DRAFT-[0-9a-f]{32}', draft_id) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', week):
                    ui.timer(0.1, lambda:open_saved(draft_id, week), once=True)
            from nicegui_app.ui.head_workbench import keep_recovery_visible
            keep_recovery_visible(section, mutation)
    return section


def _activation_receipt_matches(result, attempt):
    # Account identity is supplied only by the command owner's receipt; the
    # eligible status projection deliberately does not disclose an account ID.
    if not (type(result) is dict and result.get("commandId") == attempt["kwargs"]["command_id"]
            and result.get("status") == "active" and type(result.get("replayed")) is bool
            and receipt_backup_valid(result)
            and type(result.get("accountId")) is str):
        return False
    try:
        return str(UUID(result["accountId"])) == result["accountId"]
    except ValueError:
        return False


def ordered_home_duties(duties, reference_time):
    """Current/next duties first, without guessing an unconfigured school timezone."""
    if not reference_time:
        return tuple(duties), False
    clock = reference_time[:16]
    ordered = sorted(duties, key=lambda duty: (duty["date"], duty["serviceStart"], duty["seat"]))
    upcoming = [duty for duty in ordered if duty["date"] + "T" + duty["serviceEnd"] > clock]
    past = [duty for duty in reversed(ordered) if duty["date"] + "T" + duty["serviceEnd"] <= clock]
    return tuple(upcoming + past), bool(upcoming)


def _home_action(text, callback, test_id, *, outlined=False):
    """Native home controls retain the existing server callbacks."""
    with ui.element("button").props(f"type=button data-testid={test_id}").classes(
        "member-home-action member-home-action--" + ("secondary" if outlined else "quiet")
    ).on("click", callback) as button:
        ui.label(text)
    return button


def _member_home_support(status):
    if status.get('readerPreparation'):
        return
    with page_shortcuts(L('登記與支援', 'Registration and help')):
        links = [
            ui.link(t("member_annual_availability_questionnaire"), "/members/availability-collections").props("data-testid=member-collections"),
            ui.link(L("使用說明", "Help"), "/members/help").classes("min-h-11").props("data-testid=member-help"),
            ui.link(L('聯絡方式', 'Contacts'), '/members/help#contacts').classes('min-h-11').props('data-testid=member-contacts'),
        ]
        if status.get('publishedRosterReader') is True:
            links.append(ui.link(L('查看已發布更表', 'View published rosters'), '/members/rosters').props('data-testid=reader-entry'))
        if status.get('status') == 'eligible':
            for link in links:
                guarded_navigation_link(link)


def render_member_activation(surface, portal, status, heading, *, initial=False, questionnaire=None, publication=None):
    """Use one account review and receipt from the home page or the original questionnaire."""
    from nicegui_app.services.member_portal import activation_review
    appointment = status.get('headAppointment')
    registration = status.get('registration')
    review = registration or appointment
    if appointment:
        heading.set_text(L('核對 Head 任期', 'Check your Head appointment'))
    if review:
        ui.label(f"{review['name']} · {review['className']}").classes(
            'text-lg font-semibold').props('data-testid=member-registration-name')
    if appointment:
        if registration:
            ui.label(L('上任時的班別', 'Class at the start of your term') + ' · ' + appointment['className']).props(
                'data-testid=member-head-class')
        period = ui.label(date_range_text(appointment['start'], appointment['end'])).classes(
            'tabular-nums').props('data-testid=member-head-term')
        if not appointment['active']:
            upcoming = ui.label(L('任期開始當日才可進入 Head 工作台。', 'Your Head workbench opens when your term starts.'))
        hint = L('資料有誤，請先聯絡負責老師。', 'If any details are incorrect, check with your teacher first.')
    elif registration:
        hint = L('資料有誤，請先聯絡 Head 核對。', 'If any details are incorrect, check with the Head before continuing.')
    elif status.get('readerPreparation'):
        hint = L('這個帳戶可查閱已發布的更表。請確認啟用。', 'Activate this account to view published duty rosters.')
    elif status.get('bindingTransfer'):
        hint = L('確認後只會轉移這個登入方式，帳戶、當值和權限維持不變。',
                 'Only this sign-in method will be transferred. Your account, duties and access stay the same.')
    else:
        hint = L('已核對校內電郵。啟用帳戶後，即可查看當值及填寫問卷。',
                 'Your school email is verified. Activate your account to see your duties and complete the questionnaire.')
    prompt = ui.label(hint)
    receipt = ui.label().props("role=status aria-live=polite data-testid=member-activation-status")
    def activation_message(_result):
        if appointment and not appointment['active']:
            start = date_range_text(appointment['start'], appointment['start'])
            return L(f'帳戶已啟用。你可由{start}起使用 Head 工作台。',
                     f'Account activated. Your Head workbench opens on {start}.')
        return L("帳戶已啟用。", "Account activated.")

    mutation = MemberMutation(surface, receipt,
        describe=activation_message,
        validator=_activation_receipt_matches, test_id="member-activation", concise=True)
    selected = '/members?' + urlencode({'publication': publication}) if publication is not None else None
    if questionnaire:
        title, target = L('開啟問卷', 'Open questionnaire'), questionnaire
    elif selected:
        title, target = L('查看這份更表', 'View this roster'), selected
    elif registration and registration.get('openForm'):
        title = L('填寫可當值日問卷', 'Complete the availability questionnaire')
        target = '/members/availability-collections/' + registration['openForm']
    elif appointment and appointment['active']:
        title, target = L('前往 Head 工作台', 'Go to Head workbench'), '/members?start=1'
    elif status.get('readerPreparation'):
        title, target = L('查看已發布更表', 'View published rosters'), '/members/rosters'
    elif initial:
        title, target = L('進入首頁', 'Go to home page'), '/members?start=1'
    else:
        title, target = L('查看我的當值', 'View my duties'), '/members'
    destination = ui.link(title, target).props("data-testid=member-activation-duties")
    if review:
        destination.classes('member-home-action member-home-action--secondary')
    destination.set_visibility(False)
    check_again = ui.link(L('重新核對資料', 'Check details again'), questionnaire or selected or '/members').classes(
        'member-home-action member-home-action--secondary').props('data-testid=member-review-again')
    check_again.set_visibility(False)
    command = f"member-activate:{uuid4().hex}"
    def presented(_result):
        if mutation.alive() and not destination.is_deleted:
            if appointment:
                if appointment['active']:
                    heading.set_text(L('Head 帳戶', 'Head account'))
                else:
                    heading.set_text(L('我的帳戶', 'My account'))
                    period.set_visibility(False)
                    upcoming.set_visibility(False)
            destination.set_visibility(True)
    async def activate():
        if mutation.blocked():
            return
        button.disable()
        try:
            details = dict(command_id=command, expected_registration=activation_review(status))
            await mutation.submit(portal.activate, (), details,
                expected={"kind": "activation"}, after=presented, result_path=None)
        finally:
            mutation.activation_controls(button, prompt)
            if mutation.did_not_commit():
                prompt.set_visibility(False)
                button.set_visibility(False)
                mutation.note(L('未有更改帳戶。', 'No changes made to your account.'))
                check_again.set_visibility(True)
    button = ui.button(L('確認啟用', 'Confirm activation') if review else
        L('啟用唯讀帳戶', 'Activate read-only account') if status.get('readerPreparation') else L("確認登入轉移", "Confirm login transfer") if status.get("bindingTransfer") else L("啟用我的成員帳戶", "Activate my member account"), on_click=activate).props("data-testid=member-activate")


@ui.page("/members")
async def member_home():
    with _surface(L("我的當值", "My duties"), home=True) as surface:
        from nicegui_app.ui.member_workbench import member_chrome
        utilities = member_chrome(surface)
        async def language():
            await _reload_after_preference_change(toggle_locale)
        if not getattr(surface, '_trial_navigation_enabled', False):
            with utilities:
                _home_action(L("English", "中文"), language, "member-language")
        heading = ui.label(L("我的當值", "My duties")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        try:
            mode = current_page_context().principal.mode
        except PermissionError:
            ui.label(L("登入已失效；請重新驗證。", "Sign-in expired or was revoked; verify again.")).props("role=alert")
            ui.link(L("成員登入", "Member sign-in"), "/auth/member")
            return
        if mode is not AccessMode.MEMBER:
            ui.label(L("此頁需要獨立的成員驗證；管理員與訪客登入不會自動取得成員身份。",
                "This page requires separate member verification. Administrator and guest sign-in do not grant membership."))
            ui.link(L("成員登入", "Member sign-in"), "/auth/member")
            return
        if not getattr(surface, '_trial_navigation_enabled', False):
            with utilities:
                help_label = L("登入協助（另開分頁）", "Sign-in help (opens in a new tab)")
                ui.link(L("登入協助", "Sign-in help"), "/auth/member/help", new_tab=True).classes(
                    "min-h-11").props(f'aria-label="{attr(help_label)}" rel=noopener')
                _home_action(L("登出", "Sign out"), _sign_out, "member-sign-out", outlined=True)
        try:
            portal = get_member_portal()
            status = await run.io_bound(portal.status)
        except PermissionError:
            ui.label(L("登入已失效或成員入口未啟用；請重新驗證。", "Sign-in expired or member access is disabled; verify again.")).props("role=alert")
            return
        if surface.is_deleted:
            return
        pairs = ui.context.client.request.query_params.multi_items()
        queries = [value for key, value in pairs if key == 'publication']
        # An ambiguous or empty link must not quietly open a different week.
        publication = queries[0] if len(queries) == 1 else '' if queries else None
        if status['status'] == 'reader':
            target = '/members/rosters'
            if publication is not None:
                target += '?' + urlencode({'identity': publication})
            ui.run_javascript(f"window.location.replace('{target}')")
            return
        initial = pairs == [('start', '1')]
        if initial and status['status'] == 'active':
            if status.get('head') is True:
                ui.run_javascript("window.location.replace('/members/head')")
                return
            ui.run_javascript("history.replaceState(history.state, '', '/members')")
        if status.get('setupRequired'):
            from nicegui_app.contact import public_operator_contact
            from nicegui_app.ui.handover_contacts import contact_fields
            heading.set_text(L('帳戶尚未啟用', 'Account not yet active'))
            ui.label(L('請聯絡網站負責人核對校內帳戶及任期，再重新登入。',
                'Ask the site operator to check your school sign-in and term, then sign in again.')).props('role=alert')
            operator = public_operator_contact()
            if operator['configured']:
                contact_fields(operator, 'operator')
            return
        if status["status"] != "active":
            appointment = status.get('headAppointment')
            if not status.get('registration') and not appointment:
                _member_home_support(status)
            if status["status"] != "eligible":
                if status.get("loginNeedsVerification"):
                    ui.label(L("舊登入憑據已失效。請登出並重新驗證。若身分提供者仍沿用舊登入，請先退出該登入再試。",
                        "The old sign-in credential has ended. Sign out and verify again. If your identity provider reuses the old login, sign out there first."))
                    ui.link(L("重新驗證", "Verify again"), "/auth/member").classes("min-h-11")
                    return
                if status.get("transferNeedsVerification"):
                    ui.label(L("此登入正在轉移。請登出並取得新的成員驗證；若帳戶或權限已變更，請管理員重新核對。",
                        "This login has a pending transfer. Sign out and obtain fresh member verification; changed accounts or privileges require administrator review."))
                    ui.link(L("重新驗證", "Verify again"), "/auth/member").classes("min-h-11")
                    return
                ui.label(L("請用校內帳戶登入。如仍未能啟用，請聯絡 Head 核對登記資料。",
                    "Sign in with your school account. If you still cannot activate it, ask the Head to check your details."))
                return
            render_member_activation(surface, portal, status, heading, initial=initial, publication=publication)
            return
        from nicegui_app.ui.member_live import MemberLive, notice_arrangements
        try:
            snapshot = await run.io_bound(portal.home_snapshot)
            notice = await notice_arrangements(portal, publication) if publication is not None else None
            if publication is not None:
                after_notice = await run.io_bound(portal.home_revision)
                if after_notice['readVersion'] != snapshot['readVersion']:
                    raise RuntimeError('Member data changed while loading the selected roster.')
        except PermissionError:
            ui.label(L("登入已失效；請重新驗證。", "Sign-in expired or was revoked; verify again.")).props("role=alert")
            _member_home_support(status)
            return
        except Exception:
            ui.label(L("未能載入當值。請重新載入；仍有問題可聯絡 Head。",
                "Duties could not load. Try reloading; contact your Head if the problem continues.")).props("role=alert")
            ui.button(L("重新載入這份更表的當值", "Refresh my duties on this roster") if publication is not None else
                L("重新載入當值", "Reload duties"), on_click=ui.navigate.reload).props("outline data-testid=notice-home-retry")
            _member_home_support(status)
            return
        if surface.is_deleted:
            return
        from nicegui_app.ui import member_initial
        presentation = member_initial.install(surface, snapshot) if publication is None and member_initial.enabled() else {}
        navigation = bool(getattr(surface, '_trial_navigation_enabled', False))
        MemberLive(portal, snapshot, notice_publication=publication, notice=notice,
                   shell_navigation=navigation, **presentation).classes("w-full")
        if not navigation:
            _member_home_support(status)
        elif status.get('publishedRosterReader'):
            guarded_navigation_link(ui.link(L('查看已發布更表', 'View published rosters'),
                '/members/rosters').props('data-testid=reader-entry'))



@ui.page("/members/reading")
async def member_reading():
    """Optional local reading, without borrowing operator-page permissions."""
    with _surface(L("經文閱讀（選讀）", "Optional scripture reading")):
        try:
            reading_status = await run.io_bound(get_member_portal().status)
            if reading_status.get('status') != 'active':
                raise PermissionError('An activated Member account is required for local reading.')
        except PermissionError:
            ui.label(L("請重新驗證登入。", "Verify your sign-in again.")).props("role=alert")
            return
        from nicegui_app.ui.devotional import render_devotional_reading
        render_devotional_reading(return_to="/members", return_label=L("返回我的當值", "Back to my duties"))


def _policy_receipt_matches(result, attempt):
    return (type(result) is dict and result.get('commandId') == attempt['kwargs']['command_id']
        and receipt_backup_valid(result)
        and type(result.get('replayed')) is bool and type(result.get('revision')) is int
        and result['revision'] == attempt['kwargs']['expected_revision'] + 1
        and result.get('affects') == 'new_submissions_only')


@ui.page("/members/head")
async def head_settings(publication: str = ''):
    from nicegui_app.ui.head_workbench import (
        HeadDesk, keep_recovery_visible, full_workspace_destination, needs_visible_recovery,
    )
    with _surface(L("Head 工作台", "Head workbench"), home=True) as protected:
        desk = HeadDesk(protected)
        contact_editor = [None]
        def dispose_contact():
            if contact_editor[0] is not None:
                contact_editor[0].dispose()
        with desk.status:
            receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=member-policy-status")
            mutation = MemberMutation(protected, receipt, describe=lambda value: L(
                f"已儲存政策 v{value['revision']}", f"Policy v{value['revision']} saved"),
                test_id="member-policy", concise=True, validator=_policy_receipt_matches, on_terminal=dispose_contact)
        from nicegui_app.ui.trial_navigation import register_page_leave_guard, confirm_native_page_leave
        def recovery_pending():
            return (not mutation.alive() or needs_visible_recovery(mutation, contact_editor[0])
                or any(needs_visible_recovery(child) for child in mutation.children))
        async def can_leave():
            if recovery_pending():
                mutation.note(L('請先核對目前操作及復原結果，再離開此頁。',
                    'Reconcile the current operation and recovery before leaving.'))
                return False
            if not await confirm_native_page_leave():
                return False
            return not recovery_pending()
        register_page_leave_guard(can_leave)
        try:
            portal = get_member_portal()
            snapshot = await run.io_bound(portal.head_policy)
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            mutation.note(L("未能讀取協作設定；請重新載入。", "Collaboration settings could not load; reload the page."))
            return
        if not mutation.alive():
            return
        requested = ui.context.client.request.query_params
        def workspace_destination():
            return full_workspace_destination(draft=requested.get('draft', ''), week=requested.get('week', ''))
        if requested.get('task') == 'prepare':
            try:
                destination = workspace_destination()
            except ValueError:
                mutation.note(L('草稿或週次連結無效；請從完整排表工作區重新選擇。',
                    'The draft or week link is invalid; select it in the full roster workspace.'))
                desk.actions(None, None, mutation)
            else:
                # This fresh, authorized page has mounted no mutation form.
                # Existing pages still use their leave guard before navigating.
                from nicegui_app.ui.navigation import navigate_to
                navigate_to(destination)
            return
        registration_view = None
        if desk.task == 'published':
            from nicegui_app.ui.head_registration import panel as registration_panel
            with desk.main:
                with ui.column().classes('w-full').props('data-testid=head-published-workflow') as registration_view:
                    await registration_panel(portal, mutation, workbench=True, initial_identity=publication)
            if not mutation.alive():
                return
        desk.actions(None, registration_view, mutation, workspace_destination=workspace_destination)
        if desk.task == 'overview':
            await desk.review_queue(portal, mutation)
        if desk.task != 'settings':
            return
        try:
            grants = await run.io_bound(portal.help_context)
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            mutation.note(L('未能核對目前工作範圍，請重新載入。', 'Could not verify the working scope. Reload the page.'))
            return
        if not mutation.alive():
            return
        original = CollaborationPolicy(**snapshot["policy"])
        with protected:
            settings = ui.column().classes('head-desk-settings w-full gap-4').props('data-testid=head-desk-settings')
        desk.bind_settings(settings, lambda: contact_editor[0])
        with settings:
            if not grants['teamHead']:
                year = grants.get('studyWorkYear')
                if year is None:
                    mutation.deny()
                    return
                desk.year.set_text(f'{year}–{year+1}')
                ui.label(L('供風紀查詢及更正資料的聯絡方式，由在任 Head 設定。',
                    'The serving Head sets the contact details members use for questions and corrections.'))
            else:
                with ui.column().classes('head-desk-contact-section').props('data-testid=head-contact-section'):
                    from nicegui_app.ui.member_profile_settings import SettingEditor
                    from roster_core.member_profile_settings import CONTACT_OPERATION
                    contact_service = portal.profile_settings()
                    try:
                        contact_snapshot = await run.io_bound(contact_service.contact_snapshot)
                    except PermissionError:
                        mutation.deny()
                        return
                    except Exception:
                        if not mutation.alive():
                            return
                        ui.label(L('聯絡設定未能核對。', 'Contact settings could not be checked.')).props('role=alert')
                    else:
                        if not mutation.alive():
                            return
                        desk.year.set_text(f'{contact_snapshot["scope"]["yearStart"]}–{contact_snapshot["scope"]["yearStart"]+1}')
                        contact_editor[0] = SettingEditor(contact_service, CONTACT_OPERATION, contact_snapshot, owner=mutation)
            policy_section = ui.expansion(L('調更、補當值及通知設定', 'Duty changes, return cover and notices')).classes('head-desk-policy').props('data-testid=head-policy-section')
            keep_recovery_visible(policy_section, mutation)
            with policy_section:
                version = [snapshot["revision"]]
                def policy_version():
                    return L(f"目前政策 v{version[0]}", f"Current policy v{version[0]}")
                with ui.row().classes("w-full items-center justify-between gap-1") as current_row:
                    current_policy = ui.label(policy_version()).props("data-testid=member-policy-current")
                views = ui.toggle({
                    'rules': L('調更', 'Rules'), 'time': L('時限', 'Time'),
                    'cover': L('補當值', 'Cover'), 'notices': L('通知', 'Notices')
                }, value='rules').classes('head-policy-views').props(
                    'flat unelevated no-caps role=group data-testid=member-policy-view aria-label="'
                    + L('設定類別', 'Settings category') + '"')
                groups = {}
                for kind in ('rules', 'time', 'cover'):
                    groups[kind] = ui.element('div').classes('head-desk-policy-fields').bind_visibility_from(
                        views, 'value', value=kind)
                fields = {}
                fields["self_service_version"] = ui.select({1: L("自訂審核與生效方式", "Choose review and application settings"), 2: L("雙方同意後自動生效", "Apply after both agree")},
                    value=original.self_service_version, label=L("新申請的處理方式", "Processing for new requests")).classes("w-full").props("data-testid=member-policy-self_service_version")
                automatic_hint = ui.label(L("雙方同意後，系統會核對安排。最遲須在首項受影響的當值開始前 30 分鐘完成。",
                    "The system checks the arrangement after both members agree. Finish at least 30 minutes before the earliest affected duty."))
                options = (
                    ("general_review", "一般審核", "General review", {"HEAD_REQUIRED": L("Head 審核", "Head review"), "NO_MANUAL_REVIEW": L("依政策免人手審核", "No manual review")}),
                    ("application_mode", "套用方式", "Application", {"IMMEDIATE": L("立即套用", "Immediate"), "AWAITING_PUBLICATION": L("待發布", "Awaiting publication")}),
                    ("waiver_review", "豁免補當值審核", "Waiver review", {"HEAD_REQUIRED": L("Head 必須審核", "Head required"), "FOLLOW_GENERAL_REVIEW": L("跟隨一般政策", "General policy")}),
                    ("near_start", "臨近開始", "Near start", {"EMERGENCY_HEAD_REVIEW": L("緊急 Head 審核", "Emergency Head review"), "FOLLOW_GENERAL_REVIEW": L("跟隨一般政策", "General policy")}),
                    ("pending_boundary", "待處理申請跨時間界線", "Pending request boundary", {"RECHECK_AND_ROUTE": L("重核並轉審核路徑", "Recheck routing"), "STOP_FOR_RECONFIRMATION": L("停止並重新確認", "Reconfirm")}),
                    ("exchange_scope", "成員互調範圍", "Member swap scope", {"REGULAR_SAME_WEEK": L("同一份常規週表", "Same regular roster")}),
                    ("return_consent", "如何同意補當值", "How return cover is agreed", {"AGREED_BOUNDS": L("先同意可接受的安排範圍", "Agree acceptable arrangements"), "EXACT_CONFIRMATION": L("確認指定的補當值安排", "Confirm the exact duty"), "BOUNDS_AND_EXACT": L("同意範圍，再確認指定安排", "Agree scope and confirm the duty")}),
                    ("return_scope", "可補當值的範圍", "Return scope", {"EXPLICIT_PER_REQUEST": L("每份申請明確約定", "Explicit per request")}),
                )
                for key, zh, en, choices in options:
                    fields[key] = ui.select({"": L("尚未設定", "Not configured"), **choices}, label=L(zh, en),
                        value=getattr(original, key) or "").classes("w-full").props(f"data-testid=member-policy-{key}")
                zone = fields["timezone"] = ui.input(
                    L("學校時區", "School time zone"), value=original.timezone or "",
                    placeholder=L("尚未設定", "Not set"),
                ).classes("w-full head-policy-zone").props("data-testid=member-policy-timezone")

                def fill_hong_kong():
                    if zone.enabled and not zone.value:
                        zone.set_value("Asia/Hong_Kong")
                        zone.run_method("focus")

                with zone.add_slot("append"):
                    ui.button(L("填入香港時區", "Use Hong Kong"), on_click=fill_hong_kong).props(
                        "flat no-caps data-testid=member-policy-hong-kong"
                    ).bind_visibility_from(zone, "value", backward=lambda value: not value).bind_enabled_from(zone)
                fields["reply_timeout_enabled"] = ui.select({"": L("尚未設定", "Not configured"), "off": L("停用", "Disabled"), "on": L("啟用", "Enabled")},
                    value="" if original.reply_timeout_enabled is None else "on" if original.reply_timeout_enabled else "off",
                    label=L("回覆期限", "Reply timeout")).classes("w-full")
                for key, zh, en in (("reply_timeout_seconds", "回覆期限（秒）", "Reply timeout (seconds)"),
                        ("ordinary_cutoff_minutes", "一般截止（當值前分鐘數）", "Ordinary cutoff: minutes before start"),
                        ("final_cutoff_minutes", "最終截止（當值前分鐘數）", "Final cutoff: minutes before start")):
                    fields[key] = ui.number(L(zh, en), value=getattr(original, key), min=0, precision=0).classes("w-full")
                def timeout_changed():
                    if mutation.alive():
                        fields["reply_timeout_seconds"].set_enabled(fields["reply_timeout_enabled"].value == "on" and not mutation.busy and not mutation.pending_backup())
                fields["reply_timeout_enabled"].on_value_change(lambda _: timeout_changed())
                timeout_changed()
                collaboration_fields = tuple(fields.items())
                from roster_core.collaboration_policy import MAX_DUTY_REMINDER_MINUTES, MAX_ROSTER_NOTICE_TEXT
                from nicegui_app.ui.person_notice import ROSTER_NOTICE_LABELS
                template_fields = {}
                stored_messages = {kind: (zh, en) for kind, zh, en in original.roster_notice_templates}
                with ui.column().classes('w-full gap-3').bind_visibility_from(views, 'value', value='notices'):
                    ui.label(L('常規更表通知', 'Regular roster notifications')).classes('font-semibold')
                    fields['roster_announcement_audience'] = ui.select(
                        {'team': L('全隊', 'Whole team'), 'assigned': L('有當值安排的人', 'Assigned members')},
                        value=original.roster_announcement_audience,
                        label=L('發布及重新發布時通知', 'Notify on publication and republication')
                    ).classes('w-full').props('outlined data-testid=member-policy-notice-audience')
                    fields['roster_notify_non_assignment_revisions'] = ui.select(
                        {'on': L('通知全隊', 'Notify the whole team'), 'off': L('略過全隊提示', 'Skip the team announcement')},
                        value='on' if original.roster_notify_non_assignment_revisions else 'off',
                        label=L('修訂沒有影響已編排人員時', 'When a revision affects no assigned members')
                    ).classes('w-full').props('outlined data-testid=member-policy-notice-unassigned')
                    fields['duty_reminder_lead_minutes'] = ui.number(
                        L('當值前提醒（分鐘）', 'Duty reminder lead time (minutes)'),
                        value=original.duty_reminder_lead_minutes, min=0, max=MAX_DUTY_REMINDER_MINUTES, precision=0,
                    ).classes('w-full').props('outlined data-testid=member-policy-duty-reminder')
                    ui.label(L('0 為停用。風紀開啟或更新通知時，可查看即將開始的當值。',
                               'Enter 0 to turn this off. Members see upcoming duties when they open or refresh notifications.')).classes('text-sm')
                    ui.label(L('更表通知文字', 'Roster notice text')).classes('font-semibold')
                    notice_type = ui.select({kind: L(*labels) for kind, labels in ROSTER_NOTICE_LABELS.items()},
                        value='roster_published', label=L('通知類別', 'Notice type')).classes('w-full').props(
                            'outlined data-testid=member-policy-notice-type')
                    ui.label(L('文字會加在對應類別的新站內通知。兩欄留空即可使用原有通知。',
                               'Text appears in new in-app notices of this type. Leave both fields blank to use the standard notice.')).classes('text-sm')
                    with ui.tab_panels(value='roster_published', animated=False, keep_alive=True).bind_value_from(
                            notice_type, 'value').classes('w-full bg-transparent'):
                        for kind in ROSTER_NOTICE_LABELS:
                            zh, en = stored_messages.get(kind, ('', ''))
                            with ui.tab_panel(kind).classes('p-0'):
                                template_fields[kind] = (
                                    ui.textarea(L('繁體中文', 'Traditional Chinese'), value=zh).classes('w-full').props(
                                        f'outlined autogrow rows=2 maxlength={MAX_ROSTER_NOTICE_TEXT} data-testid=member-policy-notice-zh'),
                                    ui.textarea(L('英文', 'English'), value=en).classes('w-full').props(
                                        f'outlined autogrow rows=2 maxlength={MAX_ROSTER_NOTICE_TEXT} data-testid=member-policy-notice-en'),
                                )
                template_controls = (notice_type, *(field for pair in template_fields.values() for field in pair))
                preview = ui.column().classes("w-full gap-2").props("role=status data-testid=member-policy-preview")
                pending = [None]
                saving = False
                reading = False

                def policy_value_label(key, value):
                    if value is None:
                        return L("尚未設定", "Not configured")
                    if key in ('reply_timeout_enabled', 'roster_notify_non_assignment_revisions'):
                        value = "on" if value else "off"
                    options = getattr(fields[key], "options", None)
                    return str(options.get(value, value) if isinstance(options, dict) else value)

                async def refresh_policy(*, after_save=False):
                    nonlocal original, reading
                    if not mutation.alive() or mutation.unresolved() or reading:
                        return
                    reading = True
                    try:
                        fresh = await run.io_bound(portal.head_policy)
                        if not mutation.alive() or mutation.unresolved():
                            return
                        prior = mutation.settled_receipt
                        if type(fresh['revision']) is not int or prior and fresh['revision'] < prior['revision']:
                            raise ValueError('Current policy is older than the committed receipt')
                        current = CollaborationPolicy(**fresh['policy'])
                        # An edit clears the review even if a retry of the earlier save is still outstanding.
                        review_unchanged = pending[0] is not None
                        original, version[0], pending[0] = current, fresh['revision'], None
                        current_policy.set_text(policy_version())
                        preview.clear()
                        if after_save and review_unchanged and prior and prior['revision'] == fresh['revision']:
                            use_current()
                        else:
                            edited()
                        mutation.projection_loaded()
                        if prior and fresh['revision'] > prior['revision']:
                            mutation.note(L("另有較新政策。已保留欄位內容，請重新核對差異。",
                                            "A newer policy is in use. Your entries are retained. Review the differences."))
                        elif after_save and button.visible:
                            mutation.note(L("其後的修改尚未儲存。", "Later changes are still unsaved."))
                        elif not after_save:
                            mutation.note(L("已核對目前政策，欄位內容保留。", "Current policy checked. Your entries are retained."))
                    except PermissionError:
                        mutation.deny()
                    except Exception:
                        mutation.note(L("目前政策未能核對；請重新核對後才開始另一指令。", "Current policy could not be checked; refresh before another command."))
                    finally:
                        reading = False
                        mutation.controls((button,), submit=(button,))

                def draft_policy(*, reveal):
                    values = {key: field.value or None for key, field in fields.items()}
                    values["reply_timeout_enabled"] = {"": None, "on": True, "off": False}[fields["reply_timeout_enabled"].value]
                    values['roster_notify_non_assignment_revisions'] = fields['roster_notify_non_assignment_revisions'].value == 'on'
                    for key in ("reply_timeout_seconds", "ordinary_cutoff_minutes", "final_cutoff_minutes", "duty_reminder_lead_minutes"):
                        value = fields[key].value
                        if value is not None and (not float(value).is_integer() or value < 0):
                            raise ValueError("invalid duration")
                        values[key] = None if value is None else int(value)
                    values['duty_reminder_lead_minutes'] = values['duty_reminder_lead_minutes'] or 0
                    if values['duty_reminder_lead_minutes'] and values['timezone'] is None:
                        if reveal:
                            views.set_value('time')
                            receipt.set_text(L('請先填寫學校時區，再啟用當值提醒。',
                                            'Set the school time zone before enabling duty reminders.'))
                            fields['timezone'].run_method('focus')
                        return
                    if values["reply_timeout_enabled"] is not True:
                        values["reply_timeout_seconds"] = None
                    selected_version = fields["self_service_version"].value
                    if type(selected_version) is not int or selected_version not in {1, 2}:
                        raise ValueError("Unknown self-service policy version")
                    values["self_service_version"] = 1
                    messages = []
                    for kind, (chinese, english) in template_fields.items():
                        zh, en = (chinese.value or '').strip(), (english.value or '').strip()
                        if bool(zh) != bool(en):
                            if reveal:
                                views.set_value('notices')
                                notice_type.set_value(kind)
                                receipt.set_text(L('請填齊繁體中文和英文通知文字，或將兩欄留空。',
                                                'Enter both Traditional Chinese and English notice text, or leave both fields blank.'))
                            return
                        if zh:
                            messages.append((kind, zh, en))
                    values["roster_notice_templates"] = tuple(messages)
                    policy = replace(original, **values)
                    if selected_version == 2:
                        from roster_core.collaboration_policy import v10_self_service
                        policy = v10_self_service(policy)
                    return policy

                def display_changes(policy, *, reviewing=False):
                    preview.clear()
                    with preview:
                        ui.label(L("核對變更（尚未儲存）", "Review changes (not saved)") if reviewing
                                 else L("尚未儲存", "Unsaved changes")).classes("font-semibold")
                        for key in fields:
                            before, after = getattr(original, key), getattr(policy, key)
                            if before != after:
                                with ui.element('div').classes('head-policy-change'):
                                    ui.label(fields[key].label)
                                    ui.label(f"{policy_value_label(key, before)} → {policy_value_label(key, after)}")
                        before_text = {kind: (zh, en) for kind, zh, en in original.roster_notice_templates}
                        after_text = {kind: (zh, en) for kind, zh, en in policy.roster_notice_templates}
                        for kind, labels in ROSTER_NOTICE_LABELS.items():
                            if before_text.get(kind) == after_text.get(kind):
                                continue
                            ui.label(L(*labels)).classes('font-semibold')
                            if not reviewing:
                                continue
                            if kind in after_text:
                                for body in after_text[kind]:
                                    ui.label(body).classes('w-full whitespace-pre-line break-words').props(
                                        'data-testid=member-policy-notice-preview')
                            else:
                                ui.label(L('使用原有通知文字', 'Use the standard notice text'))

                def edited():
                    if restoring or not mutation.alive():
                        return
                    pending[0] = None
                    if not mutation.blocked():
                        receipt.set_text("")
                    button.set_text(L("核對修改", "Review changes"))
                    try:
                        policy = draft_policy(reveal=False)
                    except (ValueError, TypeError):
                        policy = None
                    button.set_visibility(policy != original)
                    undo.set_visibility(policy != original)
                    if policy is None:
                        preview.clear()
                        with preview:
                            ui.label(L("尚未儲存", "Unsaved changes")).classes("font-semibold")
                    elif policy == original:
                        preview.clear()
                    else:
                        display_changes(policy)

                def use_current():
                    nonlocal restoring
                    if not mutation.alive() or mutation.unresolved():
                        return
                    restoring = True
                    try:
                        for key, field in fields.items():
                            value = getattr(original, key)
                            if key in ("reply_timeout_enabled", "roster_notify_non_assignment_revisions"):
                                value = "" if value is None else "on" if value else "off"
                            elif value is None and (key == "timezone" or isinstance(field, ui.select)):
                                value = ""
                            field.set_value(value)
                        messages = {kind: (zh, en) for kind, zh, en in original.roster_notice_templates}
                        for kind, (chinese, english) in template_fields.items():
                            zh, en = messages.get(kind, ("", ""))
                            chinese.set_value(zh)
                            english.set_value(en)
                    finally:
                        restoring = False
                    edited()

                async def save():
                    nonlocal saving
                    if saving or reading or mutation.blocked():
                        return
                    saving = True
                    for control in (*fields.values(), *template_controls, button, undo):
                        control.disable()
                    try:
                        policy = draft_policy(reveal=True)
                        if policy is None:
                            return
                        if policy == original:
                            edited()
                            return
                        if pending[0] is None or pending[0][0] != policy or pending[0][1] != version[0]:
                            pending[0] = (policy, version[0], f"member-policy:{uuid4().hex}")
                            display_changes(policy, reviewing=True)
                            if original.timezone != policy.timezone:
                                receipt.set_text(L("儲存後會立即按新時區判斷今天是哪一天及誰在任。請核對時區。",
                                                "The new time zone takes effect immediately. Check which memberships are active today."))
                            else:
                                receipt.set_text(L("請核對變更。新設定由下一份申請或通知開始生效。",
                                                "Review the changes. New settings apply to future requests or notices."))
                            button.set_text(L("確認儲存設定", "Confirm and save settings"))
                            return
                        captured_policy, captured_revision, command = pending[0]
                        async def presented(_result):
                            await refresh_policy(after_save=True)
                            if mutation.alive() and mutation.attempt is None:
                                button.enable()
                        await mutation.submit(portal.save_head_policy, (captured_policy,),
                            dict(expected_revision=captured_revision, command_id=command), expected={},
                            after=presented, result_path=None)
                    except PermissionError:
                        mutation.deny()
                    except ValueError:
                        receipt.set_text(L("請核對時區、期限及雙語通知文字，然後再試。", "Check the timezone, cutoffs and bilingual notice text, then try again."))
                    except Exception:
                        mutation.note(L("未能核對政策；輸入仍保留。", "The policy could not be reviewed; input retained."))
                    finally:
                        saving = False
                        mutation.controls((*fields.values(), *template_controls, button, undo), submit=(button,))
                        timeout_changed()
                restoring = False
                with ui.row().classes("w-full items-center gap-2"):
                    button = ui.button(L("核對修改", "Review changes"), on_click=save).props("data-testid=member-policy-save")
                    undo = ui.button(L("還原變更", "Undo changes"), on_click=use_current).props("flat data-testid=member-policy-undo")
                    undo.set_visibility(False)
                    button.set_visibility(False)
                with current_row:
                    ui.button(L("重新讀取", "Refresh"), on_click=refresh_policy).props("flat data-testid=member-policy-refresh")

                def show_custom_fields():
                    automatic = fields['self_service_version'].value == 2
                    automatic_hint.set_visibility(automatic)
                    for key in ('general_review', 'application_mode', 'near_start', 'pending_boundary', 'exchange_scope', 'final_cutoff_minutes'):
                        fields[key].set_visibility(not automatic)

                fields['self_service_version'].on_value_change(show_custom_fields)
                show_custom_fields()
                for control in (*fields.values(), *(field for pair in template_fields.values() for field in pair)):
                    control.on_value_change(edited)

                for key, field in collaboration_fields:
                    if key in ('waiver_review', 'return_consent', 'return_scope'):
                        group = 'cover'
                    elif key in ('timezone', 'reply_timeout_enabled', 'reply_timeout_seconds',
                                 'ordinary_cutoff_minutes', 'final_cutoff_minutes'):
                        group = 'time'
                    else:
                        group = 'rules'
                    field.move(groups[group])
                automatic_hint.classes('head-desk-settings-note').move(groups['rules'])
                with groups['rules']:
                    ui.link(L("為個別待審申請改用新規則", "Apply new rules to selected pending requests"), "/members/head/policy-migration").classes("min-h-11").props("data-testid=head-policy-migration")
                with groups['cover']:
                    ui.label(L('補當值時段結束後，系統按已發布更表記為完成。如有例外，請由 Head 記錄。實際出席須另行核對。',
                               'Return cover is marked complete after the published duty ends. The Head records exceptions. Check attendance separately.'
                               )).classes('head-desk-settings-note')
            desk.status.move(settings)
