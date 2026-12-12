"""Read-only A/B scheduling comparison from the current policy editor."""
from datetime import date, timedelta
from html import escape
import json
import math

from nicegui import ui
from roster_core.policy_scenarios import ScenarioConflictError
from roster_core.policy_settings import PolicyVersionConflict
from roster_policy.configurable import row_for_seat
from nicegui_app.services.roster_presentation import roster_location_label
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.components import dialog
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from nicegui_app.ui.roster_ui_common import L


def scenario_inputs(values, year):
    """Validate the three visible fields before asking the scheduling service."""
    monday = date.fromisoformat(values['week'])
    weights = tuple(float(values[key]) for key in ('baseline', 'proposed'))
    if (monday.weekday() != 0 or monday < date(year, 9, 1)
            or monday + timedelta(days=4) > date(year + 1, 8, 31)):
        raise ValueError('week')
    if any(not math.isfinite(weight) or not .8 <= weight <= 2 for weight in weights):
        raise ValueError('weight')
    return monday, *weights


def table_html(headers, rows, caption):
    """Keep dynamic names and policy text as text, including in a read-only table."""
    text = lambda value: escape(str(value), quote=True)
    return ('<table><caption>' + text(caption) + '</caption><thead><tr>'
            + ''.join('<th scope="col">' + text(label) + '</th>' for label in headers)
            + '</tr></thead><tbody>'
            + ''.join('<tr>' + ''.join('<td>' + text(value) + '</td>' for value in row) + '</tr>' for row in rows)
            + '</tbody></table>')


def person_rows(comparison):
    proposed = {person.person_id: person for person in comparison.proposed_summary.people}
    rows = []
    for person in comparison.baseline_summary.people:
        other = proposed[person.person_id]
        history = ((other.existing_duties, f'{other.existing_weight:g}')
                   if separate_history_columns(comparison) else ())
        rows.append((person.name, person.class_name, person.existing_duties,
                     f'{person.existing_weight:g}', *history, person.added_duties, person.added_minutes,
                     f'{person.added_weight:g}', other.added_duties, other.added_minutes,
                     f'{other.added_weight:g}'))
    return rows


def separate_history_columns(comparison):
    return any(summary.history_before is not None
               for summary in (comparison.baseline_summary, comparison.proposed_summary))


def roster_table(draft, caption):
    days = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
    headers = ['Duty / Location'] + [f'{days[day.weekday()]} {day.day}/{day.month}' for day in draft.schedule.dates]
    cells = {cell.key: cell for cell in draft.cells}
    rows = []
    for row in draft.schedule.rows:
        title = roster_location_label(row.business, row.business_name, row.room, custom_display=row.custom_display)
        values = [title]
        seats = {seat.key.duty_date: seat for seat in row.seats}
        for day in draft.schedule.dates:
            seat = seats.get(day)
            cell = cells.get(seat.key) if seat else None
            if cell is None or cell.state == 'not_applicable':
                values.append('')
                continue
            content = cell.prefect_name if cell.state == 'assigned' else 'Unfilled' if cell.state == 'vacant' else 'Closed'
            actual = row_for_seat(draft.schedule, cell.key)
            detail = roster_location_label(actual.business, actual.business_name, actual.room, custom_display=actual.custom_display)
            if detail != title:
                content += '\n' + detail
            if cell.state == 'assigned':
                content += f'\n{actual.service.start}–{actual.service.end}'
            values.append(content)
        rows.append(values)
    return table_html(headers, rows, caption)


def _table(content, test_id):
    with ui.element('div').classes('sy-scenario-table w-full').style('min-width:0;max-width:100%;overflow-x:auto').props(
            f'tabindex=0 data-testid={test_id}'):
        ui.html(content, sanitize=False).classes('w-full')


def render_comparison(result):
    summaries = result.baseline_summary, result.proposed_summary
    ui.label(date_range_text(result.week_start, result.week_start + timedelta(days=4))).classes('font-semibold')
    metrics = [
        (L('所需當值安排', 'Required duties'), 'required'),
        (L('已安排', 'Assigned'), 'assigned'),
        (L('缺額', 'Unfilled'), 'vacant'),
        (L('安排分鐘', 'Scheduled minutes'), 'total_minutes'),
    ]
    if result.source is not None:
        metrics.append((L('較原更表改動的安排項目', 'Changed duties versus original roster'), 'changed'))
    _table(table_html([L('比較項目', 'Measure'), 'A', 'B'],
                     [(label, *[getattr(summary, field) if getattr(summary, field) is not None else '—'
                                for summary in summaries]) for label, field in metrics],
                     L('方案比較', 'Scenario comparison')), 'policy-scenario-summary')
    ui.label(L(f'A、B 共有 {result.changed_between_scenarios} 項安排不同。',
               f'A and B differ in {result.changed_between_scenarios} duties.')).props('data-testid=policy-scenario-difference')
    if result.source is not None:
        kind = L('已發布更表', 'Published roster') if result.source.kind == 'published' else L('草稿', 'Draft')
        ui.label(L(f'與原{kind} v{result.source.version} 比較。既有負擔已扣除這份更表，避免重複計算。',
                   f'Compared with {kind.lower()} v{result.source.version}. Existing workload excludes this roster to avoid counting it twice.'))
        original = result.source.plan
        if any((original.weekday_consents, original.retained_weekdays,
                original.occupancy_exceptions, original.assignment_exceptions)):
            ui.label(L('已獲個別批准的當值安排會保留；其餘按方案重新編排。',
                       'Individually approved duties are kept; other duties are rescheduled under each scenario.')).props(
                           'data-testid=policy-scenario-retained-arrangements')
    ui.label(L('每人安排', 'Individual workload')).classes('font-semibold')
    separate = separate_history_columns(result)
    if separate:
        for name, summary in zip(('A', 'B'), summaries):
            if summary.history_before is None:
                text = L(f'{name} 既有安排：沿用原有累積統計。', f'{name} existing assignments: existing cumulative totals.')
            else:
                period = (date_range_text(summary.history_start, summary.history_before-timedelta(days=1))
                          if summary.history_start < summary.history_before else
                          L('本期尚無過往日期', 'No earlier dates in this period'))
                text = L(f'{name} 既有安排統計：{period}', f'{name} existing assignment window: {period}')
            ui.label(text).props(f'data-testid=policy-scenario-history-{name.lower()}')
        ui.label(L('既有分值未乘歷史倍率；排表會按每個當值日的生效規則更新比較。',
                   'Existing points are shown before the history multiplier; scheduling compares each duty date using its effective rules.'))
    history_headers = ([L('A 既有次數', 'A existing duties'), L('A 既有分值', 'A existing points'),
                        L('B 既有次數', 'B existing duties'), L('B 既有分值', 'B existing points')]
                       if separate else [L('既有次數', 'Existing duties'), L('既有加權負擔', 'Existing weighted load')])
    _table(table_html([
        L('姓名', 'Name'), L('班別', 'Class'), *history_headers,
        L('A 新增次數', 'A added duties'), L('A 新增分鐘', 'A added minutes'),
        L('A 新增加權負擔', 'A added weighted load'),
        L('B 新增次數', 'B added duties'), L('B 新增分鐘', 'B added minutes'),
        L('B 新增加權負擔', 'B added weighted load'),
    ], person_rows(result), L('本次模擬新增的當值安排', 'Duties added by this simulation')), 'policy-scenario-people')
    for key, draft in (('A', result.baseline), ('B', result.proposed)):
        with ui.expansion(L(f'查看 {key} 方案更表', f'View scenario {key} roster')).classes('w-full').style('min-width:0;max-width:100%'):
            _table(roster_table(draft, f'Scenario {key}'), f'policy-scenario-roster-{key.lower()}')


def install_scenario_styles():
    ui.add_css('''.sy-scenario-table table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
    .sy-scenario-table th,.sy-scenario-table td{padding:10px 12px;text-align:left;white-space:pre-line;vertical-align:top;border-bottom:1px solid var(--sy-line)}
    .sy-scenario-table th{font-weight:600;background:var(--sy-ground)}
    .sy-scenario-table caption{text-align:left;padding:8px 0;color:var(--sy-muted)}
    [data-testid=policy-scenario-summary] th:not(:first-child),[data-testid=policy-scenario-summary] td:not(:first-child){white-space:nowrap;word-break:normal;text-align:right;width:4rem}
    [data-testid=policy-scenario-people] table,[data-testid^=policy-scenario-roster-] table{min-width:780px}
    [data-testid=policy-scenario-people]{max-height:min(55vh,480px);overflow:auto!important}
    [data-testid=policy-scenario-people] table{width:max-content;min-width:100%}
    [data-testid=policy-scenario-people] th,[data-testid=policy-scenario-people] td{white-space:nowrap;word-break:normal}
    [data-testid=policy-scenario-people] th{position:sticky;top:0;z-index:2}
    [data-testid=policy-scenario-people] th:first-child{left:0;z-index:3}
    [data-testid=policy-scenario-people] td:first-child{position:sticky;left:0;z-index:1;background:var(--sy-surface,#fff);box-shadow:1px 0 0 var(--sy-line)}
    [data-testid^=policy-scenario-roster-]{max-height:min(55vh,480px);overflow:auto!important}
    [data-testid^=policy-scenario-roster-] table{width:max-content;min-width:100%}
    [data-testid^=policy-scenario-roster-] th,[data-testid^=policy-scenario-roster-] td{white-space:pre;word-break:normal}
    [data-testid^=policy-scenario-roster-] th{position:sticky;top:0;z-index:2}
    [data-testid^=policy-scenario-roster-] th:first-child,[data-testid^=policy-scenario-roster-] td:first-child{width:200px;min-width:180px;max-width:200px;white-space:normal;overflow-wrap:break-word}
    [data-testid=policy-scenarios-dialog] .sy-dialog,[data-testid=activity-scenarios-dialog] .sy-dialog{width:min(1100px,calc(100vw - 32px));max-width:1100px}
    [data-testid=policy-scenarios-dialog] .sy-dialog-content,[data-testid=activity-scenarios-dialog] .sy-dialog-content{min-width:0;max-width:100%}
    .sy-scenario-table:focus-visible{outline:2px solid var(--sy-focus);outline-offset:-2px}''')


def open_policy_scenarios(workflow, base, proposed, *, run_action, week_start=None, return_focus_id=None):
    first, last = date(base.year_start, 9, 1), date(base.year_start + 1, 8, 31)
    first_monday = first + timedelta(days=(-first.weekday()) % 7)
    last_monday = last - timedelta(days=4)
    last_monday -= timedelta(days=last_monday.weekday())
    initial = min(last_monday, max(first_monday, date.today() - timedelta(days=date.today().weekday())))
    if (type(week_start) is date and week_start.weekday() == 0
            and first_monday <= week_start <= last_monday):
        initial = week_start
    with dialog(title=L('比較排班方案', 'Compare scheduling scenarios'),
                description=L('A 使用當週生效規則；B 將本頁未保存設定假設套用整週。只作模擬，不儲存或發布。',
                              'A uses the rules effective that week; B applies this form’s unsaved settings to the whole week. Simulation only; nothing is saved or published.'),
                presentation='sheet', test_id='policy-scenarios-dialog') as modal:
        install_scenario_styles()
        with ui.column().classes('w-full').style('min-width:0;max-width:100%'):
            selected = ui.input(L('當週星期一', 'Week commencing Monday'), value=initial.isoformat()).props(
                f'type=date min={first_monday.isoformat()} max={last_monday.isoformat()} data-testid=policy-scenario-week').classes('w-full')
            with ui.row().classes('w-full flex-wrap').style('gap:12px'):
                a = ui.number(L('A 歷史負擔權重', 'A history weight'), value=1.0, min=.8, max=2, step=.1).classes('grow').style('min-width:0;flex-basis:150px').props('data-testid=policy-scenario-a-weight')
                b = ui.number(L('B 歷史負擔權重', 'B history weight'), value=1.0, min=.8, max=2, step=.1).classes('grow').style('min-width:0;flex-basis:150px').props('data-testid=policy-scenario-b-weight')
            with ui.row().classes('w-full flex-wrap').style('position:sticky;top:0;z-index:4;background:var(--sy-surface,#fff);padding:8px 0;gap:8px'):
                check = ui.button(L('比較方案', 'Compare scenarios'), on_click=lambda: compare()).props('data-testid=policy-scenario-compare')
                ui.button(L('返回設定', 'Back to settings'), on_click=modal.close).props('outline data-testid=policy-scenario-close')
            status = ui.label().props('role=status aria-live=polite data-testid=policy-scenario-status')
            results = ui.column().classes('w-full').style('min-width:0;max-width:100%').props('data-testid=policy-scenario-results')
            def changed():
                if results.default_slot.children:
                    results.clear()
                    status.set_text(L('日期或權重已修改，請重新比較。', 'The week or weight has changed. Compare again.'))
            for field in (selected, a, b):
                field.on_value_change(changed)
            def busy(value):
                for field in (selected, a, b, check):
                    field.set_enabled(not value)
            async def compare():
                busy(True)
                results.clear()
                try:
                    values = await ui.run_javascript('''(ids => Object.fromEntries(Object.entries(ids).map(([key,id]) => {
                      const root=document.getElementById('c'+id);return [key,(root.matches('input')?root:root.querySelector('input')).value];
                    })))(''' + json.dumps(dict(week=selected.id, baseline=a.id, proposed=b.id)) + ')')
                    monday, weight_a, weight_b = scenario_inputs(values, base.year_start)
                except (ValueError, TypeError, TimeoutError):
                    if not modal.is_deleted:
                        status.set_text(L('請選本學年內完整一週的星期一，權重須介乎 0.8 至 2。', 'Choose a Monday whose full week is within this school year, and weights from 0.8 to 2.'))
                        busy(False)
                    return
                if modal.is_deleted:
                    return
                status.set_text(L('正在比較排班方案…', 'Comparing scheduling scenarios…'))
                def calculate():
                    try:
                        return workflow.policy_scenario_preview(base.year_start, proposed, monday,
                            expected_revision=base.revision, history_multiplier=weight_a, proposed_history_multiplier=weight_b)
                    except PolicyVersionConflict:
                        return 'revision_changed'
                    except ScenarioConflictError as error:
                        return error.code
                    except WorkflowConflictError:
                        return 'stale_inputs'
                    except ValueError:
                        return 'invalid_scenario'
                result = await run_action(calculate)
                if modal.is_deleted:
                    return
                busy(False)
                if result is _OPERATION_FAILED:
                    status.set_text(L('未能完成比較，可重試。', 'The comparison could not finish. Try again.'))
                    return
                if result == 'revision_changed':
                    status.set_text(L('已保存規則有更新，請返回核對本頁設定後重新讀取學年。', 'Saved rules have changed. Return to review your edits, then reload the school year.'))
                    return
                if result == 'stale_inputs':
                    status.set_text(L('人員或當值安排剛有更新，請重新比較。',
                                      'People or duty arrangements have just changed. Compare again.'))
                    return
                if result == 'ambiguous_source':
                    status.set_text(L('本週有多份常規更表，未能確定要保留哪份安排。請選另一週，或先在草稿與歷史整理重複更表。',
                                      'This week has more than one regular roster. Choose another week, or resolve duplicate rosters in Drafts and history first.'))
                    return
                if result == 'incompatible_constraints':
                    status.set_text(L('原更表的鎖定、個別安排或例外不能套用這組規則。請返回調整設定，或先在原更表核對這些安排，再比較。',
                                      'Existing locked assignments, individual choices or exceptions cannot be kept under these rules. Adjust the settings, or review those arrangements in the original roster, then compare again.'))
                    return
                if result == 'invalid_scenario':
                    status.set_text(L('這組規則或當週安排未能生成方案。可修改日期或返回調整設定再比較。', 'These rules or the selected week could not produce scenarios. Change the week or return to adjust the settings.'))
                    return
                results.clear()
                with results:
                    render_comparison(result)
                status.set_text(L('比較完成；本頁設定保留。', 'Comparison ready; your editor inputs remain.'))
    def closed():
        modal.delete()
        if return_focus_id is not None:
            ui.run_javascript(f"document.getElementById('c{return_focus_id}')?.focus({{preventScroll:true}})")
    modal.on('hide', closed)
    modal.on('keydown', modal.close, js_handler="""event => {
      if (event.key !== 'Escape' || event.isComposing) return;
      event.preventDefault(); event.stopPropagation(); emit();
    }""")
    modal.open()
    return modal
