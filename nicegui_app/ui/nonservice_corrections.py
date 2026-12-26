"""Head records a fairness correction without changing the issued roster."""
from datetime import date
from uuid import uuid4

from nicegui import run, ui
from roster_core.command_backup_policy import receipt_backup_valid
from roster_policy.configurable import parse_business_id

from nicegui_app.ui.business_labels import business_label
from nicegui_app.services.roster_presentation import roster_location_label
from nicegui_app.ui.components import bind_dialog_keyboard, dialog, field
from nicegui_app.ui.person_labels import person_label
from nicegui_app.ui.date_display import date_range_text, history_time_text, weekday_text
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


def duty_label(row, *, history=False):
    post = parse_business_id(row['business'])
    title = business_label(post, row.get('postLabel'), row.get('postLabelZh'))
    location = roster_location_label(post, title, row.get('room'),
                                     custom_display=row.get('customDisplay', False), weekly=True)
    if row.get('multipleSeats', True):
        location += L(f" · 第 {row['seatIndex']} 席", f" · Seat {row['seatIndex']}")
    day = date.fromisoformat(row['date'])
    when = date_range_text(day, day)
    if not history:
        # All choices belong to one weekly roster. Keep the year in the history.
        weekday = weekday_text(day)
        when = L(f'{day.month}月{day.day}日（{weekday[-1]}）',
                 weekday[:3] + ' ' + when.removesuffix(f' {day.year}'))
    who = person_label(row['name'], row.get('className'))
    text = who + ' · ' + when + (' · ' if history else '\n') + location
    return text + (L(' · 原安排（已變更）', ' · Previous assignment (changed)') if row.get('currentAssignment') is False else '')


def fairness_status(row):
    if row.get('currentAssignment') is False:
        return L('原安排已失效。撤回更正不會增加當值次數。',
                 'This duty no longer applies. Withdrawing the correction will not add a duty.')
    points = row['points']
    weight = L(f"{points:g} 分", f"{points:g} point" if points == 1 else f"{points:g} points")
    if row['notServed']:
        return L(f'已扣除 1 次當值（{weight}）', f'Excluded from fairness totals: 1 duty ({weight})')
    label = L(f'計入 1 次當值（{weight}）', f'Included in fairness totals: 1 duty ({weight})')
    return label if row['editable'] else label + L('。當值當天起可更正。', '. Corrections open on the duty date.')


def duty_key(row):
    return row['cell'], row['personId']


async def open_nonservice_corrections(portal, identity, owner, *, return_focus_id=None, service=None):
    if not owner.alive() or owner.blocked() or getattr(owner, '_nonservice_active', None):
        return
    service = service if service is not None else portal.nonservice_corrections()
    state = dict(snapshot=None, reading=False, disposed=False, updating=False, selected=None)
    drafts = {}
    with dialog(title=L('未當值更正', 'Non-service corrections'), persistent=True,
            description=L('更正只影響公平編更的統計，原更表保持不變。',
                'Corrections affect fairness totals only. The roster stays as issued.'),
            test_id='nonservice-dialog') as modal:
        protected = ui.column().classes('w-full gap-3').style('min-width:0')
        with protected:
            with ui.column().classes('w-full gap-2') as editor:
                chooser = field(label=L('當值安排', 'Duty assignment'), control_factory=lambda:
                    ReferenceSearchSelect({}, reference=None).classes('w-full').props(
                        'outlined popup-content-style="white-space:pre-line;overflow-wrap:anywhere" data-testid=nonservice-duty'))
                chooser.add_slot('selected-item', '<span style="white-space:pre-line;overflow-wrap:anywhere">{{ props.opt.display }}</span>')
                current = ui.label().props('role=status data-testid=nonservice-current')
                detail = ui.label().classes('text-sm whitespace-pre-wrap').style('overflow-wrap:anywhere').props('data-testid=nonservice-selected-detail')
                reason = field(label=L('原因', 'Reason'), optional=True, control_factory=lambda:
                    ui.textarea().classes('w-full').props('outlined autogrow maxlength=1000 data-testid=nonservice-reason'))
            editor.set_visibility(False)
            status = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=nonservice-status')

            class CorrectionMutation(MemberMutation):
                async def retry_original(self):
                    try:
                        await super().retry_original()
                    finally:
                        sync_controls()

            mutation = CorrectionMutation(protected, status, parent=owner,
                describe=lambda receipt: L('已記錄未當值。', 'Non-service recorded.')
                    if receipt['correction']['notServed'] else L('已撤回更正。', 'Correction withdrawn.'),
                validator=correction_receipt_matches, test_id='nonservice', concise=True,
                retry_backup=True, on_terminal=lambda: dispose())

            def selected_row():
                return next((row for row in (state['snapshot'] or {}).get('rows', ()) if duty_key(row) == chooser.value), None)

            def sync_controls():
                if not mutation.alive():
                    return
                row = selected_row()
                unlocked = not state['reading'] and not mutation.navigation_locked()
                chooser.set_enabled(unlocked and not mutation.blocked())
                save.set_visibility(row is not None)
                reason.set_enabled(unlocked and bool(row and row['editable']) and not mutation.blocked())
                save.set_enabled(unlocked and not mutation.blocked() and bool(row and row['editable']))
                refresh.set_enabled(unlocked)
                close.set_enabled(not mutation.navigation_locked())

            def select_row():
                if state['updating'] or not mutation.alive():
                    return
                row = selected_row()
                previous = state['selected']
                key = (*duty_key(row), row['revision']) if row else None
                if previous != key:
                    if previous and reason.value:
                        drafts[previous] = reason.value
                    state['selected'] = key
                    reason.set_value(drafts.pop(key, ''))
                    if not state['reading'] and not mutation.blocked() and not mutation.navigation_locked():
                        mutation.settled_receipt = None
                        mutation.note('')
                recorded = row['reason'] if row else ''
                detail.set_text(L('上次原因：', 'Previous reason: ') + recorded if recorded else '')
                detail.set_visibility(bool(recorded))
                current.set_text(fairness_status(row) if row else '')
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
                            ui.label(duty_label(row, history=True) if row else date_range_text(item['date'], item['date']) + ' · ' +
                                L('已變更的當值安排', 'Previously changed assignment')).classes('text-sm font-medium')
                            ui.label(L('記錄未當值', 'Non-service recorded') if item['notServed'] else L('撤回更正', 'Correction withdrawn')).classes('text-sm')
                            if item['reason']:
                                ui.label(item['reason']).classes('text-sm whitespace-pre-wrap')
                            ui.label(history_time_text(item['recordedAt'])).classes('text-xs')

            async def load(*, committed=False):
                if not mutation.alive() or state['reading'] or mutation.unresolved():
                    return
                state['reading'] = True
                sync_controls()
                try:
                    snapshot = await run.io_bound(service.snapshot, identity)
                    if not mutation.alive():
                        return
                    state['snapshot'] = snapshot
                    options = {duty_key(row): duty_label(row) for row in snapshot['rows']}
                    state['updating'] = True
                    selected = chooser.value if chooser.value in options else None
                    if state['selected'] is None:
                        selected = next(iter(options), None)
                    chooser.set_options(options, value=selected)
                    editor.set_visibility(bool(options))
                    state['updating'] = False
                    mutation.projection_loaded()
                    if committed:
                        reason.set_value('')
                    select_row()
                    render_history(snapshot)
                    mutation.note('' if options else L('這份更表沒有可更正的當值。', 'No duties are available for correction.'))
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
                    # The submit button can disappear when the last correction is withdrawn.
                    if mutation.alive():
                        ui.run_javascript(f"document.getElementById('{status.html_id}')?.focus()")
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
                modal.close()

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
    bind_dialog_keyboard(modal, lambda: not mutation.navigation_locked())
    modal.on('hide', closed)
    modal.open()
    await load()
