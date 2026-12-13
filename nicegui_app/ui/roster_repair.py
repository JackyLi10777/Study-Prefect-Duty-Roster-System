"""Lazy proposal comparison; applying stages one undoable page edit, not a save."""
import hashlib
from datetime import date

from nicegui import run, ui
from roster_core.schedule_draft import encode_draft
from roster_core.dated_draft import DraftLockError, WeeklyDraft
from roster_core.assist_seats import plan_policy
from roster_policy.configurable import SeatState, row_for_seat
from nicegui_app.ui.components import dialog
from nicegui_app.ui.business_labels import display_business_name
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.date_display import date_range_text


def open_repair(workflow, editor, receipt, refresh):
    if editor.saving or editor.recovery_pending:
        return
    reviewed, generation = editor.snapshot, editor.generation
    source = editor.preview
    manual = {cell.key for cell in source.cells if cell.state in {"assigned", "vacant"}
              and isinstance(source, WeeklyDraft) and plan_policy(source, cell.key.duty_date).requires_manual_assignment(
                  cell.key.business, cell.key.duty_date.weekday())}
    with dialog(title=L("修補／比較方案", "Repair / compare proposals"),
                description=L("保留鎖定的當值安排，比較需要較少改動的補位方案。", "Compare options that fill vacancies with the fewest changes, keeping locked assignments."),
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
            ui.select({row.business.value:display_business_name(row.business,row.business_name,custom_display=row.custom_display)
                       for row in source.schedule.rows}, value=state['target_post'], label=L('崗位', 'Post'),
                on_change=lambda e:change_simulation(target_post=e.value)).classes('w-full').props(
                    'data-testid=repair-scope-post').bind_visibility_from(state,'scope',backward=lambda value:value=='post')
            ui.label(L('保留範圍外的安排及原有鎖定。', 'Keep duties outside this scope and existing locks.')).classes('text-sm')
            if manual:
                ui.label(L('手動選人的當值請在更表處理。', 'Select prefects for manual duties in the roster.')).classes('text-sm')
        with ui.expansion(L("模擬一位風紀某日未能當值", "What if someone is unavailable? (not a leave record)")).classes("w-full") as simulation:
            form = ui.column().classes("w-full")
        def mount(event):
            if not event.value or state["mounted"]:
                return
            state["mounted"] = True
            with form:
                ui.checkbox(L("本次比較加入模擬限制", "Include this simulated restriction"), on_change=lambda e:change_simulation(simulate=bool(e.value)))
                ui.select({p.id:p.name for p in source.people},with_input=True,label=L("人員", "Person"),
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
            digest = hashlib.sha256(encode_draft(editor.preview).encode("utf-8")).hexdigest()
            if digest != preview.result.source_digest:
                status.set_text(L("原安排已改變，請重新比較。", "The source changed. Compare again."))
                return
            changes = {change.key:change.after.prefect_id for change in proposal.changes}
            candidates = tuple(p for p in proposal.draft.people if p.id in changes.values())
            try:
                editor.stage_changes(changes,candidates=candidates)
            except ValueError:
                status.set_text(L("方案已不符合本頁安排；修改保留，請重新比較。", "This proposal no longer fits the page. Changes are retained; compare again."))
                return
            receipt.set_text(L("方案已帶入本頁，尚未儲存；模擬限制不會新增正式請假。", "Proposal staged, not saved. Simulated restrictions do not create official leave."))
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
                    text = L(f"找到 {len(result.proposals)} 個方案。最少須調整 {result.minimum_changes} 項當值安排。",
                             f"Found {len(result.proposals)} proposals; minimum {result.minimum_changes} changed seats.")
                    if result.status == "search_limit":
                        text += L(" 可能仍有其他方案。", " Other options may be available.")
                    status.set_text(text)
                    compare_button.set_visibility(False)
                else:
                    status.set_text(L("暫未找到方案。可縮小模擬範圍，或保留適合的鎖定後再試。", "No option found so far. Narrow the scenario or retain suitable locks and try again.")
                        if result.status == "search_limit" else L("所選範圍內無法排滿。可調整可當值人選，或擴大可調整範圍後再比較。", "This scope cannot be filled. Review available people or widen the scope and compare again."))
                with results:
                    for index, proposal in enumerate(result.proposals,1):
                        with ui.column().classes("w-full border-t pt-3 gap-2"):
                            ui.label(L(f"方案 {index} · {len(proposal.changes)} 項改動", f"Proposal {index} · {len(proposal.changes)} changes")).classes("font-semibold")
                            with ui.column().classes("w-full overflow-y-auto").style("max-height:280px"):
                                for change in proposal.changes:
                                    row = row_for_seat(source.schedule, change.key)
                                    place = display_business_name(row.business,row.business_name,custom_display=row.custom_display)
                                    if row.room:
                                        place += ' · ' + row.room
                                    if sum(other.business == row.business for other in source.schedule.rows) > 1:
                                        place += L(f' · 第 {row.seat_index} 項', f' · Duty {row.seat_index}')
                                    ui.label(f"{date_range_text(change.key.duty_date,change.key.duty_date)} · {place}").classes("text-sm")
                                    ui.label(f"{change.before.prefect_name or L('空缺','Vacant')} → {change.after.prefect_name}").classes("break-words")
                            if proposal.changes:
                                ui.button(L(f"套用方案 {index} 到本頁", f"Stage proposal {index}"),on_click=lambda p=proposal:apply(preview,p)).props(f"outline data-testid=repair-apply-{index}")
                            else:
                                ui.label(L("目前安排已符合條件，毋須改動。", "The current roster already meets these constraints."))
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
        compare_button = ui.button(L("比較最多三個方案", "Compare up to three proposals"),on_click=compare).props("data-testid=repair-compare")
        ui.button(L("關閉，不套用", "Close without applying"),on_click=modal.close).props("flat")
    modal.on("hide",modal.delete)
    modal.open()
