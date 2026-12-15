"""Read-only CP and custom comparisons from the existing creation form."""
from dataclasses import replace

from nicegui import ui
from roster_core.activity_scenarios import ActivityScenarioSpec
from roster_core.policy_scenarios import ScenarioConflictError
from roster_policy import AssistAssignmentMode
from roster_policy.configurable import default_cp_policy

from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.components import dialog
from nicegui_app.ui.date_display import date_selection_text
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from nicegui_app.ui.policy_scenarios import (
    _table, install_scenario_styles, roster_table, table_html,
)
from nicegui_app.ui.roster_ui_common import L


def activity_specs(args, exceptions, *, baseline, operational_events=(), operational_calendar_versions=(),
                   assist_mode=AssistAssignmentMode.LEGACY_FIXED_WEEKDAY, history_multiplier=1.0):
    """Use the same chosen dates and exceptions for a new form's A and B."""
    reference, start, end, dates, leaves = args[:5]
    custom = args[5] if len(args) == 6 else None
    proposed = ActivityScenarioSpec(reference, start, end, dates, leaves=leaves,
        exceptions=exceptions, custom=custom, operational_events=operational_events,
        operational_calendar_versions=operational_calendar_versions, assist_mode=assist_mode, history_multiplier=history_multiplier)
    initial = baseline or default_cp_policy(**{
        f'f{index}_room': post.room for index, post in enumerate(reference.policy.businesses, 1)
    })
    return replace(proposed, reference=replace(reference, policy=initial)), proposed


def person_rows(result):
    following = {person.person_id: person for person in result.proposed_summary.people}
    def number(value):
        return '—' if value is None else f'{value:g}'
    rows = []
    for person in result.baseline_summary.people:
        other = following[person.person_id]
        if result.rule_mode == 'cp':
            detail = (number(person.existing_minutes), person.added_duties, person.added_minutes,
                      other.added_duties, other.added_minutes)
        else:
            detail = (number(person.existing_weight), person.added_duties, person.added_minutes,
                      number(person.added_weight), other.added_duties, other.added_minutes,
                      number(other.added_weight))
        rows.append((person.name, person.class_name, number(person.existing_duties), *detail))
    return rows


def render_activity_comparison(result):
    source = result.source
    if source is not None:
        kind = L('已發布更表', 'Published roster') if source.kind == 'published' else L('已保存草稿', 'Saved draft')
        ui.label(f'A · {kind} v{source.version}').classes('font-semibold').props('data-testid=activity-scenario-baseline')
    else:
        ui.label(L('A · 初始崗位設定', 'A · Initial post settings')).classes('font-semibold').props('data-testid=activity-scenario-baseline')
    ui.label(L('B · 本頁修改', 'B · Current form edits')).classes('font-semibold')
    a_dates, b_dates = result.baseline.schedule.dates, result.proposed.schedule.dates
    if a_dates == b_dates:
        ui.label(date_selection_text(a_dates)).style('white-space:pre-line').props('data-testid=activity-scenario-dates')
    else:
        for key, dates in (('A', a_dates), ('B', b_dates)):
            ui.label(f'{key}\n{date_selection_text(dates)}').style('white-space:pre-line').props(f'data-testid=activity-scenario-dates-{key.lower()}')
    measures = [
        (L('所需當值安排', 'Required duties'), 'required'),
        (L('已安排', 'Assigned'), 'assigned'),
        (L('缺額', 'Unfilled'), 'vacant'),
        (L('安排分鐘', 'Scheduled minutes'), 'total_minutes'),
    ]
    _table(table_html([L('比較項目', 'Measure'), 'A', 'B'],
                     [(label, getattr(result.baseline_summary, field), getattr(result.proposed_summary, field))
                      for label, field in measures], L('方案比較', 'Scenario comparison')), 'policy-scenario-summary')
    ui.label(L(f'A、B 共有 {result.changed_between_scenarios} 項安排不同。',
               f'A and B differ in {result.changed_between_scenarios} duties.')).props('data-testid=activity-scenario-difference')
    if source is not None:
        ui.label(L('既有負擔已扣除原更表，避免重複計算。',
                   'Existing workload excludes the original roster to avoid counting it twice.'))
        if any(getattr(source.plan, key, ()) for key in (
                'weekday_consents', 'retained_weekdays', 'occupancy_exceptions', 'assignment_exceptions')):
            ui.label(L('已獲個別批准的當值安排會保留；其餘按方案重新編排。',
                       'Individually approved duties are kept; other duties are rescheduled under each scenario.'))
    headers = [L('姓名', 'Name'), L('班別', 'Class'), L('既有次數', 'Existing duties')]
    if result.rule_mode == 'cp':
        headers += [L('既有分鐘', 'Existing minutes'), L('A 次數', 'A duties'), L('A 分鐘', 'A minutes'),
                    L('B 次數', 'B duties'), L('B 分鐘', 'B minutes')]
    else:
        headers += [L('既有加權負擔', 'Existing weighted load'),
                    L('A 次數', 'A duties'), L('A 分鐘', 'A minutes'), L('A 加權負擔', 'A weighted load'),
                    L('B 次數', 'B duties'), L('B 分鐘', 'B minutes'), L('B 加權負擔', 'B weighted load')]
    _table(table_html(headers, person_rows(result),
                     L('各方案的人員安排', 'Individual workload by scenario')), 'policy-scenario-people')
    for key, plan in (('A', result.baseline), ('B', result.proposed)):
        with ui.expansion(L(f'查看 {key} 方案更表', f'View scenario {key} roster')).classes('w-full').style('min-width:0;max-width:100%').props(f'data-testid=activity-scenario-roster-open-{key.lower()}'):
            ui.label(date_selection_text(plan.schedule.dates, language='en')).style('white-space:pre-line').props(
                f'data-testid=activity-scenario-roster-dates-{key.lower()}')
            _table(roster_table(plan, f'Scenario {key}'), f'policy-scenario-roster-{key.lower()}')


async def open_activity_scenarios(workflow, baseline, proposed, *, run_action,
                                  source_id=None, expected_version=None, default_rooms=False,
                                  return_focus_id=None):
    description = L('A 保留原有安排；B 按本頁修改重新編排。只作模擬，不儲存或發布。',
                    'A keeps the saved arrangements; B reschedules with these form edits. Simulation only; nothing is saved or published.') if source_id else L(
        'A 用初始崗位設定；B 用本頁修改。兩者採用相同的所選日期及個人不可當值記錄，只作模擬。',
        'A uses the initial post settings; B uses these form edits. Both use the same selected dates and personal unavailability. Simulation only.')
    with dialog(title=L('比較排更方案', 'Compare scheduling scenarios'), description=description,
                presentation='sheet', test_id='activity-scenarios-dialog') as modal:
        install_scenario_styles()
        with ui.column().classes('w-full').style('min-width:0;max-width:100%'):
            with ui.row().classes('w-full flex-wrap').style('position:sticky;top:0;z-index:4;background:var(--sy-surface,#fff);padding:8px 0;gap:8px'):
                retry = ui.button(L('重新比較', 'Compare again'), on_click=lambda: compare()).props('data-testid=activity-scenario-compare')
                ui.button(L('返回設定', 'Back to settings'), on_click=modal.close).props('outline data-testid=activity-scenario-close')
            if default_rooms and not source_id:
                ui.label(L('初始設定沒有房間，A、B 均採用本頁填寫的房間。',
                           'The initial settings had no rooms; both scenarios use the rooms entered here.'))
            status = ui.label().props('role=status aria-live=polite data-testid=activity-scenario-status')
            results = ui.column().classes('w-full').style('min-width:0;max-width:100%').props('data-testid=activity-scenario-results')
            async def compare():
                retry.disable()
                results.clear()
                status.set_text(L('正在比較排更方案…', 'Comparing scheduling scenarios…'))
                def calculate():
                    try:
                        publication_version = None
                        if source_id and source_id.startswith('DRAFT-'):
                            entries = workflow.dated_roster_summaries(draft_id=source_id,
                                mode='custom' if proposed.custom is not None else 'cp')
                            current = next((item for item in entries if item.draft_id == source_id), None)
                            if current is not None and current.publication_status == 'published':
                                publication_version = current.publication_version
                        return workflow.activity_scenario_preview(baseline, proposed, source_id=source_id,
                            expected_version=expected_version, expected_publication_version=publication_version)
                    except ScenarioConflictError as error:
                        return error.code
                    except WorkflowConflictError:
                        return 'stale_source'
                    except ValueError:
                        return 'invalid_scenario'
                result = await run_action(calculate)
                if modal.is_deleted:
                    return
                retry.enable()
                if result is _OPERATION_FAILED:
                    status.set_text(L('未能完成比較，可重試。本頁輸入保留。', 'The comparison could not finish. Try again; your inputs remain.'))
                    return
                if isinstance(result, str):
                    text = {
                        'stale_source': L('原更表或人員資料剛有更新。請重新比較；若版本已改，返回草稿重新開啟設定。本頁輸入保留。',
                                          'The roster or people have changed. Compare again; if the version changed, reopen settings from the draft. Your inputs remain.'),
                        'incompatible_constraints': L('修改與原更表的鎖定、個別批准或日期限制不相容。請返回調整設定，再比較。',
                                                     'The edits conflict with locked duties, individual approvals or date restrictions. Return to adjust the settings, then compare again.'),
                    }.get(result, L('未能按這組日期及規則生成方案。請返回核對設定；原輸入保留。',
                                    'These dates and rules could not produce scenarios. Return to review the settings; your inputs remain.'))
                    status.set_text(text)
                    return
                with results:
                    render_activity_comparison(result)
                status.set_text(L('比較完成；未建立或修改更表。', 'Comparison ready; no roster was created or changed.'))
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
    await compare()
    return modal
