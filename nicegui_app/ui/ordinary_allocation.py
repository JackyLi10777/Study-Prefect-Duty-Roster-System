"""Shared allocation controls; the enclosing policy form owns saving."""
from nicegui.element import Element
from nicegui_app.services.policy_form import allocation_form_values
from nicegui_app.ui.roster_ui_common import L, run_roster_action
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from nicegui_app.ui.person_labels import class_detail, person_options


PRIORITIES = {
    'workload': ('安排分值較少優先', 'Lower scheduled workload first'),
    'duties': ('安排次數較少優先', 'Fewer scheduled duties first'),
    'grade_ascending': ('年級由低至高', 'Lower forms first'),
    'grade_descending': ('年級由高至低', 'Higher forms first'),
    'longest_wait': ('距上次安排較久優先', 'Longest since last assignment first'),
    'mentoring_support': ('同崗師徒支援優先', 'Prefer mentoring at the same post'),
    'same_service_experience': ('同一服務的過往安排較多優先', 'More previous assignments in this service first'),
}


def allocation_label(key):
    return L(*PRIORITIES[key])


def allocation_scope_label(day):
    if day == -1:
        return L('整項服務', 'Whole service')
    weekdays = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
    return L('星期' + '一二三四五六日'[day], weekdays[day])


class OrdinaryAllocationSettings(Element, component='ordinary_allocation.js'):
    def __init__(self, allocation=None, *, values=None, on_change=None, custom_fields=False,
                 scoped_orders=None, field_index=None, workflow=None, capacity_input=None):
        super().__init__()
        self._props.update(initial=values if values is not None else allocation_form_values(allocation),
                           customFields=custom_fields,
                           initialOrders=scoped_orders, fieldIndex=field_index,
                           capacity=int(capacity_input.value) if capacity_input is not None and
                           str(capacity_input.value).isdigit() else 1, people=[], loading=False, loaded=False,
                           scopes=[dict(value=day, label=allocation_scope_label(day)) for day in range(-1, 7)]
                           if scoped_orders is not None else [],
                           choices=[dict(value=key, label=allocation_label(key)) for key in PRIORITIES])
        self._props['labels'] = dict(
            title=L('普通服務分配方式', 'Ordinary service allocation'),
            scope=L('適用範圍', 'Applies to'),
            scoped_enable=L('為此範圍另設分配方式', 'Set a different assignment method for this scope'),
            customised=L('已自訂', 'Custom'),
            method=L('分配方式', 'Assignment method'),
            ranked=L('按比較次序自動安排', 'Assign automatically by priority'),
            manual=L('手動選人', 'Select prefects manually'),
            fixed=L('固定人選', 'Fixed assignments'),
            rotation=L('名單輪值', 'Ordered rotation'),
            rotation_hint=L('按名單接續統計期內此服務的已發布安排。指定星期只計同一星期幾。遇到請假或衝突便順延。',
                            'Continue in list order from published assignments in the selected history window. A weekday rule uses that weekday’s history. Skip unavailable people.'),
            rotation_add=L('加入輪值人員', 'Add a rotation member'),
            rotation_minimum=L('請選擇至少兩位輪值人員。', 'Choose at least two rotation members.'),
            rotation_unavailable=L('名冊以外成員', 'Member outside the directory'),
            rotation_selected=L('已選人員', 'Selected member'),
            fixed_hint=L('未指定人選的當值照常自動安排。', 'Duties without a fixed member are assigned normally.'),
            backup_group=L('後備人選（選填）', 'Backup members (optional)'),
            backup_hint=L('固定人選未能當值時，依次使用此名單。人手仍不足時，可在更表另選合資格風紀。',
                          'Use this list in order when a fixed member is unavailable. Select an eligible prefect in the roster if the list runs out.'),
            backup_add=L('加入後備人選', 'Add a backup member'),
            fixed_duty=L('第 {n} 項固定人選', 'Fixed member for duty {n}'),
            fixed_empty=L('自動安排', 'Assign automatically'),
            fixed_unavailable=L('已指定人員，請核對名冊', 'Assigned member. Check the directory.'),
            fixed_people=L('載入人員名冊', 'Load member directory'),
            fixed_required=L('請至少選擇一位固定人員。', 'Choose at least one fixed member.'),
            fixed_capacity=L('請先移除超出人數的固定人選，或調整所需人數。', 'Remove fixed selections beyond staffing capacity or increase the required number.'),
            manual_hint=L('生成和自動補位時，這些當值留待你在更表選人。重新生成前可鎖定已選人員。',
                          'Choose prefects for these duties in the roster. Lock your selections before rebuilding to keep them.'),
            inherit_default=L('沿用普通服務的分配方式', 'Use the ordinary service allocation rules'),
            inherit_service=L('沿用整項服務的分配方式', 'Use the whole-service assignment method'),
            enable=L('自訂分配方式', 'Customise allocation'),
            default=L('沿用現有分配方式', 'Use the existing allocation rules'),
            priorities=L('比較次序', 'Priority order'),
            ordering=L('由上至下比較；上一項相同時，才比較下一項。',
                       'Compare from top to bottom; use the next criterion when tied.'),
            add=L('加入比較條件', 'Add criterion'),
            up=L('上移', 'Move up'), down=L('下移', 'Move down'), remove=L('移除', 'Remove'),
            criterion=L('第 {n} 項', 'Criterion {n}'),
            moved=L('已移至第 {n} 項', 'Moved to position {n}'),
            history=L('歷史統計範圍', 'History window'),
            year=L('本學年', 'This school year'), recent=L('最近若干週', 'Recent weeks'),
            weeks=L('週數（包括當值所在週）', 'Weeks, including the duty week'),
            week_limit=L('每人每週上限（選填）', 'Duties per person per week (optional)'),
            period_limit=L('每人統計期間上限（選填）', 'Duties per person in the history window (optional)'),
            limits=L('留空表示不加上限。上限計入期間內所有已發布安排（包括未來安排）及本草稿；主管安排亦計入，CP 另計。',
                     'Blank adds no limit. Limits count all published assignments in the selected period, including future assignments, plus this draft. Supervisor duties count; CP is separate.'),
            basis=L('歷史統計以當值日前的已發布安排為準。', 'Historical totals use published assignments before the duty date.'),
            mentoring=L('同日同崗同地點，優先安排需要支援的風紀與統計期內曾獲編此崗的同伴一起當值。',
                        'At the same post and location on the same day, pair a prefect needing support with a peer previously assigned there in the history window when possible.'),
            experience=L('同一服務的過往安排不計本草稿，亦扣除已記錄未當值的安排。',
                         'Previous assignments in the same service exclude this draft and duties recorded as not served.'),
            unknown=L('沒有上次安排日期表示資料不足，不等於從未當值。',
                      'No last-assignment date means insufficient history, not that the person has never served.'),
            week_error=L('請填寫 1 至 52 的整數。', 'Enter a whole number from 1 to 52.'),
            limit_error=L('請填寫正整數，或留空不加上限。', 'Enter a positive whole number, or leave blank for no extra limit.'),
        )
        if capacity_input is not None:
            def capacity_changed(event):
                value = str(event.value)
                if value.isdigit() and 1 <= int(value) <= 20:
                    self._props['capacity'] = int(value)
                    self.update()
            capacity_input.on_value_change(capacity_changed)
        if workflow is not None:
            async def load_fixed_people():
                if self._props['loading'] or self._props['loaded']:
                    return
                self._props.update(loading=True)
                self.update()
                people = await run_roster_action(lambda: workflow.cp_people_choices(only_assist=False))
                if self.is_deleted:
                    return
                self._props['loading'] = False
                if people is not _OPERATION_FAILED:
                    self._props.update(loaded=True, people=[dict(value=key, label=label) for key, label in person_options(
                        (person.person_id, person.name, class_detail(person.class_name, person.form)) for person in people).items()])
                self.update()
            self.on('loadPeople', load_fixed_people)
        if on_change:
            self.on('change', on_change)
