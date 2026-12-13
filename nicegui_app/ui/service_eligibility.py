"""Shared local eligibility controls; the enclosing versioned form owns saving."""
from nicegui.element import Element
from nicegui_app.ui.roster_ui_common import L, run_roster_action
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from nicegui_app.ui.person_labels import class_detail, person_options


class ServiceEligibility(Element, component='service_eligibility.js'):
    def __init__(self, values, workflow=None, *, on_change=None, field_index=None, roles_only=False, manage_training=False):
        super().__init__()
        self._props.update(initial={
            'enabled': values.get('eligibility_enabled', False),
            'roles': values.get('eligible_roles', ['study_prefect']),
            'included_ids': values.get('eligible_members', []),
            'excluded_ids': values.get('excluded_members', []),
            'training_required': values.get('training_required', False),
            'training_records': values.get('training_records', []),
        }, people=[], loaded=False, loading=False, error='', fieldIndex=field_index, rolesOnly=roles_only,
           manageTraining=manage_training)
        self._props['labels'] = dict(
            title=L('當值資格', 'Duty eligibility'),
            customise=L('自訂這項服務的當值資格', 'Customise eligibility for this service'),
            default=L('沿用預設：導學風紀員', 'Default: Study Prefects'),
            roles=L('合資格職務', 'Eligible roles'),
            study=L('導學風紀員', 'Study Prefect'), assist=L('助理首席導學風紀員', 'Assistant Head Study Prefect'),
            people=L('選擇個別人員', 'Choose individual members'),
            include=L('另外加入的人員', 'Additional eligible members'), exclude=L('排除的人員', 'Excluded members'),
            scope=L('可按職務或指定人員選擇；排除名單優先。可當值日、請假及撞期限制仍適用。',
                    'Select roles or named members; exclusions take precedence. Availability, leave and conflicts still apply.'),
            empty=L('目前沒有人符合資格；生成時會留下待安排的當值。',
                    'Nobody is eligible with this selection; generated duties will remain unfilled.'),
            unavailable=L('名冊以外成員，請重新選擇', 'Outside the current directory; choose again'),
            conflict=L('同一人不能同時加入及排除，請調整其中一項。', 'A member cannot be both included and excluded. Adjust one selection.'),
            training=L('培訓要求與紀錄', 'Training requirement and records'),
            trainingRequired=L('需要完成此服務培訓', 'Require training for this service'),
            trainingHelp=L('按當值日核對。留空到期日表示持續有效。', 'Checked on the duty date. Leave expiry blank for an ongoing record.'),
            trainingEmpty=L('目前沒有培訓紀錄。', 'No training records yet.'),
            trainingPerson=L('完成培訓的人員', 'Trained member'),
            trainingCompleted=L('完成日期', 'Completion date'),
            trainingExpires=L('到期日（選填）', 'Expiry date (optional)'),
            trainingAdd=L('加入培訓紀錄', 'Add training record'),
            trainingRemove=L('移除紀錄', 'Remove record'),
            trainingInvalid=L('請選擇人員並核對日期；同一人的培訓有效期不可重疊。',
                              'Select a member and check the dates. One member’s training periods cannot overlap.'),
            trainingOngoing=L('持續有效', 'Ongoing'),
        )
        async def load_people():
            if self._props['loading'] or self._props['loaded'] or workflow is None:
                return
            self._props.update(loading=True, error=''); self.update()
            people = await run_roster_action(lambda: workflow.cp_people_choices(only_assist=False))
            if self.is_deleted:
                return
            self._props['loading'] = False
            if people is _OPERATION_FAILED:
                self._props['error'] = L('未能讀取名冊，已選內容保留；可重試。', 'Directory unavailable. Selections are retained; try again.')
            else:
                self._props.update(loaded=True, people=[dict(value=key, label=label) for key, label in person_options(
                    (p.person_id, p.name, class_detail(p.class_name, p.form)) for p in people).items()])
            self.update()
        self.on('loadPeople', load_people)
        if on_change:
            self.on('change', on_change)
