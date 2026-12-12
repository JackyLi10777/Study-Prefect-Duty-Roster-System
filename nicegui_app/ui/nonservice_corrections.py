"""Head records a fairness correction without changing the issued roster."""
from uuid import uuid4

from nicegui import run, ui
from roster_core.command_backup_policy import receipt_backup_valid
from roster_policy.configurable import parse_business_id

from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.components import field, native_dialog
from nicegui_app.ui.date_display import date_range_text, history_time_text
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect


def correction_receipt_matches(result, attempt):
    if (type(result) is not dict or result.get('commandId') != attempt['kwargs']['command_id']
            or result.get('operation') != 'head_nonservice_corrected'
            or result.get('publishedArrangementUnchanged') is not True
            or type(result.get('replayed')) is not bool or not receipt_backup_valid(result)):
        return False
    correction = result.get('correction')
    args, values = attempt['args'], attempt['kwargs']
    return (type(correction) is dict and correction.get('publicationId') == args[0]
        and correction.get('cell') == args[1] and correction.get('personId') == args[2]
        and correction.get('publicationVersion') == values['publication_version']
        and type(correction.get('revision')) is int
        and correction['revision'] == values['expected_revision'] + 1
        and correction.get('notServed') is values['not_served']
        and correction.get('reason') == values['reason'].strip()
        and correction.get('effect') == ('EXCLUDE_FROM_FAIRNESS' if values['not_served'] else 'RESTORE_FAIRNESS'))


def duty_label(row):
    post = business_label(parse_business_id(row['business']), row.get('postLabel'), row.get('postLabelZh'))
    text = ' · '.join(str(value) for value in (row['name'], date_range_text(row['date'], row['date']),
        post, row.get('room'), L(f"第 {row['seatIndex']} 項", f"Duty {row['seatIndex']}")) if value)
    return text + (L(' · 原安排（已變更）', ' · Previous assignment (changed)') if row.get('currentAssignment') is False else '')


def duty_key(row):
    return row['cell'], row['personId']


async def open_nonservice_corrections(portal, identity, owner, *, return_focus_id=None, service=None):
    if not owner.alive() or owner.blocked() or getattr(owner, '_nonservice_active', None):
        return
    service = service if service is not None else portal.nonservice_corrections()
    state = dict(snapshot=None, reading=False, disposed=False, updating=False, selected=None)
    with native_dialog(title=L('未當值更正', 'Non-service corrections'),
            description=L('記錄未有實際當值的安排，從公平分配統計扣除；已發布更表保持原樣。',
                'Exclude an assignment that was not served from fairness totals. The published roster stays as issued.'),
            test_id='nonservice-dialog') as modal:
        modal.style('width:min(calc(100vw - 2rem),44rem);max-width:100%')
        protected = ui.column().classes('w-full gap-3').style('min-width:0')
        with protected:
            chooser = field(label=L('當值安排', 'Duty assignment'), control_factory=lambda:
                ReferenceSearchSelect({}, reference=None).classes('w-full').props('outlined data-testid=nonservice-duty'))
            chooser.add_slot('selected-item', '<span style="white-space:normal;overflow-wrap:anywhere">{{ props.opt.display }}</span>')
            detail = ui.label().classes('text-sm').style('overflow-wrap:anywhere').props('data-testid=nonservice-selected-detail')
            current = ui.label().props('role=status data-testid=nonservice-current')
            reason = field(label=L('原因', 'Reason'), optional=True, control_factory=lambda:
                ui.textarea().classes('w-full').props('outlined autogrow maxlength=1000 data-testid=nonservice-reason'))
            status = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=nonservice-status')

            class CorrectionMutation(MemberMutation):
                async def retry_original(self):
                    try:
                        await super().retry_original()
                    finally:
                        sync_controls()

            mutation = CorrectionMutation(protected, status, parent=owner,
                describe=lambda receipt: L('已記錄未當值，公平分配統計已扣除。', 'Non-service recorded and excluded from fairness totals.')
                    if receipt['correction']['notServed'] else L('已撤回更正，恢復計入公平分配統計。', 'Correction withdrawn; the assignment counts towards fairness again.'),
                validator=correction_receipt_matches, test_id='nonservice', concise=True,
                retry_backup=True, on_terminal=lambda: dispose())

            def selected_row():
                return next((row for row in (state['snapshot'] or {}).get('rows', ()) if duty_key(row) == chooser.value), None)

            def sync_controls():
                if not mutation.alive():
                    return
                row = selected_row()
                unlocked = not state['reading'] and not mutation.navigation_locked()
                chooser.set_enabled(unlocked)
                reason.set_enabled(unlocked and bool(row and row['editable']) and not mutation.blocked())
                save.set_enabled(unlocked and not mutation.blocked() and bool(row and row['editable']))
                refresh.set_enabled(unlocked)
                close.set_enabled(not mutation.navigation_locked())

            def select_row():
                if state['updating'] or not mutation.alive():
                    return
                row = selected_row()
                state['selected'] = (row['cell'], row['personId']) if row else None
                detail.set_text(' · '.join(str(value) for value in (
                    business_label(parse_business_id(row['business']), row.get('postLabel'), row.get('postLabelZh')),
                    row.get('room'), L(f"第 {row['seatIndex']} 項", f"Duty {row['seatIndex']}")) if value) if row else '')
                reason.set_value(row['reason'] if row else '')
                current.set_text((L('已扣除安排次數及分值', 'Excluded from assignment counts and workload points')
                    if row['notServed'] else L('目前計入安排次數及分值', 'Currently included in assignment counts and workload points'))
                    + ('' if row['editable'] else L('；當值日或之後才可記錄', '; available on or after the duty date')) if row else '')
                save.set_text(L('撤回更正', 'Withdraw correction') if row and row['notServed'] else L('記錄未當值', 'Record non-service'))
                sync_controls()

            def render_history(snapshot):
                history.clear()
                lookup = {(row['cell'], row['personId']): row for row in snapshot['rows']}
                with history:
                    if not snapshot['history']:
                        ui.label(L('尚未有更正紀錄。', 'No corrections recorded.')).classes('text-sm')
                    for item in reversed(snapshot['history']):
                        row = item if item.get('name') and item.get('business') else lookup.get((item['cell'], item['personId']))
                        with ui.column().classes('w-full gap-1 border-b pb-3').style('overflow-wrap:anywhere'):
                            ui.label(duty_label(row) if row else date_range_text(item['date'], item['date']) + ' · ' +
                                L('已變更的當值安排', 'Previously changed assignment')).classes('text-sm font-medium')
                            ui.label(L('記錄未當值', 'Non-service recorded') if item['notServed'] else L('撤回更正', 'Correction withdrawn')).classes('text-sm')
                            if item['reason']:
                                ui.label(item['reason']).classes('text-sm whitespace-pre-wrap')
                            ui.label(history_time_text(item['recordedAt'])).classes('text-xs')

            async def load(*, committed=False):
                if not mutation.alive() or state['reading'] or mutation.unresolved():
                    return
                state['reading'] = True
                previous_key, previous_reason = state['selected'], reason.value
                sync_controls()
                try:
                    snapshot = await run.io_bound(service.snapshot, identity)
                    if not mutation.alive():
                        return
                    state['snapshot'] = snapshot
                    options = {duty_key(row): duty_label(row) for row in snapshot['rows']}
                    state['updating'] = True
                    chooser.set_options(options, value=chooser.value if chooser.value in options else next(iter(options), None))
                    state['updating'] = False
                    mutation.projection_loaded()
                    select_row()
                    if not committed and previous_key == state['selected'] and previous_key is not None:
                        reason.set_value(previous_reason)
                    render_history(snapshot)
                    mutation.note('' if options else L('這份更表沒有已安排的人選。', 'This roster has no assigned duties.'))
                except PermissionError:
                    if mutation.alive():
                        mutation.deny()
                except Exception:
                    if mutation.alive():
                        mutation.note(L('未能重新讀取；內容保留。按「重新讀取」核對。', 'Could not reload; your input is retained. Select Reload to review.'))
                finally:
                    state['reading'] = False
                    sync_controls()

            async def save_correction():
                row = selected_row()
                if not row or not row['editable'] or mutation.blocked() or state['reading']:
                    return
                # Read the current browser input before capturing an immutable attempt.
                try:
                    note = await ui.run_javascript(f"(() => {{const el=document.getElementById('c{reason.id}'); return (el?.matches('textarea') ? el : el?.querySelector('textarea'))?.value;}})()")
                    if not isinstance(note, str) or len(note.strip()) > 1000:
                        raise ValueError('Invalid reason')
                except (ValueError, TimeoutError):
                    mutation.note(L('未能讀取原因；內容保留，請重試。', 'Could not read the reason; your input is retained. Try again.'))
                    return
                if not mutation.alive() or mutation.blocked() or state['reading'] or selected_row() is not row:
                    return
                values = dict(publication_version=state['snapshot']['publicationVersion'], expected_revision=row['revision'],
                    not_served=not row['notServed'], reason=note, command_id='nonservice:' + uuid4().hex)
                async def accepted(_receipt):
                    await load(committed=True)
                try:
                    task = mutation.submit(service.record, (identity, row['cell'], row['personId']), values,
                        expected={}, after=accepted, result_path=None)
                    # submit owns the busy transition; lock controls before yielding.
                    chooser.disable(); reason.disable(); save.disable(); refresh.disable(); close.disable()
                    await task
                finally:
                    sync_controls()

            def request_close():
                if mutation.navigation_locked():
                    return
                modal.run_method('close')

            with ui.row().classes('w-full flex-wrap gap-2'):
                save = ui.button(L('記錄未當值', 'Record non-service'), on_click=save_correction).props('data-testid=nonservice-save')
                refresh = ui.button(L('重新讀取', 'Reload'), on_click=lambda: load()).props('outline data-testid=nonservice-refresh')
                close = ui.button(L('關閉', 'Close'), on_click=request_close).props('flat data-testid=nonservice-close')
            with ui.expansion(L('更正紀錄', 'Correction history')).classes('w-full').props('data-testid=nonservice-history'):
                history = ui.column().classes('w-full gap-3')
            chooser.on_value_change(lambda _: select_row())

    def dispose():
        if state['disposed']:
            return
        state['disposed'] = True
        owner._nonservice_active = None
        mutation.dispose()
        if not modal.is_deleted:
            modal.delete()

    def closed():
        dispose()
        if return_focus_id is not None and owner.alive():
            ui.run_javascript(f"document.getElementById('c{return_focus_id}')?.focus({{preventScroll:true}})")

    owner._nonservice_active = dispose
    modal.on('cancel', request_close, js_handler='(event) => { event.preventDefault(); emit(); }')
    modal.on('close', closed)
    modal.run_method('showModal')
    await load()
