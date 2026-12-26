"""Page-owned registration of offline-reported agreements on a current roster."""
from copy import deepcopy
from uuid import uuid4
from nicegui import app,run,ui
from roster_core.command_backup_policy import receipt_backup_valid
from roster_policy.configurable import ScheduleMode, row_for_seat
from nicegui_app.ui.backup_presentation import backup_label
from nicegui_app.ui.member_surface import L
from nicegui_app.services.dated_document import service_display_fields
from nicegui_app.services.roster_presentation import draft_post_title
from roster_core.publication import PublicationError
from roster_core.schedule_draft import draft_kind
from nicegui_app.ui.member_exchange_workbench import duty_change, duty_context
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.roster_workspace import RosterWorkspace,workspace_model,valid_action,candidate_details,published_open_seat_actions,published_started_seats
from nicegui_app.ui.head_open_seat import open_published_seat_dialog, opening_unsettled
from nicegui_app.ui.person_labels import class_detail, person_label
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.services.publication_transfer import RegistrationClosed, registration_seat, registration_swap_choices


def publication_choice(row):
    from nicegui_app.ui.roster_tasks import mode_labels
    first = date_range_text(row['week'], row['week'])
    if row['kind'] == 'weekly':
        return f"{mode_labels()['weekly']} · {first}"
    total = row['dayCount']
    name = row['title'] or mode_labels()[row['kind']]
    # The roster can skip days. Show the exact dates after selection.
    period = first if total == 1 else L(f'{first}起，共 {total} 日', f'From {first}, {total} days')
    return f'{name} · {period}'


def registration_duty(plan, key):
    row = row_for_seat(plan.schedule, key)
    fields = service_display_fields(plan, key)
    if "postLabel" not in fields:
        fields["postLabel"] = draft_post_title(row, weekly=draft_kind(plan) == "weekly")
    return dict(date=key.duty_date, post=key.business, **fields, room=row.room,
                seatIndex=key.seat_index, serviceStart=row.service.start, serviceEnd=row.service.end)


def registration_person_label(person, detail=None):
    return person_label(person.name, class_detail(person.class_name, getattr(person, "form", None)) if detail is None else detail)


def receipt_matches(result,attempt):
    import re
    review=attempt['args'][0]
    return (type(result) is dict and result.get('commandId')==attempt['kwargs']['command_id']
        and result.get('scheduleId')==review['identity'] and type(result.get('version')) is int
        and result['version']==review['version']+1 and type(result.get('replayed')) is bool
        and type(result.get('documentDigest')) is str and re.fullmatch('[0-9a-f]{64}',result['documentDigest']) is not None
        and receipt_backup_valid(result))


def registration_controls(*, publication, source, choice, reviewed, busy, blocked,
        unresolved, week, needs_reload):
    """Presentation readiness only; command authority remains with the existing owner."""
    ready=not busy and not blocked and not needs_reload and publication and source and choice
    if unresolved:hint='unknown'
    elif busy:hint='processing'
    elif needs_reload:hint='reload'
    elif blocked:hint='result'
    elif not week or not publication:hint='load'
    elif not source:hint='duty'
    elif not choice:hint='choice'
    elif reviewed:hint='record'
    else:hint='preview'
    # Explicit reload must remain available after a committed result/read failure.
    return dict(load=bool(week and not busy and not unresolved),
        preview=bool(ready),save=bool(ready and reviewed),hint=hint)


def registration_swap_pair(publication, source_key, target_key):
    """Select two current occupied, unlocked duties for a drag preview only."""
    cells = {cell.key.value: cell for cell in publication.plan.cells}
    source, target = cells.get(source_key), cells.get(target_key)
    if (source is None or target is None or source.key == target.key
            or source.state != 'assigned' or target.state != 'assigned'
            or not source.prefect_id or not target.prefect_id
            or source.prefect_id == target.prefect_id
            or source.key in publication.plan.locks or target.key in publication.plan.locks):
        return None
    return source, target


class RegistrationMutation(MemberMutation):
    """Refresh only this panel's presentation after the existing original retry."""
    def unresolved(self):
        return super().unresolved() or opening_unsettled(self.receipt)

    async def retry_original(self):
        try:
            await super().retry_original()
        finally:
            if self.alive():self.controls_changed()


async def panel(portal,parent, *, workbench=False, initial_identity=''):
    from nicegui_app.ui.page_routes.members import _head_roster_receipt
    drag_swap = bool(workbench and getattr(app.state, 'service_weave_owner_trial', None))
    container = (ui.column() if workbench else ui.expansion(L('登記已議定代崗／互調','Record agreed coverage / swap'), value=True))
    with container.classes('w-full').props('data-testid=head-registration'):
        root=ui.column().classes('w-full head-desk-publication' if workbench else 'w-full')
        with root:
            # Original-action recovery belongs next to the result, above the roster.
            with ui.column().classes('w-full gap-2') as outcome:
                status=ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=head-registration-status')
            workspace_owner = portal.roster_workspace()
            mutation=RegistrationMutation(root,status,parent=parent,test_id='head-registration',concise=True,
                validator=receipt_matches,describe=lambda r:L('已登記；網站安排已更新。','Recorded; the website roster is updated.'),
                describe_details=lambda r: L(f"已發布更表 v{r['version']}", f"Published roster v{r['version']}") + '\n'
                    + backup_label(r, L('備份已核對', 'Backup verified'), L('備份待修復', 'Backup repair pending')))
            state=dict(page=1,retry_page=1,publication=None,source=None,review=None,epoch=0,generation=0,
                listing=False,reading=False,reviewing=False,saving=False,needs_reload=False,backup_pending=False,comparison_receipt=None)
            def show_comparison(identity, version, dates):
                from nicegui_app.ui.date_display import date_selection_text
                state['comparison_receipt'] = dict(scheduleId=identity, version=version)
                receipt_period.set_text(date_selection_text(dates, include_weekdays=False))
                receipt_comparison.set_text(L('比較', 'Compare') + f" v{version-1} → v{version}")
                comparison_row.set_visibility(True)

            async def compare_receipt():
                value=state['comparison_receipt']
                if value is None:return
                from nicegui_app.ui.head_publication_comparison import open_head_comparison
                await open_head_comparison(portal,value['scheduleId'],mutation,
                    before_version=value['version']-1,after_version=value['version'],return_focus_id=receipt_comparison.id)
            with outcome, ui.row().classes('w-full items-center justify-between gap-1') as comparison_row:
                receipt_period = ui.label().classes('text-sm')
                receipt_comparison=ui.button(on_click=compare_receipt).props(
                    'flat data-testid=head-registration-receipt-compare')
            comparison_row.set_visibility(False)
            with mutation.details:
                ui.label(L('先前下載的檔案保留原版本。',
                    'Previously downloaded files keep their original version.')).props(
                        'data-testid=head-registration-copy-notice')
            requested_identity = [initial_identity]
            if workbench:ui.label(L('已發布更表', 'Published duty roster')).classes('head-desk-publication-heading').props('role=heading aria-level=2')
            if drag_swap:
                drag_hint=ui.label(L('選擇當值，再選另一項標示的當值以預覽互調。在總覽也可拖曳姓名旁的把手。',
                    'Choose a duty and a marked second duty to preview a swap. In the overview you can also drag the handle beside a name.')).classes('text-sm').props('data-testid=head-registration-drag-hint')
            picker=ui.element('div').classes('head-desk-week-picker') if workbench else root
            with picker:
                chooser=ui.select({},label=L('選擇更表','Select roster')).props('data-testid=head-registration-week').classes('w-full')
                load_button=ui.button(L('重新載入','Reload'),on_click=lambda:load_week()).props('outline data-testid=head-registration-load')
            refresh_status=ui.label().props('role=status aria-live=polite data-testid=head-registration-refresh-status')
            def refresh_notice(text=''):
                refresh_status.set_text(text)
                refresh_status.set_visibility(bool(text))
            refresh_notice()
            index_status=ui.label().props('role=status aria-live=polite data-testid=head-registration-index-status')
            pager=ui.row().classes('head-desk-week-pages')
            retry_index=ui.button(L('重新核對更表清單','Recheck published roster list'),
                on_click=lambda:load_index(state['retry_page'])).props('flat')
            retry_index.set_visibility(False)
            canvas=ui.column().classes('w-full')
            editor = ui.expansion(L('登記已議定調更', 'Record an agreed change')).classes('w-full').props('data-testid=head-registration-editor') if workbench else root
            with editor:
                selected=ui.label().classes('whitespace-pre-line').props('data-testid=head-registration-selected')
                with ui.column().classes('w-full gap-3').props('data-testid=head-registration-choices') as choice_fields:
                    mode=ui.radio({'coverage':L('單向代崗','One-way coverage'),'swap':L('同表互調','Swap within this roster')},value='coverage').props('data-testid=head-registration-kind')
                    person=ReferenceSearchSelect({},label=L('代崗成員','Replacement member')).props('data-testid=head-registration-person :transition-duration=0').classes('w-full')
                    target=ReferenceSearchSelect({},reference=None,label=L('互調的另一項當值','Duty to swap with')).props('data-testid=head-registration-target :transition-duration=0').classes('w-full')
                review_box=ui.column().classes('w-full').props(
                    'data-testid=head-registration-review role=region tabindex=-1 aria-label="'+L('已議定安排預覽','Agreed change preview')+'"')
                guidance=ui.label().classes('text-sm').props('role=status aria-live=polite tabindex=-1 data-testid=head-registration-guidance')

            def panel_busy():
                return (state['listing'] or state['reading'] or state['reviewing'] or state['saving']
                        or opening_unsettled(status))

            def choice_hint():
                if mode.value == 'coverage':
                    return (L('選擇代崗成員，再預覽。','Choose a replacement, then preview.') if person.options
                            else L('目前沒有人可代崗。', 'No one is available to cover this duty.'))
                if target.options:
                    return L('選擇另一項當值，再預覽。','Choose the second duty, then preview.')
                if state.get('source_paused'):
                    return (L('已暫停編更，可選「單向代崗」。',
                              'Scheduling is paused for this prefect. Choose one-way coverage to arrange cover.')
                            if person.options else L('這位風紀已暫停編更，目前沒有人可代崗。',
                                                     'Scheduling is paused for this prefect. No cover is available.'))
                return L('目前沒有可互調的當值。', 'No other duties are available to swap.')

            def update_controls():
                if not mutation.alive():return
                busy=mutation.busy or panel_busy()
                browsing=not busy and not mutation.navigation_locked()
                chooser.set_enabled(browsing)
                retry_index.set_enabled(browsing)
                if browsing:
                    pager.props(remove='inert')
                else:
                    pager.props('inert')
                if opening_unsettled(status):
                    mutation.refresh_details()
                comparison_row.set_visibility(state['comparison_receipt'] is not None and not mutation.unresolved())
                receipt_comparison.set_enabled(not busy and not mutation.unresolved())
                controls=registration_controls(publication=state['publication'] is not None,
                    source=state['source'] is not None,
                    choice=bool(person.value if mode.value=='coverage' else target.value),
                    reviewed=state['review'] is not None,busy=busy,blocked=mutation.blocked(),
                    unresolved=mutation.unresolved(),week=bool(chooser.value),needs_reload=state['needs_reload'])
                for name,button in (('load',load_button),('preview',preview_button),('save',save_button)):
                    if not button.is_deleted:
                        button.set_enabled(controls[name])
                        button.props('aria-busy='+str(bool(busy)).lower())
                current = state['publication']
                last = state['comparison_receipt']
                awaiting_version = bool(last and current and last['scheduleId'] == current.identity.value
                                        and current.version < last['version'])
                visible = not awaiting_version and not opening_unsettled(status)
                canvas.set_visibility(visible)
                if workbench:
                    available = visible and current is not None and not state['backup_pending'] and state.get('can_register', False)
                    editor.set_visibility(available)
                    if drag_swap:drag_hint.set_visibility(available)
                reviewed = state['review'] is not None
                preview_button.set_visibility(not reviewed)
                save_button.set_visibility(reviewed)
                selected.set_visibility(not reviewed)
                choice_fields.set_visibility(not reviewed)
                if reviewed:
                    save_button.set_text(L('確認互調並發布','Confirm swap and publish') if state['review']['kind']=='swap'
                        else L('確認代崗並發布','Confirm cover and publish'))
                for button in (modify_preview_button, cancel_preview_button):
                    button.set_visibility(reviewed)
                    button.set_enabled(not busy and not mutation.blocked() and not state['needs_reload'])
                text={
                    'unknown':L('結果尚未確定，請使用原操作復原。','Outcome unknown. Use original-action recovery.'),
                    'processing':L('正在處理，請稍候。','Processing; please wait.'),
                    'reload':L('請重新載入更表後繼續。','Reload the roster before continuing.'),
                    'result':L('請先處理上方結果，再繼續。','Resolve the result above before continuing.'),
                    'load':L('先載入已發布更表。','Load a published roster first.'),
                    'duty':L('先在更表選擇當值。','Choose a duty in the roster first.'),
                    'choice':choice_hint(),
                    'preview':'',
                    'record':'',
                }[controls['hint']]
                if not guidance.is_deleted and guidance.text!=text:guidance.set_text(text)
            mutation.controls_changed=update_controls

            def changed():
                if not mutation.alive():return
                state['epoch']+=1;state['review']=None;review_box.clear()
                person.set_visibility(mode.value == 'coverage' and bool(person.options))
                target.set_visibility(mode.value == 'swap' and bool(target.options))
                update_controls()

            def report_started():
                if workbench:editor.set_value(False)
                mutation.note(L('當值已開始，這次調更未有登記。', 'A duty has started. No change was recorded.'))
                ui.run_javascript(f"document.getElementById('{status.html_id}')?.focus()")

            async def refresh_started(key):
                state['needs_reload']=True
                changed()
                current = await load_week(return_to=key)
                if current is not None and mutation.alive():
                    report_started()

            async def choose_source(key):
                if mutation.blocked() or panel_busy() or state['needs_reload']:return False
                publication=state['publication'];epoch=state['epoch']
                try:
                    if publication is None:return False
                    cell=next(c for c in publication.plan.cells if c.key.value==key and c.state=='assigned')
                    candidates=await run.io_bound(lambda:portal.head_registration_candidates(publication.identity.value,cell.key,expected_version=publication.version))
                    checked_at=await run.io_bound(workspace_owner.require_current_dates, publication.plan.schedule.dates)
                    if (mutation.blocked() or panel_busy()
                            or state['needs_reload'] or epoch!=state['epoch']
                            or state['publication'] is not publication):return False
                    started = published_started_seats(publication.plan, checked_at=checked_at)
                    if key in started:
                        await refresh_started(key)
                        return False
                    if cell.key in publication.plan.locks:return False
                    state['source'] = key
                    state['source_paused'] = any(row.person.id == cell.prefect_id and 'scheduling_paused' in row.reasons
                                                 for row in candidates.excluded)
                    frozen = {p.id: p for p in publication.plan.people}
                    frozen_details = candidate_details(frozen.values())
                    names = {p.id: registration_person_label(p, frozen_details[p.id]) for p in frozen.values()}
                    state['person_labels'] = names
                    day, time, post, room = duty_context(registration_duty(publication.plan, cell.key))
                    place = " · ".join(filter(None, (post, room)))
                    selected.set_text(f"{day} · {time}\n{place}\n{names[cell.prefect_id]}")
                    people = {**frozen, **{p.id: p for p in candidates.eligible}}
                    details = candidate_details(people.values())
                    person.set_options({p.id: registration_person_label(p, details[p.id])
                                        for p in candidates.eligible if p.id != cell.prefect_id}, value=None)
                    if workbench:editor.set_value(True)
                    exchange_targets = {}
                    choices = registration_swap_choices(publication, cell, candidates, started)
                    for candidate in sorted(choices, key=lambda item: item.key.duty_date):
                        context = duty_context(registration_duty(publication.plan, candidate.key))
                        exchange_targets[candidate.key.value] = " · ".join(filter(None, (names[candidate.prefect_id], *context)))
                    target.set_options(exchange_targets, value=None)
                    changed()
                    return True
                except PermissionError:mutation.deny()
                except Exception:
                    mutation.note(L('此當值未能核對；請重新載入更表後再選取。','Could not review this duty. Reload the roster and select again.'))
                return False

            def reveal_review():
                if mutation.alive() and state['review'] is not None:
                    ui.run_javascript(f"document.getElementById('{review_box.html_id}')?.focus({{preventScroll:true}});"
                        f"document.getElementById('{review_box.html_id}')?.scrollIntoView({{block:'center',behavior:'instant'}})")

            async def action(event):
                packet=event.args;publication=state['publication']
                if (not valid_action(packet) or packet['action'] not in {'adjust','transfer','open-seat'} or publication is None
                        or packet['version']!=publication.version or packet['generation']!=state['generation']):return
                try:
                    if mutation.blocked() or panel_busy() or state['needs_reload']:return
                    if packet['action']=='open-seat':
                        opening = state['openings'].get(packet['key'])
                        if not opening:
                            return

                        async def reload_opening_week():
                            nonlocal publication
                            if not mutation.alive() or state['publication'] is not publication:
                                return
                            state['needs_reload'] = True
                            current = await load_week(return_to=packet['key'])
                            if not mutation.alive():
                                raise PermissionError
                            if current is not None and current.identity == publication.identity:
                                publication = current
                                return current

                        def accepted(result):
                            if not mutation.alive() or state['publication'] is not publication:
                                return
                            state['needs_reload'] = True
                            state['source'] = None
                            mutation.settled_receipt = None
                            mutation.refresh_details()
                            show_comparison(result.snapshot.identity.value, result.snapshot.version, result.snapshot.plan.schedule.dates)
                            selected.set_text('')
                            changed()
                            async def reload_opening():
                                await load_week(from_receipt=True,return_to=packet['key'])
                            # The confirmation dialog closes before reloading the roster.
                            with root:
                                ui.timer(0, reload_opening, once=True)

                        with root:
                            await open_published_seat_dialog(workspace_owner, publication,
                                registration_seat(packet['key']), reopen=opening == 'reopen', receipt=status, on_commit=accepted,
                                can_submit=lambda: (mutation.alive() and not mutation.blocked() and not panel_busy()
                                    and not state['needs_reload'] and state['publication'] is publication),
                                reload_publication=reload_opening_week, on_close=update_controls, on_denied=mutation.deny,
                                backup_pending=lambda: state['backup_pending'])
                        return
                    if packet['action']=='adjust':
                        await choose_source(packet['key'])
                        return
                    if not drag_swap:return
                    state['source']=None;selected.set_text('')
                    changed()
                    if registration_swap_pair(publication,packet['key'],packet['target']) is None:
                        mutation.note(L('請選擇兩項由不同成員擔任、未鎖定的已分派當值。',
                            'Choose two assigned, unlocked duties held by different members.'))
                        return
                    if not await choose_source(packet['key']):return
                    if (state['publication'] is not publication or state['source']!=packet['key']
                            or packet['generation']!=state['generation']
                            or packet['version']!=publication.version):return
                    mode.set_value('swap')
                    if packet['target'] not in target.options:
                        guidance.set_text(L('這兩項當值不能互調，請另選一項。', 'These duties cannot be swapped. Choose another duty.')
                                          if target.options else choice_hint())
                        return
                    target.set_value(packet['target'])
                    # This only prepares the existing version-bound preview.
                    # The original explicit save action remains the sole writer.
                    await preview()
                finally:
                    workspace=state.get('workspace')
                    if mutation.alive() and workspace is not None and packet['generation']==state['generation']:
                        workspace.settle(packet['sequence'])

            def clear_selection():
                person.set_options({}, value=None)
                target.set_options({}, value=None)
                selected.set_text('')
                canvas.clear()
                changed()

            async def load_week(*,from_receipt=False,return_to=None):
                if (not mutation.alive() or mutation.unresolved() or (mutation.busy and not from_receipt)
                        or state['listing'] or state['reading'] or not chooser.value):return
                state['reading']=True;identity=chooser.value;epoch=state['epoch']
                update_controls()
                try:
                    def read_week():
                        latest = portal.head_roster_publication(identity)
                        pending = workspace_owner.pending_backup_obligation_count() > 0
                        checked_at = workspace_owner.require_current_dates(latest.plan.schedule.dates)
                        return latest, pending, checked_at
                    value, pending, checked_at = await run.io_bound(read_week)
                    if not mutation.alive() or chooser.value!=identity or epoch!=state['epoch']:return
                    if value.status == 'withdrawn':
                        chooser.set_options({key: label for key, label in chooser.options.items() if key != identity}, value=None)
                        index_status.set_text(L('這份更表已撤回。可重新核對清單或選另一份更表。',
                            'This roster has been withdrawn. Recheck the list or choose another roster.'))
                        state['retry_page']=state['page']
                        retry_index.set_visibility(True)
                        return value
                    prior=state['publication']
                    if prior and prior.identity.value==identity and value.version<prior.version:raise ValueError('Stale read')
                    last = state['comparison_receipt']
                    if last and last['scheduleId']==identity and value.version<last['version']:
                        raise ValueError('Read precedes the saved version')
                    started = published_started_seats(value.plan, checked_at=checked_at)
                    assigned = [c for c in value.plan.cells if c.state == 'assigned']
                    upcoming = [c for c in assigned if c.key.value not in started]
                    state.update(publication=value,source=None,generation=state['generation']+1,
                                 started=started, can_register=any(c.key not in value.plan.locks for c in upcoming),
                                 openings=published_open_seat_actions(value.plan, started=started),
                                 needs_reload=pending,backup_pending=pending)
                    refresh_notice(L('備份待修復。暫時只可閱覽，修復後請重新載入更表。',
                                     'Read only while the backup needs repair. Reload after repair.') if pending else '')
                    clear_selection()
                    with canvas:
                        from nicegui_app.ui.head_exports import open_head_exports
                        from nicegui_app.ui.head_sharing import published_sharing
                        from nicegui_app.ui.head_publication_comparison import open_head_comparison
                        from nicegui_app.ui.nonservice_corrections import open_nonservice_corrections
                        with ui.row().classes('head-desk-publication-meta'):
                            with ui.row().classes('head-desk-period'):
                                from nicegui_app.ui.date_display import date_selection_text
                                ui.label(date_selection_text(value.plan.schedule.dates)).style('white-space: pre-line')
                                ui.label(L('已發布', 'Published')+f' · v{value.version}').props('data-testid=head-registration-current')
                            with ui.row().classes('head-published-files'):
                                ui.button(L('匯出／下載','Export / download'), icon='download', on_click=lambda:open_head_exports(
                                    portal,value.identity.value,value.version,mutation,
                                    reload_publication=load_week)).props('outline data-testid=head-registration-export')
                                published_sharing(portal, mutation, value)
                            with ui.row().classes('head-published-review'):
                                ui.button(L('比較版本','Compare versions'), icon='history', on_click=lambda event:open_head_comparison(
                                    portal,value.identity.value,mutation,return_focus_id=event.sender.id)).props('flat data-testid=head-publication-compare')
                                if value.plan.schedule.mode is ScheduleMode.WEEKLY:
                                    ui.button(L('未當值更正','Non-service corrections'), icon='person_off', on_click=lambda event:open_nonservice_corrections(
                                        portal,value.identity.value,mutation,return_focus_id=event.sender.id)).props('flat data-testid=head-nonservice-corrections')
                        from nicegui_app.ui.weekly_output import render_weekly_preview
                        if not workbench:render_weekly_preview(value,
                            read_current=lambda: portal.head_roster_publication(identity),
                            read_profile=portal.roster_workspace().export_profile, on_denied=mutation.deny)
                        if assigned and not upcoming:
                            ui.label(L('已編排的當值均已開始，不能再登記調更。',
                                       'All assigned duties have started. It is too late to record changes.')).props(
                                       'data-testid=head-registration-closed')
                        from nicegui_app.ui.head_workbench import desk_roster_model
                        model = desk_roster_model(value.plan,version=value.version,generation=state['generation']) if workbench else workspace_model(value.plan,version=value.version,generation=state['generation'])
                        if pending:
                            model['readOnly'] = True
                        else:
                            if drag_swap:model['dragSwap']=True
                            model['registration'] = True
                            model['openSeatActions'] = state['openings']
                            for cell in model['cells']:
                                if cell['state'] == 'assigned' and cell['id'] in started:
                                    cell['started'] = True
                        if return_to and prior and prior.identity == value.identity:
                            model['initialDay'] = registration_seat(return_to).duty_date.isoformat()
                        state['workspace']=RosterWorkspace(model,on_action=action)
                        if workbench:render_weekly_preview(value,
                            read_current=lambda: portal.head_roster_publication(identity),
                            read_profile=portal.roster_workspace().export_profile, on_denied=mutation.deny)
                    mutation.projection_loaded()
                    return value
                except PermissionError:mutation.deny()
                except Exception:
                    if mutation.alive() and chooser.value==identity:
                        refresh_notice(L('未能顯示最新更表，請按「重新載入」。',
                                         'Could not show the latest roster. Select Reload.'))
                finally:
                    state['reading']=False
                    update_controls()

            async def load_index(page=1):
                if not mutation.alive() or mutation.navigation_locked() or panel_busy():
                    return
                state.update(listing=True,retry_page=page)
                retry_index.set_visibility(False)
                index_status.set_text(L('正在讀取已發布更表…','Loading published rosters…'))
                update_controls()
                load_selection=False
                try:
                    selected_identity = requested_identity[0]
                    values=await run.io_bound(lambda:portal.head_published_rosters(page=page))
                    rows=values['items']
                    if selected_identity and not any(r['identity']==selected_identity for r in rows):
                        specific=await run.io_bound(lambda:portal.head_published_rosters(identity=selected_identity))
                        rows=[*specific['items'],*rows]
                    if not mutation.alive():return
                    options = {r['identity']: publication_choice(r) for r in rows}
                    preferred = (selected_identity if selected_identity in options else None) if selected_identity else next(iter(options), None)
                    chosen=chooser.value if chooser.value in options else preferred
                    chooser.set_options(options,value=chosen)
                    requested_identity[0] = ''
                    state['page']=page
                    pager.clear()
                    with pager:
                        if page>1:ui.button(L('上一頁','Previous'),on_click=lambda:load_index(page-1)).props('flat')
                        if values['hasNext'] and page<1000:ui.button(L('下一頁','Next'),on_click=lambda:load_index(page+1)).props('flat')
                    if selected_identity and selected_identity not in options:
                        index_status.set_text(L('未能讀取指定更表。請另選一份更表。','The requested roster is unavailable. Choose another roster.'))
                    elif not options:
                        index_status.set_text(L('此頁已沒有已發布更表。可返回上一頁。','This page no longer has published rosters. Go back a page.')
                            if page>1 else L('尚未有已發布更表。','No published roster yet.'))
                    else:
                        index_status.set_text(L(f'第 {page} 頁',f'Page {page}') if page > 1 or values['hasNext'] else '')
                        loaded=state['publication']
                        listed_version=next((row['version'] for row in rows if row['identity']==chosen), None)
                        load_selection=bool(chosen and (loaded is None or loaded.identity.value!=chosen
                            or loaded.version!=listed_version or state['needs_reload']))
                except PermissionError:mutation.deny()
                except Exception:
                    if mutation.alive():
                        index_status.set_text(L('未能讀取已發布更表。可重試；已載入的內容保留。',
                            'Could not load published rosters. Retry; loaded content is retained.'))
                        retry_index.set_visibility(True)
                finally:
                    state['listing']=False
                    update_controls()
                if load_selection:
                    await load_week()

            async def preview():
                if mutation.blocked() or panel_busy() or state['needs_reload'] or state['publication'] is None or state['source'] is None:return
                publication=state['publication'];epoch=state['epoch']
                refresh = None
                state['reviewing']=True;update_controls()
                try:
                    value=await run.io_bound(lambda:portal.head_registration_preview(publication.identity.value,
                        expected_version=publication.version,kind=mode.value,source=registration_seat(state['source']),
                        replacement=person.value if mode.value=='coverage' else None,
                        target=registration_seat(target.value) if mode.value=='swap' and target.value else None))
                    await run.io_bound(workspace_owner.require_current_dates, publication.plan.schedule.dates)
                    if not mutation.alive() or epoch!=state['epoch']:return
                    state['review']=value;review_box.clear()
                    names=state['person_labels']
                    after_names = person.options if value["kind"] == "coverage" else names
                    unavailable_name=L('未能讀取人員名稱','Name unavailable')
                    heading = L('互調預覽','Swap preview') if value['kind']=='swap' else L('代崗預覽','Cover preview')
                    with review_box:
                        ui.label(f"{heading} · v{publication.version} → v{publication.version+1}").classes('font-semibold')
                        for before,after in zip(value['before'],value['after']):
                            key=registration_seat(before[0])
                            current_name=names.get(before[1],unavailable_name)
                            next_name=after_names.get(after[1],unavailable_name)
                            duty = registration_duty(publication.plan, key)
                            duty_change(dict(duty, name=current_name), dict(duty, name=next_name),
                                original=L("目前當值", "Current"),
                                proposed=L("互調後", "After swap") if value["kind"] == "swap" else L("代崗後", "After cover"))
                except RegistrationClosed:
                    if mutation.alive() and epoch==state['epoch']:
                        await refresh_started(state['source'])
                except PublicationError:
                    if mutation.alive() and epoch == state['epoch']:
                        choice = person if mode.value == 'coverage' else target
                        refresh = (choice, choice.value)
                except PermissionError:mutation.deny()
                except Exception as error:
                    from nicegui_app.observability import record_operator_failure
                    state['review']=None
                    review_box.clear()
                    reference = record_operator_failure(error, action="head_registration_preview")
                    mutation.note(L('未能核對。已保留輸入，請重新載入更表並核對人選資格。參考編號：',
                                    'Could not review. Input retained. Reload the roster and check eligibility. Reference: ') + reference)
                finally:
                    state['reviewing']=False
                    update_controls()
                if refresh and mutation.alive() and epoch == state['epoch']:
                    choice, prior = refresh
                    if not await choose_source(state['source']):
                        return
                    if prior in choice.options:
                        choice.set_value(prior)
                        guidance.set_text(L('這項安排未能通過核對，請核對雙方的當值或另選安排。',
                                            'Check the duties involved or choose a different arrangement.'))
                    elif choice.options:
                        guidance.set_text(L('人選已更新，請另選代崗成員。', 'The list has changed. Choose another prefect to cover.')
                                          if choice is person else
                                          L('人選已更新，請另選一項當值互調。', 'The list has changed. Choose another duty to swap.'))
                    ui.run_javascript(f"document.getElementById('{guidance.html_id}')?.focus()")
                    return
                reveal_review()

            async def save():
                if mutation.blocked() or panel_busy() or state['needs_reload'] or state['review'] is None:return
                captured=deepcopy(state['review']);epoch=state['epoch']
                # The original retry may settle after the picker has moved to a different week.
                dates = state['publication'].plan.schedule.dates
                def writer(review,**kwargs):return _head_roster_receipt(portal.head_register_agreement(review,**kwargs))
                async def settled(_receipt):
                    if not mutation.alive():return
                    show_comparison(_receipt['scheduleId'], _receipt['version'], dates)
                    state['needs_reload']=True
                    state['review']=None
                    review_box.clear()
                    if epoch!=state['epoch']:
                        mutation.note(L('原操作已登記；較新的選擇保留。','Original action recorded; newer choices retained.'));return
                    # Release only a committed attempt, then read current state.
                    # A failed read/focus cannot erase the settled receipt.
                    changed()
                    mutation.projection_loaded()
                    if workbench:editor.set_value(False)
                    await load_week(from_receipt=True,return_to=captured['source'])
                    if mutation.alive():await ui.run_javascript("document.querySelector('[data-testid=head-registration-status]')?.focus()")
                from nicegui_app.ui.roster_ui_common import clear_command_reference
                clear_command_reference(status)
                state['saving']=True;update_controls()
                try:
                    await mutation.submit(writer,(captured,),dict(command_id='head-registration:'+uuid4().hex),
                        expected={'review':captured},after=settled,result_path=None)
                finally:
                    state['saving']=False
                    update_controls()

                if not mutation.did_not_commit() or epoch != state['epoch']:
                    return
                state['needs_reload'] = True
                changed()
                mutation.note(L('這次調更未登記，正在核對最新安排…', 'Change not recorded. Checking the latest duties…'))
                current = await load_week(return_to=captured['source'])
                if current is None or not mutation.alive():
                    return
                if current.status != 'published':
                    mutation.note(L('這次調更未登記。', 'This change was not recorded.'))
                    return
                if current.identity.value == captured['identity'] and any(key in state['started'] for key, _ in captured['before']):
                    report_started()
                    return
                holders = {c.key.value: c.prefect_id for c in current.plan.cells
                           if c.state == 'assigned' and c.key not in current.plan.locks}
                refresh_epoch = state['epoch']
                if (current.identity.value == captured['identity']
                        and all(holders.get(key) == person_id for key, person_id in captured['before'])
                        and await choose_source(captured['source'])):
                    choice = person if captured['kind'] == 'coverage' else target
                    prior = captured['replacement'] or captured['target']
                    if prior in choice.options:
                        choice.set_value(prior)
                        mutation.note('')
                        guidance.set_text(L('這次調更未登記。已保留人選，請重新預覽。','Change not recorded. Your selection is still available. Review it again.'))
                        ui.run_javascript(f"document.getElementById('{preview_button.html_id}')?.focus()")
                        return
                    mutation.note('')
                    if not choice.options:
                        mutation.note(L('這次調更未登記。', 'This change was not recorded.'))
                        guidance.set_text(choice_hint())
                        ui.run_javascript(f"document.getElementById('{status.html_id}')?.focus()")
                        return
                    guidance.set_text(L('這次調更未登記。請重新選擇代崗成員。','Change not recorded. Choose another prefect to cover this duty.')
                                  if choice is person else L('這次調更未登記。請另選一更互調。','Change not recorded. Choose another duty to swap.'))
                    ui.run_javascript(f"""document.getElementById('{choice.html_id}')?.querySelector('input,[tabindex="0"]')?.focus()""")
                    return
                if mutation.alive() and state['publication'] is current and refresh_epoch == state['epoch']:
                    person.set_value(None)
                    target.set_value(None)
                    mutation.note(L('這次調更未登記。請從最新更表重新選擇當值。','Change not recorded. Choose a duty from the updated roster.'))
                    ui.run_javascript(f"document.getElementById('{status.html_id}')?.focus()")

            def cancel_preview():
                if (mutation.blocked() or panel_busy()
                        or state['needs_reload'] or state['review'] is None):return
                source_key=state['source'];publication=state['publication'];generation=state['generation']
                workspace=state.get('workspace')
                state['source']=None
                person.set_value(None);target.set_value(None)
                selected.set_text('')
                changed()
                guidance.set_text(L('已撤回這次修改，可在更表重新選擇當值。',
                    'Changes discarded. Choose a duty in the roster to continue.'))
                if (mutation.alive() and state['publication'] is publication and state['generation']==generation
                        and workspace is state.get('workspace') and workspace is not None
                        and not workspace.is_deleted and source_key is not None):
                    workspace.run_method('focusCell',source_key,True)
                elif mutation.alive():
                    ui.run_javascript(f"document.getElementById('{status.html_id}')?.focus()")

            def modify_preview():
                if (mutation.blocked() or panel_busy()
                        or state['needs_reload'] or state['review'] is None):return
                changed()
                ui.run_javascript(f"document.getElementById('{choice_fields.html_id}')?.querySelector('input,[tabindex=\"0\"]')?.focus()")

            for control in (mode,person,target):control.on_value_change(lambda _:changed())
            def clear_week():
                last = state['comparison_receipt']
                if (last and last['scheduleId'] != chooser.value and not mutation.navigation_locked()
                        and not state['needs_reload'] and not state['backup_pending']):
                    from nicegui_app.ui.roster_ui_common import clear_command_reference
                    state['comparison_receipt'] = mutation.settled_receipt = None
                    clear_command_reference(status)
                    mutation.note('')
                refresh_notice()
                state.update(publication=None, source=None, workspace=None, needs_reload=False, backup_pending=False, generation=state['generation']+1)
                clear_selection()
                # Populating the list has its own initial read below. A deliberate
                # week selection should not require a second click.
                if chooser.value and not panel_busy():
                    return load_week()
            chooser.on_value_change(lambda _:clear_week())
            if drag_swap:
                editor.on('after-show',reveal_review)
            with editor, ui.row().classes('w-full items-center flex-wrap gap-2'):
                preview_button=ui.button(L('預覽已議定調更','Review agreed change'),on_click=preview).props(
                    f'data-testid=head-registration-preview aria-describedby={guidance.html_id}')
                save_button=ui.button(on_click=save).props(
                    f'data-testid=head-registration-save aria-describedby="{review_box.html_id} {guidance.html_id}"')
                modify_preview_button=ui.button(L('返回調整','Back to edit'),on_click=modify_preview).props(
                    'outline data-testid=head-registration-modify-preview')
                cancel_preview_button=ui.button(L('撤回修改','Discard changes'),on_click=cancel_preview).props(
                    'flat data-testid=head-registration-cancel-preview')
            person.set_visibility(True);target.set_visibility(False)
            update_controls()
            await load_index()
            return editor
