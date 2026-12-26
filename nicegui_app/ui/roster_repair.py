"""Lazy proposal comparison; applying stages one undoable page edit, not a save."""
from datetime import date

from nicegui import run, ui
from roster_core.schedule_draft import draft_kind
from roster_core.dated_draft import DraftLockError, WeeklyDraft
from roster_core.assist_seats import plan_policy
from roster_policy.configurable import SeatState, row_for_seat
from nicegui_app.ui.components import dialog
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.person_labels import class_detail, person_options
from nicegui_app.services.roster_presentation import draft_post_title
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.date_display import date_range_text


def _people(people):
    return person_options((p.id, p.name, class_detail(p.class_name, p.form)) for p in people)


def _duty(source, key):
    row = row_for_seat(source.schedule, key)
    place = draft_post_title(row, weekly=draft_kind(source) == "weekly")
    if row.room:
        place += " · " + row.room
    if sum(other.business == row.business for other in source.schedule.rows) > 1:
        place += L(f" · 第 {row.seat_index} 席", f" · Seat {row.seat_index}")
    return f"{date_range_text(key.duty_date, key.duty_date)} · {place}"


def _show_options(source, preview, choose):
    result = preview.result
    proposals = result.proposals
    first = proposals[0].changes
    names = _people(proposals[0].draft.people)
    if len(first) == 1 and all(len(p.changes) == 1 and p.changes[0].key == first[0].key for p in proposals):
        change = first[0]
        saved = next(c for c in preview.snapshot.draft.cells if c.key == change.key)
        ui.label(_duty(source, change.key)).classes("font-semibold break-words")
        if change.before.prefect_id:
            ui.label(L("原安排", "Current") + " · " + _people(source.people)[change.before.prefect_id])
        for index, proposal in enumerate(proposals, 1):
            after = proposal.changes[0].after
            name = names[after.prefect_id]
            action = L("回復原安排", "Restore") if saved.prefect_id == after.prefect_id else L("選擇", "Choose")
            with ui.row().classes("w-full items-center justify-between flex-nowrap gap-2"):
                ui.label(name).classes("break-words min-w-0 flex-1")
                ui.button(action, on_click=lambda p=proposal: choose(preview, p)).props(
                    f'outline data-testid=repair-apply-{index} aria-label="{attr(action + " " + name)}"')
        return
    before = _people(source.people)
    for index, proposal in enumerate(proposals, 1):
        count = len(proposal.changes)
        if not count:
            continue
        with ui.column().classes("w-full border-t pt-3 gap-2"):
            ui.label(L(f"方案 {index} · {count} 項改動",
                       f"Option {index} · {count} {'change' if count == 1 else 'changes'}")).classes("font-semibold")
            with ui.column().classes("w-full overflow-y-auto").style("max-height:280px"):
                for change in proposal.changes:
                    ui.label(_duty(source, change.key)).classes("text-sm")
                    old = before.get(change.before.prefect_id, L("空缺", "Vacant"))
                    ui.label(f"{old} → {names[change.after.prefect_id]}").classes("break-words")
            ui.button(L(f"套用方案 {index}", f"Use option {index}"), on_click=lambda p=proposal: choose(preview, p)).props(
                f"outline data-testid=repair-apply-{index}")


def open_repair(workflow, editor, receipt, refresh):
    if editor.saving or editor.recovery_pending:
        return
    reviewed, generation = editor.snapshot, editor.generation
    source = editor.preview
    manual = {cell.key for cell in source.cells if cell.state in {"assigned", "vacant"}
              and isinstance(source, WeeklyDraft) and plan_policy(source, cell.key.duty_date).requires_manual_assignment(
                  cell.key.business, cell.key.duty_date.weekday())}
    with dialog(title=L("比較補位方案", "Compare cover options"),
                description=L("只調整所選範圍，已鎖定的安排會保留。", "Only unlocked duties in the selected scope can change."),
                presentation="sheet", test_id="roster-repair") as modal:
        state = {"busy":False,"person":None,"day":None,"simulate":False,"mounted":False,
                 "scope":"vacancies" if any(cell.state == 'vacant' for cell in source.cells) else "all",
                 "target_day":source.schedule.dates[0].isoformat(),
                 "target_post":source.schedule.rows[0].business.value}
        def change_simulation(**values):
            state.update(values)
            results.clear()
            compare_button.set_visibility(True)
            status.set_text(L("比較條件已變更，請重新比較。", "Comparison options changed; compare again."))
        with ui.column().classes('w-full gap-2') as scope_controls:
            ui.select({
                'vacancies':L('只補空缺', 'Fill vacancies only'),
                'day':L('指定日期', 'Selected date'),
                'post':L('指定崗位', 'Selected post'),
                'all':L('整份更表', 'Whole roster'),
            }, value=state['scope'], label=L('可調整範圍', 'Duties that may change'),
                on_change=lambda e:change_simulation(scope=e.value)).classes('w-full').props('data-testid=repair-scope')
            ui.select({day.isoformat():date_range_text(day,day) for day in source.schedule.dates},
                value=state['target_day'], label=L('日期', 'Date'),
                on_change=lambda e:change_simulation(target_day=e.value)).classes('w-full').props(
                    'data-testid=repair-scope-day').bind_visibility_from(state,'scope',backward=lambda value:value=='day')
            ui.select({row.business.value:draft_post_title(row, weekly=draft_kind(source) == "weekly")
                       for row in source.schedule.rows}, value=state['target_post'], label=L('崗位', 'Post'),
                on_change=lambda e:change_simulation(target_post=e.value)).classes('w-full').props(
                    'data-testid=repair-scope-post').bind_visibility_from(state,'scope',backward=lambda value:value=='post')
            if manual:
                ui.label(L('手動選人的當值請在更表處理。', 'Select prefects for manual duties in the roster.')).classes('text-sm')
        with ui.expansion(L("模擬缺席", "Simulate an absence")).classes("w-full") as simulation:
            form = ui.column().classes("w-full")
        def mount(event):
            if not event.value or state["mounted"]:
                return
            state["mounted"] = True
            with form:
                ui.checkbox(L("只在本次比較模擬缺席，不會登記請假", "Use for this comparison only. No leave will be recorded."), on_change=lambda e:change_simulation(simulate=bool(e.value)))
                ui.select(_people(source.people),with_input=True,label=L("人員", "Person"),
                    on_change=lambda e:change_simulation(person=e.value)).classes("sy-choice-wrap w-full").props("data-testid=repair-person", remove="hide-selected fill-input")
                ui.select({day.isoformat():date_range_text(day,day) for day in source.schedule.dates},label=L("實際日期", "Actual date"),
                    on_change=lambda e:change_simulation(day=e.value)).classes("w-full").props("data-testid=repair-day")
        simulation.on_value_change(mount)
        status = ui.label().classes("w-full break-words").props("role=status aria-live=polite data-testid=repair-status")
        results = ui.column().classes("w-full gap-3")

        def current():
            return editor.snapshot == reviewed and editor.generation == generation and not editor.recovery_pending

        def apply(preview, proposal):
            if state["busy"] or editor.saving or not current():
                status.set_text(L("本頁已改變，請關閉並重新比較。", "The page changed. Close and compare again."))
                return
            if not preview.matches_editor(editor):
                status.set_text(L("原安排已改變，請重新比較。", "The source changed. Compare again."))
                return
            changes = {change.key:change.after.prefect_id for change in proposal.changes}
            candidates = tuple(p for p in proposal.draft.people if p.id in changes.values())
            try:
                editor.stage_changes(changes,candidates=candidates)
            except ValueError:
                status.set_text(L("方案已不符合本頁安排；修改保留，請重新比較。", "This proposal no longer fits the page. Changes are retained; compare again."))
                return
            if editor.dirty:
                message = L("已套用方案，請儲存修改。", "Option applied. Save your changes.")
            else:
                message = L("已回復至已儲存的安排，毋須再儲存。", "Saved roster restored. No changes to save.")
            if state["simulate"]:
                message += L(" 沒有登記請假。", " No leave was recorded.")
            receipt.set_text(message)
            refresh()
            modal.close()

        async def compare():
            if state["busy"] or editor.saving or not current():
                return
            exclusions = ()
            if state["simulate"]:
                if state["person"] is None or state["day"] is None:
                    status.set_text(L("請明確選擇人員與日期。", "Select both a person and a date."))
                    return
                exclusions = ((state["person"],date.fromisoformat(state["day"])),)
            changes, locks = dict(editor.pending), editor.locks
            required = {seat.key for row in source.schedule.rows for seat in row.seats if seat.state is SeatState.REQUIRED}
            if state['scope'] == 'vacancies':
                editable = {cell.key for cell in source.cells if cell.state == 'vacant'}
            elif state['scope'] == 'day':
                editable = {key for key in required if key.duty_date.isoformat() == state['target_day']}
            elif state['scope'] == 'post':
                editable = {key for key in required if key.business.value == state['target_post']}
            else:
                editable = required
            if editable and editable <= manual:
                status.set_text(L('請返回更表，為所選當值手動選人。', 'Return to the roster to select prefects for these duties.'))
                return
            if not editable:
                status.set_text(L('所選範圍沒有需要調整的當值。可選擇其他日期、崗位或整份更表。',
                    'No duties to adjust in this scope. Choose another date, post or the whole roster.'))
                return
            state["busy"] = editor.saving = True
            compare_button.disable()
            simulation.props("inert")
            scope_controls.props('inert')
            results.clear()
            status.set_text(L("正在比較；不修改已儲存安排…", "Comparing without changing saved assignments…"))
            refresh()
            try:
                preview = await run.io_bound(lambda:workflow.dated_repair_preview(reviewed.schedule_id,
                    expected_version=reviewed.version,changes=changes,locks=locks,exclusions=exclusions,editable_keys=editable))
                if modal.is_deleted or not current():
                    return
                result = preview.result
                if result.proposals:
                    count = result.minimum_changes
                    if not count:
                        text = L("目前安排已符合條件，毋須改動。", "No changes needed.")
                    elif count == 1:
                        text = L("只需調整一席", "One duty to change")
                    else:
                        text = L(f"最少須調整 {count} 席", f"At least {count} duties to change")
                    if result.status == "search_limit":
                        text = L("以下是已找到的方案，可能還有其他選擇。", "More options may be available.")
                    status.set_text(text)
                    compare_button.set_visibility(False)
                    with results:
                        _show_options(source, preview, apply)
                else:
                    status.set_text(L("暫未找到方案，請縮小比較範圍再試。", "No options found yet. Try a smaller scope.")
                        if result.status == "search_limit" else L("仍有空缺。請核對可當值人選，或擴大調整範圍。", "Some duties remain open. Check availability or widen the scope."))
            except DraftLockError:
                if not modal.is_deleted:
                    status.set_text(L('原有鎖定或範圍外的安排與目前條件衝突。請核對鎖定，或擴大可調整範圍；尚未改動安排。',
                        'A locked or out-of-scope duty conflicts with current conditions. Review locks or widen the scope; no arrangements changed.'))
            except Exception as error:
                import logging
                logging.getLogger(__name__).warning("Repair preview failed (%s)",type(error).__name__)
                if not modal.is_deleted:
                    status.set_text(L("未能比較；請核對鎖定與模擬是否衝突、資料版本及連線。原修改保留。", "Comparison failed. Check locks against the scenario, data versions and connection. Page changes are retained."))
            finally:
                state["busy"] = editor.saving = False
                if not modal.is_deleted:
                    compare_button.enable()
                    simulation.props(remove="inert")
                    scope_controls.props(remove='inert')
                if not receipt.is_deleted:
                    refresh()
        compare_button = ui.button(L("比較方案", "Compare options"),on_click=compare).props("data-testid=repair-compare")
        ui.button(L("關閉，不套用", "Close without applying"),on_click=modal.close).props("flat")
    modal.on("hide",modal.delete)
    modal.open()
