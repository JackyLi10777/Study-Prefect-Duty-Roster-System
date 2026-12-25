"""Explain the exact policy attached to a duty in Head's editing context."""
from datetime import date
from roster_core.assist_seats import plan_rotation
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.supervisor_summary import friday_criteria, friday_method
from roster_core.dated_draft import WeeklyDraft
from roster_policy.configurable import BusinessId, row_for_seat

from nicegui_app.ui.ordinary_allocation import allocation_label, allocation_scope_label
from nicegui_app.ui.roster_ui_common import L


def duty_rule_details(plan, key, *, people=()):
    reference = next((ref for day, ref in getattr(plan, 'effective_policies', ()) if day == key.duty_date),
                     plan.policy_ref)
    policy = reference.policy
    rotation = plan_rotation(plan, key.duty_date) if key.business is BusinessId.ASSIST_IN_CHARGE else None
    rows = [{'label': L('規則版本', 'Rule version'), 'value': f'v{reference.revision}'}]
    names = {person.id: person.name for person in (*plan.people, *people)}

    def add(label, value):
        rows.append({'label': label, 'value': value})

    def names_for(identities):
        return ' → '.join(names.get(identity, L('名冊以外人員', 'Member outside the directory'))
                          for identity in identities)

    cell = next((item for item in plan.cells if item.key == key), None)
    events = getattr(plan, 'operational_events', ())
    if events:
        service = row_for_seat(plan.schedule, key).service
        affecting = [event.name + (f' · {event.window.start}–{event.window.end}' if event.window else '')
                     for event in events if event.start <= key.duty_date <= event.end
                     and event.closes_service(key.business, service)]
        if affecting:
            add(L('停開日程', 'Calendar closures'), ' / '.join(affecting))
    generation = plan.ordinary_generation if isinstance(plan, WeeklyDraft) else plan.cp_generation
    original = next((item for item in generation.selections if item.seat == key), None) if generation is not None else None
    supervisor = next((item for item in getattr(plan, 'supervisor_generation', ()) if item.choice.seat == key), None)
    if supervisor is not None:
        original = supervisor.choice
    if original is not None:
        add(L('生成時人選', 'Generated assignee'), original.name)
        if supervisor is not None:
            method = (friday_method(rotation.friday_priorities) if supervisor.basis == 'friday_rotation' else L(*{
                'fixed_rule': ('主管固定人選', 'Fixed supervisor'),
                'weekday': ('主管固定星期編排', 'Fixed weekday supervisor allocation'),
                'flexible': ('主管彈性編排', 'Flexible supervisor allocation'),
                'substitute': ('主管替補', 'Supervisor substitution'),
                'daily_fixed': ('每日指定人選', 'Daily fixed selection'),
                'daily_random': ('每日隨機選人', 'Daily random selection'),
            }[supervisor.basis]))
            add(L('生成方式', 'Generation method'), method)
            if supervisor.basis == 'friday_rotation':
                fridays, duties = next(((fridays, total) for person, fridays, total, _ in plan.supervisor_history
                                        if person == original.person_id), (0, 0))
                add(L('編排前主管次數', 'Supervisor duties before allocation'),
                    L(f'星期五 {fridays} 次 · 合共 {duties} 次', f'{fridays} Fridays · {duties} total'))
        if original.position is not None:
            position, count = original.position, original.candidate_count
            add(L('生成時順位', 'Generation priority'),
                L(f'第 {position} 位 · 當日此崗位可選 {count} 人', f'{position} of {count} eligible for that post on the day')
                if original.activity_totals is not None else
                L(f'第 {position} 位 · 當時可選 {count} 人', f'{position} of {count} eligible at that step'))
        if original.activity_totals is not None:
            minutes, duties = original.activity_totals
            add(L('編排前 CP 服務', 'CP service before allocation'),
                L(f'{minutes} 分鐘 · {duties} 次', f'{minutes} min · {duties} duties'))
        if original.position is not None and original.position > 1:
            add(L('生成時取捨', 'Generation decision'),
                L('按同日各崗位的人手配對後採用。', 'Selected after matching eligible members to duties on the same day.')
                if original.activity_totals is not None else
                L('按整份更表的條件核對後採用。', 'Selected after checking the constraints of the whole roster.'))
        if supervisor is None and not generation.complete:
            add(L('生成情況', 'Generation outcome'),
                L('當時仍有自動分配的空缺待核對。', 'Some automatic duties remained unfilled for review.'))
        if cell is not None and cell.prefect_id != original.person_id:
            add(L('其後安排', 'Later assignment'), L('目前安排已調整。', 'The current assignment has changed.'))

    reason = cell.reason if cell is not None and cell.state == 'vacant' else None
    vacancy = {
        'manual_assignment': ('請為這項當值選人。', 'Select a prefect for this duty.'),
        'fixed_assignment': ('請核對固定及後備人選，或選擇其他合資格風紀。', 'Review the fixed and backup choices or select another eligible prefect.'),
        'rotation_assignment': ('請核對輪值人員，或選擇其他合資格風紀。', 'Review the rotation group or select another eligible prefect.'),
        'no_eligible_person': ('請核對當日可當值情況及資格。', 'Review availability and eligibility for this date.'),
        'constraints_require_review': ('請核對同日、相鄰日及其他當值安排。', 'Review duties on the same and adjacent dates.'),
        'search_limit': ('自動編排已達搜尋上限。可選人或比較補位方案。', 'Generation reached its search limit. Select a prefect or compare repair options.'),
    }
    if reason in vacancy:
        add(L('待處理', 'Next action'), L(*vacancy[reason]))

    if not isinstance(plan, WeeklyDraft):
        method = L('CP 分配', 'CP allocation')
        add(L('編排依據', 'Allocation criteria'),
            L('服務分鐘較少優先，再比較安排次數。', 'Lower service minutes first, followed by fewer duties.'))
    elif key.business is BusinessId.ASSIST_IN_CHARGE:
        choice = next((item for item in plan.assist_choices if item.seat == key and item.status == 'active'), None)
        post = next(item for item in policy.businesses if item.business == key.business)
        owner = next((person for day, seat, person in post.assist_owners
                      if (day, seat) == (key.duty_date.weekday(), key.seat_index)), None)
        if choice is not None:
            method = L('每日指定人選', 'Daily fixed selection') if choice.mode == 'fixed' else L('每日隨機選人', 'Daily random selection')
            if choice.person_id:
                add(L('本日人選', 'Selected member'), names_for((choice.person_id,)))
        elif rotation is not None and key.duty_date.weekday() == 4:
            method = friday_method(rotation.friday_priorities)
            add(L('輪值名單', 'Rotation group'), names_for(rotation.friday_order))
            add(L('比較次序', 'Priority order'), friday_criteria(rotation.friday_priorities))
        elif owner:
            method = L('主管固定人選', 'Fixed supervisor')
            add(L('固定人選', 'Fixed member'), names_for((owner,)))
            if rotation is not None and rotation.preferred_substitute:
                add(L('優先替補', 'Preferred substitute'), names_for((rotation.preferred_substitute,)))
            if rotation is not None and rotation.fallback_groups:
                add(L('後備組別', 'Backup groups'), ' / '.join(names_for(group) for group in rotation.fallback_groups))
        else:
            method = (L('主管固定星期', 'Fixed weekdays for supervisor')
                      if plan.assist_mode.value == 'legacy_fixed_weekday' else L('主管彈性編排', 'Flexible supervisor allocation'))
    else:
        weekday = key.duty_date.weekday()
        scope, order = policy.scoped_assignment(key.business, weekday)
        fixed = policy.fixed_candidates(key)
        rotation = policy.ordered_allocation(key)
        settings = policy.allocation_for(key.business, weekday)
        if fixed:
            method = L('固定人選', 'Fixed assignment')
            add(L('固定人選', 'Fixed member'), names_for(fixed[:1]))
            if fixed[1:]:
                add(L('後備次序', 'Backup order'), names_for(fixed[1:]))
        elif rotation is not None:
            method = L('名單輪值', 'Ordered rotation')
            add(L('輪值名單', 'Rotation group'), names_for(rotation[1]))
        elif policy.requires_manual_assignment(key.business, weekday):
            method = L('手動選人', 'Manual selection')
        else:
            method = L('按比較次序分配', 'Allocate by priority') if settings is not None else L('一般公平分配', 'Standard fair allocation')
        if order is not None:
            add(L('適用範圍', 'Applies to'), allocation_scope_label(scope))
        if settings is not None and not fixed and rotation is None and order != 'manual':
            add(L('比較次序', 'Priority order'), ' → '.join(allocation_label(item) for item in settings.priorities))
        if settings is not None or rotation is not None:
            history = (L(f'最近 {settings.rolling_weeks} 週', f'Last {settings.rolling_weeks} weeks')
                       if settings is not None and settings.history_window == 'rolling_weeks' else L('本學年', 'This school year'))
            add(L('歷史統計範圍', 'History window'), history)
        if settings is not None:
            if settings.max_duties_per_week is not None:
                add(L('每人每週上限', 'Weekly duties per person'), str(settings.max_duties_per_week))
            if settings.max_duties_per_period is not None:
                add(L('統計期上限', 'History-window limit'),
                    L(f'{settings.max_duties_per_period} 次／人', f'{settings.max_duties_per_period} duties per person'))
        post = next(item for item in policy.businesses if item.business == key.business)
        if post.eligibility is None:
            add(L('當值資格', 'Duty eligibility'), L('導學風紀員', 'Study Prefects'))
        else:
            from nicegui_app.ui.policy_settings import field_value
            add(L('當值資格', 'Duty eligibility'), field_value('eligibility', post.eligibility, people=names))
        if post.training_required:
            add(L('培訓', 'Training'), L('須有當值日有效的培訓紀錄', 'Valid training required on the duty date'))
    return {'method': method, 'rows': rows}


def render_duty_rule_details(plan, key, *, people=(), test_id, title=None):
    from nicegui import ui

    rules = duty_rule_details(plan, key, people=people)
    summary = title or f"{L('適用規則', 'Applicable rules')} · {rules['method']}"
    with ui.expansion(summary).classes('w-full').props(f'data-testid={test_id}') as panel:
        if title:
            ui.label(rules['method']).classes('text-sm font-semibold')
        for row in rules['rows']:
            with ui.row().classes('w-full gap-2 items-baseline'):
                ui.label(row['label']).classes('text-sm shrink-0')
                ui.label(row['value']).classes('text-sm grow basis-32 min-w-0 break-words')
    return panel


def candidate_metric_text(facts):
    labels = {
        'workload': ('排序分值', 'Ranking points'), 'duties': ('排序次數', 'Duties used for ranking'),
        'past_points': ('過往安排分值', 'Previous assignment points'),
        'past_duties': ('過往安排次數', 'Previous assignments'),
        'same_service_experience': ('同一服務已發布次數', 'Published duties in this service'),
        'friday_duties': ('星期五次數', 'Friday duties'), 'supervisor_duties': ('主管總次數', 'Supervisor duties'),
    }
    output = []
    for metric, value in facts:
        if metric == 'mentoring_support':
            output.append(L('同崗師徒支援優先', 'Mentoring match at this post'))
        elif metric == 'fixed_priority':
            output.append(L('固定人選', 'Fixed member') if value == 0 else L(f'第 {value} 位後備', f'Backup {value}'))
        elif metric == 'last_friday':
            if value:
                day = date.fromordinal(value)
                output.append(L('上次星期五', 'Last Friday duty') + ' ' + date_range_text(day, day))
            else:
                output.append(L('未有星期五紀錄', 'No Friday duty on record'))
        elif metric == 'rotation_priority':
            output.append(L(f'本次輪值次序 {value}', f'Rotation priority {value}') if value is not None
                          else L('名單外合資格人選', 'Eligible outside the rotation group'))
        elif value is not None:
            output.append(f'{L(*labels[metric])} {value:g}')
    return ' · '.join(output)
