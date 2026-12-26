"""Lazy school-year controls over the existing versioned policy workflow."""
from datetime import date
import inspect
import json
import logging
from uuid import uuid4

from nicegui import ui

from roster_core.policy_settings import PolicyNotFound
from roster_policy.configurable import FRIDAY_FAIR_ORDER
from nicegui_app.services.policy_form import policy_form_values, policy_from_form
from nicegui_app.access_context import AccessMode
from nicegui_app.ui.components import dialog
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.roster_context import navigate_to
from nicegui_app.ui.roster_ui_common import clear_command_reference, show_command_reference
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _run_with_progress, set_settings_dirty
from nicegui_app.ui.business_labels import business_label


def L(zh, en):
    return en if current_locale() == "en" else zh


FIELD_LABELS = {
    "room": ("預設地點", "Default location"), "capacity": ("所需人數", "Prefects required"),
    "display_name": ("崗位顯示名稱", "Post display name"), "seat_display": ("個別當值的名稱及地點", "Names and locations for individual duties"),
    "display_name_zh": ("中文名稱", "Chinese name"),
    "workload_weight": ("每次當值分值", "Duty workload points"),
    "eligibility_enabled": ("自訂當值資格", "Custom duty eligibility"),
    "eligibility": ("當值資格", "Duty eligibility"),
    "eligible_roles": ("合資格職務", "Eligible roles"),
    "eligible_members": ("另外加入的人員", "Additional eligible members"),
    "excluded_members": ("排除的人員", "Excluded members"),
    "enabled": ("啟用", "Enabled"), "linked": ("時段連動", "Linked hours"),
    "archived": ("封存狀態", "Archived"),
    "public_visible": ("列入對外分享", "Include in public share"),
    "location_id": ("地點來源", "Location source"),
    "training_required": ("需要完成培訓", "Training required"),
    "training_records": ("培訓紀錄", "Training records"),
    "opening_start": ("開放開始", "Opening start"), "opening_end": ("開放結束", "Opening end"),
    "service_start": ("服務開始", "Service start"), "service_end": ("服務結束", "Service end"),
    "weekdays": ("開放星期", "Open weekdays"),
    "assist_owners": ("Duty Supervisor 固定負責人", "Duty Supervisor fixed assignments"),
    "rotation_enabled": ("星期五輪值", "Friday rotation"),
    "friday_priorities": ("星期五編排方式", "Friday allocation"),
    "friday_order": ("星期五候選名單", "Friday candidates"),
    "preferred_substitute": ("優先替補", "Preferred substitute"),
    "fallback_groups": ("指定後備組", "Substitute groups"),
    "display_position": ("更表顯示次序", "Roster display order"),
    "allocation": ("普通服務分配方式", "Ordinary service allocation"),
    "allocation_enabled": ("自訂分配方式", "Custom allocation"),
    "allocation_priorities": ("比較次序", "Priority order"),
    "allocation_orders": ("服務及星期的分配方式", "Assignment by service and weekday"),
    "allocation_history_window": ("歷史統計範圍", "History window"),
    "allocation_rolling_weeks": ("統計週數", "History weeks"),
    "allocation_max_duties_per_week": ("每人每週次數上限", "Duties per person per week"),
    "allocation_max_duties_per_period": ("每人統計期間上限（選填）", "Duties per person in the history window (optional)"),
}


def field_value(name, value, *, people=None):
    if name == 'training_records':
        return L(f'{len(value)} 項', f'{len(value)} records')
    if name == 'location_id':
        return L('地點清單', 'Location directory') if value else L('自行輸入', 'Manual entry')
    if name == 'allocation':
        if value is None:
            return L('沿用現有分配方式', 'Existing allocation rules')
        from nicegui_app.services.policy_form import allocation_form_values
        return ' · '.join(L(*FIELD_LABELS[key]) + ': ' + field_value(key, item)
            for key, item in allocation_form_values(value).items() if key != 'allocation_enabled' and item != '')
    if name == 'allocation_priorities':
        from nicegui_app.ui.ordinary_allocation import allocation_label
        return ' → '.join(allocation_label(key) for key in (json.loads(value) if isinstance(value, str) else value))
    if name == 'allocation_orders':
        from nicegui_app.ui.ordinary_allocation import allocation_scope_label
        from roster_policy.configurable import FixedAllocation, OrderedAllocation
        orders = json.loads(value) if isinstance(value, str) else value
        def strategy(order):
            if order == 'manual':
                return L('手動選人', 'Select prefects manually')
            if isinstance(order, OrderedAllocation) or isinstance(order, dict) and 'rotation' in order:
                members = order.members if isinstance(order, OrderedAllocation) else order['rotation']
                names = people or {}
                return L('名單輪值', 'Ordered rotation') + ' · ' + (
                    ' → '.join(names.get(member, L('輪值人員', 'Rotation member')) for member in members)
                    if names else L(f'{len(members)} 人', f'{len(members)} members'))
            if isinstance(order, (FixedAllocation, dict)):
                owners = order.owners if isinstance(order, FixedAllocation) else order['fixed']
                backups = order.backups if isinstance(order, FixedAllocation) else order.get('backups', ())
                names = people or {}
                positions = '、'.join(L(f'第 {seat} 項', f'Duty {seat}') + ' · ' +
                                     names.get(person, L('已指定人員', 'Fixed member')) for seat, person in owners)
                if backups:
                    sequence = ' → '.join(names.get(person, L('後備人選', 'Backup member')) for person in backups) if names else (
                        L(f'{len(backups)} 人', f'{len(backups)} members'))
                    positions += ' · ' + L('後備人選', 'Backups') + ' ' + sequence
                return positions
            return field_value('allocation_priorities', order)
        return ' / '.join(f'{allocation_scope_label(day)} · {strategy(order)}' for day, order in orders) or L('沿用預設', 'Use default')
    if name == 'allocation_history_window':
        return L('本學年', 'This school year') if value == 'school_year' else L('最近若干週', 'Recent weeks')
    if name in {'allocation_rolling_weeks', 'allocation_max_duties_per_week', 'allocation_max_duties_per_period'}:
        return str(value) if value is not None and value != '' else L('不另設', 'Not set')
    if name == 'eligibility':
        if value is None:
            return L('沿用預設：導學風紀員', 'Default: Study Prefects')
        return ' · '.join(L(*FIELD_LABELS[key]) + ': ' + field_value(key, items, people=people)
            for key, items in (('eligible_roles', value.roles), ('eligible_members', value.included_ids),
                               ('excluded_members', value.excluded_ids)) if items) or L('沒有人符合資格', 'Nobody eligible')
    if name in {'eligible_roles', 'eligible_members', 'excluded_members'}:
        if isinstance(value, str):
            value = json.loads(value)
        names = ({'study_prefect': L('導學風紀員', 'Study Prefect'),
                  'assistant_head': L('助理首席導學風紀員', 'Assistant Head Study Prefect')}
                 if name == 'eligible_roles' else people or {})
        return ' / '.join(names.get(identity, L('名冊以外成員', 'Person outside the current directory'))
                          for identity in value) or L('無', 'None')
    if name == 'display_name_zh' and not value:
        return L('沿用崗位名稱', 'Use post name')
    if name == 'workload_weight':
        return L('沿用預設分值', 'Default duty points') if value is None or value == '' else str(value)
    if name == 'fallback_groups':
        names = people or {}
        return ' → '.join(L(f'組別 {index}', f'Group {index}') + ': ' + ' / '.join(
            names.get(identity, L('名冊以外成員', 'Person outside the current directory')) for identity in group)
            for index, group in enumerate(value, 1)) or L('未設定', 'Not configured')
    if name == "friday_priorities":
        from nicegui_app.ui.supervisor_summary import friday_criteria
        return friday_criteria(value)
    if name in {"friday_order", "preferred_substitute"}:
        names = people or {}
        values = value if name == "friday_order" else ([value] if value else [])
        return " / ".join(names.get(identity, L("已離開候選名冊的成員", "Member no longer in candidate list")) for identity in values) or L("未設定", "Not configured")
    if name == "seat_display":
        return " / ".join(f"#{index} " + " · ".join(value for value in (label, room) if value)
                          for index, label, room in json.loads(value)) or L("使用崗位預設", "Post defaults")
    if name == "assist_owners":
        return L(f"{len(json.loads(value))} 項明確設定", f"{len(json.loads(value))} explicit assignments")
    if type(value) is bool:
        return L("是", "Yes") if value else L("否", "No")
    if name == "weekdays":
        names = (L("一", "Mon"), L("二", "Tue"), L("三", "Wed"), L("四", "Thu"), L("五", "Fri"))
        return " / ".join(names[index] for index in value) or L("全週停開", "Closed all week")
    return str(value) or L("不適用", "Not applicable")


def post_setting_changes(current, proposed, *, people=None):
    """Compare editor values including fields omitted when a default is restored."""
    from nicegui_app.services.policy_form import allocation_form_values, eligibility_form_values
    from roster_policy.configurable import BusinessId

    before, after = policy_form_values(current), policy_form_values(proposed)
    for policy, values in ((current, before), (proposed, after)):
        for position, post in enumerate(policy.display_businesses, 1):
            if post.business.value not in before:
                continue
            row = values[post.business.value]
            row.update(display_position=position, display_name_zh=post.display_name_zh or "",
                       archived=post.archived, public_visible=post.public_visible, location_id=post.location_id,
                       training_required=post.training_required)
            row.setdefault("training_records", [])
            row.setdefault("workload_weight", "")
            if post.business is BusinessId.ASSIST_IN_CHARGE:
                row.update(allocation_form_values(policy.allocation))
            else:
                row.update(eligibility_form_values(post.eligibility))

    for post in proposed.display_businesses:
        key = post.business.value
        previous = before.get(key, {})
        changes = []
        for field, value in after[key].items():
            if field in previous and value == previous[field]:
                continue
            original = field_value(field, previous[field], people=people) if previous else L("新增", "New")
            changes.append((L(*FIELD_LABELS[field]), original, field_value(field, value, people=people)))
        if changes:
            yield business_label(post.business, post.display_name, post.display_name_zh), changes


async def open_policy_settings(workflow, *, year, on_saved=None, return_focus_id=None, week_start=None):
    """Edit existing year rules without replacing the caller's page or intent."""
    parent = await ui.run_javascript("""(() => ({
      dirty: document.body.dataset.syFormDirty === 'true' || window.__syDraftDirty === true,
      focus: document.activeElement?.id || null,
      scrollX: window.scrollX, scrollY: window.scrollY
    }))()""")
    if not isinstance(parent, dict) or type(parent.get('dirty')) is not bool:
        raise RuntimeError('The current page state could not be established.')
    with dialog(title=L("學年規則", "School-year rules"),
                description=L("新規則用於新草稿。原有草稿可另行採用，已發布更表保持不變。",
                              "New drafts use these rules. Existing drafts can adopt them separately. Published rosters stay unchanged."),
                persistent=True, presentation="sheet", test_id="roster-policy-panel") as modal:
        controls = _render_editor(workflow, year, on_return=lambda: modal.submit(None),
                                  on_saved=on_saved, parent_dirty=parent['dirty'], week_start=week_start)
    modal.on('keydown', controls['return'], js_handler="""event => {
      if (event.key !== 'Escape' || event.isComposing || event.defaultPrevented) return;
      event.preventDefault(); event.stopPropagation(); emit();
    }""")
    try:
        await modal
    finally:
        if not controls['root'].is_deleted:
            try:
                await ui.run_javascript(f"document.getElementById('c{controls['root'].id}')?.__syPolicyCleanup?.();")
            except (RuntimeError, TimeoutError):
                # Page deletion also removes the document-owned listeners.
                logging.getLogger(__name__).warning('policy_panel_cleanup_unobserved')
        if not modal.is_deleted:
            modal.delete()
            target = 'c' + str(return_focus_id) if return_focus_id is not None else parent['focus']
            ui.run_javascript(f"""requestAnimationFrame(() => {{
              document.body.dataset.syFormDirty = String({str(parent['dirty']).lower()} || window.__syDraftDirty === true);
              window.scrollTo({float(parent['scrollX'])}, {float(parent['scrollY'])});
              document.getElementById({json.dumps(target)})?.focus({{preventScroll:true}});
            }});""")


def render_policy_settings(workflow, *, year=None, on_return=None, on_saved=None):
    today = date.today()
    default_year = today.year if today.month >= 9 else today.year - 1
    requested = type(year) is int and 1 <= year <= 9998
    if not requested:
        year = default_year
    with ui.expansion(L("學年與普通崗位設定", "School year and ordinary seats"), value=requested).classes("w-full").props("data-testid=policy-settings") as section:
        body = ui.column().classes("w-full")
    mounted = [False]
    def mount():
        if mounted[0]:
            return
        mounted[0] = True
        with body:
            _render_editor(workflow, year, on_return=on_return, on_saved=on_saved)
    section.on_value_change(lambda event: mount() if event.value else None)
    if section.value:
        mount()


def _render_editor(workflow, year, *, on_return=None, on_saved=None, parent_dirty=False, week_start=None):
    with ui.column().classes("sy-policy-settings w-full gap-4") as root:
        ui.add_css(".sy-policy-settings .q-field__native,.sy-policy-settings input{font-size:16px}.sy-policy-settings .q-btn{min-height:44px}.sy-policy-settings .q-field{min-width:0}.sy-policy-settings .q-checkbox{min-height:44px}")
        head_year = getattr(workflow, 'access_mode', None) is AccessMode.MEMBER
        ui.add_css("""
        .sy-policy-settings .sy-rule-tools{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,11rem),1fr));gap:4px;width:100%}
        .sy-policy-settings .sy-rule-tools .q-btn{padding-inline:8px;text-align:start}
        .sy-policy-settings .sy-rule-tools .q-btn__content{flex-wrap:nowrap;justify-content:flex-start}
        .sy-policy-settings .sy-rule-tools .q-btn__content>span{line-height:1.4}
        .sy-policy-settings .sy-rule-tools .q-icon{font-size:20px}
        .sy-rule-feedback:empty,.sy-rule-feedback:has(> :only-child:empty){display:none}
        """)
        with ui.row().classes("w-full items-center flex-wrap gap-2"):
            year_input = ui.input(L("學年開始年份", "School-year start"), value=str(year)).classes("grow basis-48").props("type=number min=1 max=9998 data-testid=policy-year")
            year_input.set_visibility(not head_year)
            if head_year:
                year_label = ui.label(L(f"{year}–{year+1} 學年", f"{year}–{year+1}")).classes('grow font-medium').props('data-testid=policy-version')
                reload_text = L("重新讀取規則", "Reload rules")
                load_button = ui.button(icon='refresh', on_click=lambda: load()).props(
                    f'flat round aria-label="{attr(reload_text)}" data-testid=policy-load').tooltip(reload_text)
            else:
                load_button = ui.button(L("讀取學年", "Load year"), on_click=lambda: load()).props("outline no-caps data-testid=policy-load")
            year_input.disable()
            load_button.disable()
        if not head_year:
            year_label = ui.label().props('data-testid=policy-version').classes('font-medium')
            year_label.set_visibility(False)
        feedback = ui.column().classes('w-full sy-rule-feedback')
        with feedback:
            receipt = ui.label().classes("w-full whitespace-pre-line break-words").props("role=status data-testid=policy-receipt")
        pending = ui.label(L("正在讀取學年規則…", "Loading year rules…")).classes("text-sm").props("role=status data-testid=policy-pending")
        rows = ui.column().classes("w-full").style('min-width:0;max-width:100%')
        with ui.expansion(L('已封存服務', 'Archived services')).classes('w-full').props('data-testid=policy-archived-services') as archived_section:
            ui.label(L('還原後仍為停用；需要安排當值時再啟用。已發布更表保持原樣。',
                       'Restored services remain disabled until you enable them. Published rosters stay as issued.')).classes('text-sm')
            archived_rows = ui.column().classes('w-full gap-2')
        archived_section.set_visibility(False)
        state = {"base": None, "values": {}, "controls": {}, "busy": False, "dirty": False,
                 "intent": None, "blocked": False, "committed": None, "presentation_failed": False,
                 "discarding": False, "returning": False, "new_services": set(), "panels": {},
                 "allocation_control": None, "locations": (), "location_pickers": {}}
        def dirty(_=None):
            if not state["dirty"] and not state['blocked'] and not state['presentation_failed']:
                receipt.set_text('')
            state["dirty"] = True
            discard_button.set_visibility(True)
            pending.set_text(L("尚未儲存修改", "Unsaved changes"))
            pending.set_visibility(True)
            year_input.disable()
            load_button.disable()
            profile_button.disable()
            save_button.set_enabled(not state["busy"] and not state["blocked"] and not state["presentation_failed"])
            discard_button.set_enabled(not state["busy"] and not state["presentation_failed"])
            set_settings_dirty(root, True, policy=True)
        def reset_dirty():
            state["dirty"] = False
            discard_button.set_visibility(False)
            pending.set_visibility(False)
            year_input.enable()
            load_button.enable()
            save_button.disable()
            discard_button.disable()
            profile_button.set_enabled(state['base'] is not None and not state['blocked'] and not state['presentation_failed'])
            set_settings_dirty(root, False, policy=True, parent_dirty=parent_dirty)
        def mount_row(identity):
            if identity in state["controls"]:
                return
            value = state["values"][identity]
            controls = state["controls"][identity] = {}
            def changed(_=None):
                if controls["linked"].value:
                    for part in ("start", "end"):
                        controls[f"service_{part}"].set_value(controls[f"opening_{part}"].value)
                for part in ("start", "end"):
                    controls[f"service_{part}"].set_enabled(not controls["linked"].value)
                dirty()
            custom_service = identity.startswith('custom_')
            controls["display_name"] = ui.input(
                L('服務英文名稱', 'Service name in English') if custom_service else L("英文名稱（選填）", "English name (optional)"),
                value=value.get("display_name", ""),
                validation={L('請填寫服務英文名稱。', 'Enter the service name in English.'): lambda entered: bool(entered.strip())} if custom_service else None
                ).classes("w-full").props(f"maxlength=80 data-testid=policy-{identity}-display-name")
            controls["display_name_zh"] = ui.input(L('中文顯示名稱（選填）', 'Chinese label (optional)'),
                value=value.get('display_name_zh', '')).classes('w-full').props(f'maxlength=80 data-testid=policy-{identity}-display-name-zh')
            location_host = ui.column().classes('w-full gap-2')
            with location_host:
                controls["room"] = ui.input(L("預設地點", "Default location"), value=value["room"],
                    validation={L('請填寫當值地點。', 'Enter the duty location.'): lambda entered: bool(entered.strip())} if custom_service else None
                    ).classes("w-full").props(f"maxlength=80 data-testid=policy-{identity}-room")
            from nicegui_app.ui.workload_settings import workload_label, workload_hint, workload_validation
            from roster_policy.configurable import parse_business_id
            controls['workload_weight'] = ui.input(workload_label(), value=value.get('workload_weight', ''),
                validation=workload_validation).classes('w-full').props(
                    f'type=number min=0.25 max=4 step=0.25 data-testid=policy-{identity}-workload-weight')
            controls['workload_weight'].props['hint'] = workload_hint(parse_business_id(identity))
            controls["capacity"] = ui.input(L("所需人數", "Prefects required"), value=value["capacity"],
                validation={L("請填寫 1 至 20 的整數；停開請取消「啟用此崗位」。",
                              "Enter a whole number from 1 to 20. To close this duty, clear Enable this duty."):
                            lambda entered: entered in tuple(str(count) for count in range(1, 21))}
                ).classes("w-full").props(f"type=number min=1 max=20 step=1 data-testid=policy-{identity}-capacity")
            controls["enabled"] = ui.checkbox(L("啟用此崗位", "Enable this duty"), value=value["enabled"])
            controls["public_visible"] = ui.checkbox(
                L("列入對外分享的更表", "Include in publicly shared rosters"),
                value=value.get("public_visible", True)).props(f"data-testid=policy-{identity}-public-visible")
            ui.label(L("只影響採用此規則後發布的更表。已發出的連結可在分享管理撤銷。",
                       "Applies to rosters published using this rule. Revoke existing links in sharing management.")).classes("text-sm")
            ui.label(L("開放星期", "Open weekdays"))
            with ui.row().classes("w-full gap-1"):
                controls["weekdays"] = [ui.checkbox(name, value=index in value["weekdays"], on_change=dirty)
                    for index, name in enumerate((L("一", "Mon"), L("二", "Tue"), L("三", "Wed"), L("四", "Thu"), L("五", "Fri")))]
            controls["linked"] = ui.checkbox(L("服務時段跟隨開放時段", "Link service to opening hours"), value=value["linked"])
            for prefix, title in (("opening", L("開放", "Opening")), ("service", L("服務", "Service"))):
                with ui.row().classes("w-full no-wrap"):
                    for part, label in (("start", L("開始", "start")), ("end", L("結束", "end"))):
                        name = f"{prefix}_{part}"
                        controls[name] = ui.input(f"{title} {label}", value=value[name]).classes("w-1/2").props(f"type=time data-testid=policy-{identity}-{name}")
                        if prefix == "service":
                            controls[name].set_enabled(not value["linked"])
            for name, control in controls.items():
                if name != "weekdays":
                    control.on_value_change(changed if name in {"linked", "opening_start", "opening_end"} else lambda _: dirty())
            from nicegui_app.ui.policy_locations import location_picker
            with location_host:
                controls['location_id'], state['location_pickers'][identity] = location_picker(
                    identity, value.get('location_id', ''), locations=state['locations'], manual=controls['room'], on_change=dirty)
            from nicegui_app.ui.seat_display import SeatDisplayEditor
            controls["seat_display"] = SeatDisplayEditor(value.get("seat_display", "[]"), on_change=dirty).classes("w-full")
            if identity != 'assist_in_charge':
                from nicegui_app.ui.service_eligibility import ServiceEligibility
                from nicegui_app.ui.ordinary_allocation import OrdinaryAllocationSettings
                controls['service_eligibility'] = ServiceEligibility(value, workflow, on_change=dirty, manage_training=True).classes('w-full').props(
                    f'data-testid=policy-{identity}-eligibility')
                with ui.expansion(L('分配方式', 'Assignment method')).classes('w-full').props(f'data-testid=policy-{identity}-allocation'):
                    controls['allocation_orders'] = OrdinaryAllocationSettings(state['allocation_seed'],
                        scoped_orders=value.get('allocation_orders', []), on_change=dirty,
                        workflow=workflow, capacity_input=controls['capacity']).classes('w-full')
            if identity == "assist_in_charge":
                with ui.expansion(L("固定負責人與星期五輪值", "Fixed owners and Friday rotation")).classes("w-full").props("data-testid=policy-assist-owners") as owners_panel:
                    owners_body = ui.column().classes("w-full")
                loading = False
                async def mount_owners(event):
                    nonlocal loading
                    if not event.value or loading or "assist_owners" in controls:
                        return
                    loading = True
                    result = await run_action(lambda: workflow.cp_people_choices(only_assist=True))
                    friday_people = await run_action(lambda: workflow.cp_people_choices(only_assist=False)) if result is not _OPERATION_FAILED else _OPERATION_FAILED
                    loading = False
                    if result is _OPERATION_FAILED or friday_people is _OPERATION_FAILED or owners_body.is_deleted:
                        return
                    from nicegui_app.ui.assist_owners import AssistOwners
                    def owners_changed(event):
                        if isinstance(event.args, dict) and event.args.get("mixed") and not controls["display_name"].value:
                            controls["display_name"].set_value("Duty Supervisor")
                        dirty()
                    with owners_body:
                        rotation = {"friday_order": value.get("friday_order", []), "preferred_substitute": value.get("preferred_substitute"),
                                    "friday_priorities": value.get("friday_priorities", FRIDAY_FAIR_ORDER),
                                    "fallback_groups": value.get("fallback_groups", [])} if value.get("rotation_enabled") else None
                        controls["assist_owners"] = AssistOwners(value["assist_owners"], result, on_change=owners_changed,
                            rotation=json.dumps(rotation), friday_people=friday_people).classes("w-full")
                        controls["supervisor_rotation"] = controls["assist_owners"]
                owners_panel.on_value_change(mount_owners)
            if identity not in state['new_services']:
                ui.button(L('封存服務', 'Archive service'), on_click=lambda: change_archive(identity, True)).props(
                    f'flat data-testid=policy-archive-{identity}')
        def show_row(identity, value, *, new=False):
            name = (value.get('display_name_zh') if current_locale() != 'en' else None) or value.get('display_name') or (
                L('新增服務', 'New service') if new else business_label(identity))
            capacity = value['capacity']
            unit = L('人', 'prefect' if str(capacity) == '1' else 'prefects')
            with ui.expansion(f"{name} · {capacity} {unit}", value=new).classes('w-full').props(
                    f'data-testid=policy-row-{identity}') as expansion:
                container = ui.column().classes('w-full')
                if new:
                    def cancel_new():
                        state['new_services'].discard(identity)
                        state['values'].pop(identity, None)
                        state['controls'].pop(identity, None)
                        state['panels'].pop(identity, None)
                        state['location_pickers'].pop(identity, None)
                        if any('display_position' in row for row in state['values'].values()):
                            for index, key in enumerate(display_order(), 1):
                                state['values'][key]['display_position'] = index
                        expansion.delete()
                        dirty()
                    ui.button(L('取消新增服務', 'Cancel new service'), on_click=cancel_new).props('flat data-testid=policy-cancel-new-service')
            state['panels'][identity] = expansion
            def opened(event):
                if event.value:
                    with container:
                        mount_row(identity)
            expansion.on_value_change(opened)
            expansion.set_visibility(not value.get('archived', False))
            if new:
                with container:
                    mount_row(identity)

        def display_order():
            return sorted(state['values'], key=lambda key: state['values'][key].get('display_position', 0))

        def refresh_archived():
            identities = [key for key in display_order() if state['values'][key].get('archived', False)]
            archived_rows.clear()
            archived_section.set_visibility(bool(identities))
            with archived_rows:
                for identity in identities:
                    value = state['values'][identity]
                    name = (value.get('display_name_zh') if current_locale() != 'en' else None) or value.get('display_name') or business_label(identity)
                    with ui.row().classes('w-full items-center justify-between gap-2'):
                        ui.label(name).classes('min-w-0').style('overflow-wrap:anywhere')
                        ui.button(L('還原', 'Restore'), on_click=lambda identity=identity: change_archive(identity, False)).props(
                            f'outline data-testid=policy-restore-{identity}')

        changing_archive = False
        async def change_archive(identity, archived):
            nonlocal changing_archive
            if changing_archive or state['busy'] or state['blocked'] or state['presentation_failed']:
                return
            changing_archive = True
            base = state['base']
            try:
                values = await capture_values()
                if values is None or root.is_deleted or state['busy'] or state['base'] is not base:
                    return
                if not archived:
                    try:
                        total = sum(int(row['capacity']) for key, row in values.items()
                                    if key == identity or not row.get('archived', False))
                    except (TypeError, ValueError):
                        receipt.set_text(L('請先修正所需人數，再還原服務；原輸入保留。', 'Correct the required numbers before restoring; your inputs remain.'))
                        return
                    if total > 20:
                        receipt.set_text(L('還原後會超過 20 行。請先減少人數或封存其他服務；原輸入保留。',
                            'Restoring would exceed 20 rows. Reduce staffing or archive another service first; your inputs remain.'))
                        return
                values[identity].update(archived=archived, enabled=False)
                state['values'] = values
                if identity in state['controls']:
                    state['controls'][identity]['enabled'].set_value(False)
                state['panels'][identity].set_visibility(not archived)
                if not archived:
                    state['panels'][identity].set_value(True)
                # Refresh removes the clicked restore row; keep subsequent
                # locale/event work bound to the surviving editor, not that row.
                with root:
                    refresh_archived()
                    archived_section.set_value(archived)
                    dirty()
                    receipt.set_text(L('已封存；儲存規則後生效。可在「已封存服務」還原。',
                                      'Archived pending save. Restore it under Archived services.') if archived else
                                     L('已還原為停用；儲存規則後生效。需要安排當值時再啟用。',
                                       'Restored as disabled, pending save. Enable it when duties are needed.'))
            except (ValueError, TypeError, TimeoutError):
                receipt.set_text(L('未能讀取本頁輸入；內容保留，請重試。', 'Could not read the current inputs; they remain. Try again.'))
            finally:
                changing_archive = False

        def show(base, *, staged=None):
            clear_command_reference(receipt)
            displayed=staged if staged is not None else base.policy
            state.update(base=base, values=policy_form_values(displayed), controls={}, intent=None, new_services=set(),
                         panels={}, locations=displayed.locations, location_pickers={}, allocation_seed=displayed.allocation)
            rows.clear()
            with rows:
                version = L(f"{base.year_start}–{base.year_start + 1} 學年 · 規則 v{base.revision}",
                            f"{base.year_start}–{base.year_start + 1} · rules v{base.revision}")
                year_label.set_text(version)
                year_label.set_visibility(True)
                with ui.expansion(L('普通服務分配方式', 'Ordinary service allocation')).classes('w-full').props('data-testid=policy-allocation-panel'):
                    from nicegui_app.ui.ordinary_allocation import OrdinaryAllocationSettings
                    state['allocation_control'] = OrdinaryAllocationSettings(displayed.allocation, on_change=dirty).classes('w-full').props(
                        'data-testid=policy-allocation')
                for identity in display_order():
                    show_row(identity, state['values'][identity])
            refresh_archived()
            rule_actions.set_visibility(True)
            save_button.set_visibility(True)
            reset_dirty()
        async def run_action(call, *, on_failure=None):
            return await _run_with_progress(
                call, title_key="settings", working_key="progress_policy_working", icon="settings",
                success_feedback=False, on_failure=on_failure,
            )
        async def write_and_review(command, action):
            def checking(_):
                if not receipt.is_deleted:
                    receipt.set_text(L("正在核對儲存結果…", "Checking whether the changes were saved…"))

            result = await run_action(action, on_failure=checking)
            if result is _OPERATION_FAILED:
                # Read the original command, without repeating the write or guessing from the latest revision.
                result = await run_action(lambda: workflow.policy_command_result(command_id=command), on_failure=checking)
            if result is None or result is _OPERATION_FAILED:
                if not receipt.is_deleted:
                    receipt.set_text(L("未能確認儲存。輸入仍保留，請先核對連線及規則版本。",
                                       "Save could not be confirmed. Your input is retained. Check the connection and rules version first."))
                return _OPERATION_FAILED
            return result
        async def load():
            if state["dirty"] or state["busy"]:
                return
            receipt.move(feedback)
            try:
                selected = year if head_year else int(str(year_input.value))
                if not 1 <= selected <= 9998:
                    raise ValueError()
            except ValueError:
                receipt.set_text(L("請輸入有效學年開始年份。", "Enter a valid school-year start."))
                return
            def read():
                try:
                    return workflow.policy_current(selected)
                except PolicyNotFound:
                    return None
            state["busy"] = True
            year_input.disable()
            load_button.disable()
            for part in (rows, archived_section, rule_actions):
                part.props('inert')
            result = await run_action(read)
            state["busy"] = False
            if root.is_deleted:
                return
            for part in (rows, archived_section, rule_actions):
                part.props(remove='inert')
            if state["dirty"]:
                return
            pending.set_visibility(False)
            year_input.enable()
            load_button.enable()
            if result is _OPERATION_FAILED:
                if state["base"] is not None:
                    year_input.set_value(str(state["base"].year_start))
                receipt.set_text(L('未能讀取規則。請核對所選日期是否在你負責的學年內。', 'Could not load rules. Check that the selected date falls in your school year.')
                                 if head_year else L("未能讀取新學年，原頁資料仍保留。", "Could not load this school year. Your previous settings are still here."))
                return
            if result is not None and result == state["base"] and not state["presentation_failed"]:
                receipt.set_text(L('已是最新規則。', 'These rules are up to date.'))
                return
            receipt.set_text('')
            if result is None:
                state.update(base=None, values={}, controls={}, panels={}, allocation_control=None)
                rule_actions.set_visibility(False)
                save_button.set_visibility(False)
                year_label.set_visibility(head_year)
                archived_section.set_visibility(False)
                archived_rows.clear()
                rows.clear()
                with rows:
                    ui.label(L("此學年尚未設定。由你確認後才建立預設規則。", "This year is not configured. Defaults are created only on your confirmation."))
                    command = f"policy-init:{uuid4().hex}"
                    async def initialize():
                        if state["busy"] or state["presentation_failed"]:
                            return
                        state["busy"] = True
                        initialize_button.disable()
                        year_input.disable()
                        load_button.disable()
                        result = await write_and_review(command, lambda: workflow.initialize_policy(selected, command_id=command))
                        state["busy"] = False
                        if root.is_deleted:
                            return
                        year_input.enable()
                        load_button.enable()
                        if result is not _OPERATION_FAILED:
                            await saved(result)
                        elif not initialize_button.is_deleted:
                            initialize_button.enable()
                    initialize_button = ui.button(L("建立預設規則", "Create default rules"), on_click=initialize).props("data-testid=policy-initialize")
                    from nicegui_app.ui.year_policy_copy import render_year_policy_copy
                    def begin_copy():
                        if state["busy"] or state["presentation_failed"]:
                            return False
                        state["busy"] = True
                        year_input.disable(); load_button.disable(); initialize_button.disable()
                        return True
                    def end_copy():
                        state["busy"] = False
                        if not root.is_deleted:
                            year_input.enable(); load_button.enable()
                            if not initialize_button.is_deleted:
                                initialize_button.enable()
                    render_year_policy_copy(workflow, selected, run_action=run_action, on_saved=saved,
                        begin=begin_copy, end=end_copy)
            else:
                show(result)
        async def saved(result):
            # The workflow result settles before presentation or caller effects.
            state["committed"] = result
            state["blocked"] = result.backup_status == "pending"
            if root.is_deleted:
                return
            text = L("規則已儲存", "Rules saved") + f" · v{result.policy_revision.revision}"
            if state["blocked"]:
                text += L("\n備份待修復，暫時不能再儲存。", "\nRepair the backup before saving further changes.")
            try:
                show(result.policy_revision)
                receipt.set_text(text)
                if state["blocked"]:
                    show_command_reference(receipt, result.command_id)
                if on_saved is not None:
                    notification = on_saved(result)
                    if inspect.isawaitable(notification):
                        await notification
            except Exception as error:
                state["presentation_failed"] = True
                logging.getLogger(__name__).warning('policy_saved_presentation_failed error_type=%s', type(error).__name__)
                if not receipt.is_deleted:
                    receipt.set_text(text + L("\n畫面未能更新；請返回核對，勿重複儲存。",
                        "\nThe view could not update. Return and review; do not save again."))
        async def capture_values():
            mapping = {key: {name: [item.id for item in control] if name == "weekdays" else control.id
                             for name, control in controls.items()} for key, controls in state["controls"].items()}
            if state['allocation_control'] is not None:
                mapping.setdefault('assist_in_charge', {})['ordinary_allocation'] = state['allocation_control'].id
            captured = await ui.run_javascript("""mapping => {
                const root = document.querySelector('.sy-policy-settings');
                if (root?.dataset.composing === 'true') return null;
                const element = id => document.getElementById('c' + id);
                const result = {};
                for (const [key, controls] of Object.entries(mapping)) {
                    const row = result[key] = {};
                    for (const [name, id] of Object.entries(controls)) {
                        row[name] = name === 'weekdays' ? id.map((item, index) => element(item).getAttribute('aria-checked') === 'true' ? index : -1).filter(i => i >= 0)
                            : name === 'assist_owners' ? element(id).querySelector('[data-assist-owners]').value
                            : name === 'supervisor_rotation' ? element(id).querySelector('[data-supervisor-rotation]').value
                            : name === 'service_eligibility' ? element(id).querySelector('[data-eligibility]').value
                            : ['ordinary_allocation','allocation_orders'].includes(name) ? element(id).querySelector('[data-allocation]').value
                            : name === 'location_id' ? element(id).value
                            : ['enabled','linked','public_visible'].includes(name) ? element(id).getAttribute('aria-checked') === 'true'
                            : (element(id).matches('input') ? element(id) : element(id).querySelector('input')).value;
                    }
                }
                return result;
            }""".replace("document.querySelector('.sy-policy-settings')", f"document.getElementById('c{root.id}')")
                .replace("mapping =>", "(mapping =>") + f")({json.dumps(mapping)})")
            if captured is None:
                return
            for row in captured.values():
                if 'ordinary_allocation' in row:
                    row.update(json.loads(row.pop('ordinary_allocation')))
                if 'allocation_orders' in row:
                    row['allocation_orders'] = json.loads(row['allocation_orders'])
                if 'service_eligibility' in row:
                    eligibility = json.loads(row.pop('service_eligibility'))
                    row.update(eligibility_enabled=eligibility['enabled'], eligible_roles=eligibility['roles'],
                               eligible_members=eligibility['included_ids'], excluded_members=eligibility['excluded_ids'])
                    if 'training_required' in eligibility:
                        row.update(training_required=eligibility['training_required'], training_records=eligibility['training_records'])
                if "supervisor_rotation" in row:
                    rotation = json.loads(row.pop("supervisor_rotation"))
                    row.update(rotation_enabled=rotation is not None,
                        friday_order=rotation["friday_order"] if rotation else [],
                        friday_priorities=rotation.get("friday_priorities", list(FRIDAY_FAIR_ORDER)) if rotation else list(FRIDAY_FAIR_ORDER),
                        preferred_substitute=rotation.get("preferred_substitute") if rotation else None,
                        fallback_groups=rotation.get('fallback_groups', []) if rotation else [])
            values = {key: {**value, **captured.get(key, {})} for key, value in state["values"].items()}
            return values

        adding_service = False
        async def add_service():
            nonlocal adding_service
            if adding_service or state['busy'] or state['blocked'] or state['presentation_failed'] or state['base'] is None:
                return
            adding_service = True
            base = state['base']
            try:
                values = await capture_values()
            except (ValueError, TypeError, TimeoutError):
                receipt.set_text(L('未能讀取本頁輸入，請完成輸入後重試。', 'Could not read the current inputs. Finish typing and try again.'))
                return
            finally:
                adding_service = False
            if values is None or root.is_deleted or state['busy'] or state['base'] is not base:
                return
            identity = 'custom_' + uuid4().hex
            value = dict(room='', capacity='1', enabled=True, linked=True,
                opening_start='15:40', opening_end='17:00', service_start='15:40', service_end='17:00',
                weekdays=list(range(5)), assist_owners='[]', display_name='', seat_display='[]')
            if any('display_position' in row for row in values.values()):
                value['display_position'] = len(values) + 1
            state['values'] = {**values, identity: value}
            state['new_services'].add(identity)
            with rows:
                show_row(identity, value, new=True)
            dirty()
            ui.run_javascript(f"(() => {{const el=document.getElementById('c{state['controls'][identity]['display_name'].id}'); (el?.matches('input') ? el : el?.querySelector('input'))?.focus();}})()")

        async def reorder_services():
            if state['busy'] or state['blocked'] or state['presentation_failed'] or state['base'] is None:
                return
            values = await capture_values()
            if values is None or root.is_deleted:
                return
            from nicegui_app.ui.policy_display_order import open_display_order
            def apply_order(order):
                for index, identity in enumerate(order, 1):
                    state['values'][identity]['display_position'] = index
                    # Move existing expansions, retaining mounted inputs and open state.
                    state['panels'][identity].move(target_index=index + 1)
                dirty()
            open_display_order(values, display_order(), apply=apply_order, return_focus_id=order_button.id)

        async def save():
            if state["busy"] or state["blocked"] or state["presentation_failed"] or state["base"] is None:
                return
            state["busy"] = True
            save_button.disable()
            discard_button.disable()
            rows.props("inert")
            receipt.move(save_feedback)
            # Capture DOM values after the click, including the final input character.
            # IDs and year/version are server-owned; only whitelisted fields are read.
            try:
                values = await capture_values()
                if values is None:
                    receipt.set_text(L("請先完成輸入，再繼續。", "Finish composing text before continuing."))
                    return
                supervisor = values.get("assist_in_charge", {})
                try:
                    from nicegui_app.services.policy_form import allocation_from_form
                    allocation_from_form(supervisor)
                except ValueError:
                    receipt.set_text(L('未儲存；請核對分配方式：比較條件不可重複，最近週數須為 1 至 52，上限須為正整數或留空。原輸入保留。',
                        'Not saved. Check allocation: use distinct criteria, 1–52 recent weeks, and positive whole-number limits or blanks. Inputs remain.'))
                    return
                if supervisor.get("rotation_enabled"):
                    owners = {item[0] for item in json.loads(supervisor["assist_owners"]) if item[2]}
                    missing = set(supervisor["weekdays"]) - {4} - owners if supervisor["enabled"] else set()
                    if supervisor["capacity"] != "1":
                        receipt.set_text(L("每次只需一位 Duty Supervisor 才可使用星期五輪值。請把人數設為 1，或關閉此規則。", "Friday rotation needs one Duty Supervisor per day. Set the required number to 1 or turn off this rule."))
                        return
                    if missing:
                        receipt.set_text(L("請為開放的星期一至四選擇固定當值人選。輸入仍保留。", "Choose a prefect for each open day from Monday to Thursday. Your input is retained."))
                        return
                    if not supervisor["friday_order"]:
                        receipt.set_text(L("請選擇至少一位星期五候選人；輸入已保留。", "Choose at least one Friday candidate. Your input is retained."))
                        return
                    empty_group = next((index for index, group in enumerate(supervisor.get('fallback_groups', []), 1) if not group), None)
                    if empty_group is not None:
                        receipt.set_text(L(f'請為後備組 {empty_group} 選擇至少一人，或移除該組；原輸入保留。',
                                          f'Select at least one person for substitute group {empty_group}, or remove that group. Your inputs remain.'))
                        return
                for identity, fields in values.items():
                    if identity.startswith('custom_') and (not fields.get('display_name', '').strip()
                            or not (fields.get('location_id') or fields['room'].strip())):
                        receipt.set_text(L('請填齊新增服務的英文名稱及當值地點；原輸入保留。',
                                          'Complete the new service’s English name and duty location. Your inputs remain.'))
                        return
                policy = policy_from_form(values, locations=state['locations'])
                base = state["base"]
                if policy == base.policy:
                    reset_dirty()
                    return
                payload = (base.year_start, base.revision, policy)
                if state["intent"] is None or state["intent"][0] != payload:
                    state["intent"] = payload, f"policy-save:{uuid4().hex}"
                command = state["intent"][1]
                result = await write_and_review(command, lambda: workflow.save_policy(
                    base.year_start, policy, expected_revision=base.revision, command_id=command))
                if result is not _OPERATION_FAILED:
                    await saved(result)
            except (ValueError, TimeoutError):
                receipt.set_text(L("未儲存；請核對人數、房間及時段，並確保所有崗位所需人數合計不超過 20。輸入仍保留。", "Not saved. Check rooms, whole numbers for staffing, increasing times and the total of 20 prefects. Input is retained."))
            finally:
                state["busy"] = False
                if state["presentation_failed"]:
                    # The committed receipt is retained, but these controls may
                    # show an earlier revision. Do not offer another page edit.
                    rows.props("inert")
                    year_input.disable()
                    load_button.disable()
                else:
                    rows.props(remove="inert")
                save_button.set_enabled(state["dirty"] and not state["blocked"] and not state["presentation_failed"])
                discard_button.set_enabled(state["dirty"] and not state["presentation_failed"])
        async def finish_return():
            if state["returning"]:
                return
            state["returning"] = True
            try:
                if on_return is None:
                    navigate_to("/rosters")
                else:
                    returned = on_return()
                    if inspect.isawaitable(returned):
                        await returned
            except BaseException:
                state["returning"] = False
                raise
        async def discard(*, close_after=False):
            if state["busy"] or state["discarding"] or state["returning"] or root.is_deleted:
                return
            try:
                flags = await ui.run_javascript(f"""(() => {{
                  const root = document.getElementById('c{root.id}');
                  return root ? {{dirty: root.dataset.dirty === 'true', composing: root.dataset.composing === 'true'}} : null;
                }})()""")
            except (RuntimeError, TimeoutError):
                flags = None
            # A save/load or another return can begin while the browser snapshot
            # is in flight. It still owns the panel when the reply arrives.
            if state["busy"] or state["discarding"] or state["returning"] or root.is_deleted:
                return
            if (not isinstance(flags, dict) or type(flags.get('dirty')) is not bool
                    or type(flags.get('composing')) is not bool or flags['composing']):
                receipt.set_text(L("請先完成輸入法文字；目前內容保留，尚未返回。",
                    "Finish composing text first. Current input is retained; the panel stays open."))
                return
            # Native input is authoritative even before its ValueChange arrives.
            if not state["dirty"] and not flags['dirty'] or state["presentation_failed"]:
                if close_after:
                    await finish_return()
                return
            state["discarding"] = True
            with dialog(title=L("放棄本頁規則修改？", "Discard this page's rule changes?"),
                        description=L("放棄本頁修改後，會顯示原已儲存的規則。", "Discard changes to return to the saved rules."),
                        presentation="alert", test_id="policy-discard-confirm") as modal:
                confirmed = [False]
                async def confirm():
                    if not state["busy"] and not confirmed[0]:
                        confirmed[0] = True
                        if state["base"] is not None:
                            show(state["base"])
                        else:
                            reset_dirty()
                        modal.close()
                        if close_after:
                            await finish_return()
                ui.button(L("確認放棄修改", "Discard changes"), on_click=confirm).props("data-testid=policy-confirm-discard")
                ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
            def discarded_dialog_closed():
                state["discarding"] = False
                if not modal.is_deleted:
                    modal.delete()
            modal.on("hide", discarded_dialog_closed)
            modal.open()
        async def profiles():
            if state['busy'] or state['blocked'] or state['dirty'] or state['presentation_failed'] or state['base'] is None:return
            native_dirty=await ui.run_javascript(f"document.getElementById('c{root.id}')?.dataset.dirty === 'true'")
            if native_dirty or state['busy'] or state['dirty'] or root.is_deleted:return
            base=state['base']
            async def stage(policy):
                if root.is_deleted or state['busy'] or state['dirty'] or state['blocked'] or state['base'] is not base:return False
                show(base,staged=policy)
                dirty()
                return True
            from nicegui_app.ui.policy_portability import open_policy_portability
            open_policy_portability(workflow,base,run_action=run_action,stage=stage)
        async def impact(*, scenarios=False):
            if state['busy'] or state['blocked'] or state['presentation_failed'] or state['base'] is None:
                return
            base = state['base']
            try:
                values = await capture_values()
                if values is None:
                    receipt.set_text(L('請先完成輸入，再預覽。', 'Finish composing text before previewing.'))
                    return
                proposed = policy_from_form(values, locations=state['locations'])
            except (ValueError, TypeError, TimeoutError):
                receipt.set_text(L('請先修正崗位設定，再預覽影響。原輸入保留。', 'Correct the post settings before previewing their impact. Inputs remain.'))
                return
            if root.is_deleted or state['busy'] or state['base'] is not base:
                return
            if scenarios:
                from nicegui_app.ui.policy_scenarios import open_policy_scenarios
                open_policy_scenarios(workflow, base, proposed, run_action=run_action, week_start=week_start,
                                      return_focus_id=scenarios_button.id)
            else:
                from nicegui_app.ui.policy_impact import open_policy_impact
                open_policy_impact(workflow, base, proposed, run_action=run_action)
        async def calendar_dates():
            if state['busy'] or state['blocked'] or state['presentation_failed'] or state['base'] is None:
                return
            from nicegui_app.ui.policy_calendar import open_policy_calendar
            await open_policy_calendar(workflow, year=state['base'].year_start, run_action=run_action)
        def open_locations():
            if state['busy'] or state['blocked'] or state['base'] is None or state['presentation_failed']:
                return
            base = state['base']
            def apply(locations):
                if root.is_deleted or state['busy'] or state['base'] is not base:
                    return False
                with root:
                    state['locations'] = locations
                    for refresh in state['location_pickers'].values():
                        refresh(locations)
                    dirty()
                return True
            from nicegui_app.ui.policy_locations import edit_locations
            edit_locations(state['locations'], apply=apply, return_focus_id=locations_button.id)
        with ui.column().classes('w-full gap-2').props('data-testid=policy-actions') as rule_actions:
            ui.button(L('新增服務', 'Add service'), icon='add', on_click=add_service).props('outline no-caps data-testid=policy-add-service')
            ui.label(L('更表最多 20 行。停用的服務仍佔行，封存後才會隱藏。',
                       'Rosters allow 20 rows. Disabled services still take up rows until archived.')).classes('w-full text-sm')
            with ui.element('div').classes('sy-rule-tools'):
                locations_button = ui.button(L('管理當值地點', 'Manage duty locations'), icon='place', on_click=open_locations).props(
                    'flat no-caps data-testid=policy-locations')
                order_button = ui.button(L('排列更表服務', 'Arrange roster services'), icon='swap_vert', on_click=reorder_services).props('flat no-caps data-testid=policy-order-open')
                ui.button(L('規則生效日期', 'Rule effective dates'), icon='date_range', on_click=calendar_dates).props('flat no-caps data-testid=policy-calendar-open')
                ui.button(L('預覽更表影響', 'Preview roster impact'), icon='preview', on_click=impact).props('flat no-caps data-testid=policy-impact')
                scenarios_button = ui.button(L('比較排更方案', 'Compare scheduling scenarios'), icon='compare_arrows', on_click=lambda: impact(scenarios=True)).props('flat no-caps data-testid=policy-scenarios-open')
                profile_button = ui.button(L('匯入／匯出設定', 'Import / export settings'), icon='import_export', on_click=profiles).props('flat no-caps data-testid=policy-profiles')
                profile_button.disable()
        rule_actions.set_visibility(False)
        save_feedback = ui.column().classes('w-full sy-rule-feedback')
        return_action = lambda: discard(close_after=True)
        with ui.row().classes('w-full gap-2 flex-wrap items-center'):
            save_button = ui.button(L("儲存學年規則", "Save year rules"), on_click=save).props("no-caps data-testid=policy-save")
            save_button.disable()
            save_button.set_visibility(False)
            ui.button(L("返回排更", "Return to roster") if on_return is not None else L("返回更表", "Back to rosters"),
                      on_click=return_action).props("flat no-caps data-testid=policy-return")
            discard_button = ui.button(L("放棄本頁修改", "Discard page changes"), on_click=lambda: discard()).props("flat no-caps data-testid=policy-discard")
            discard_button.disable()
            discard_button.set_visibility(False)
        root.on("vnodeMounted", js_handler=f"""node => {{
          const root = node.el;
          const start = () => root.dataset.composing = 'true';
          const end = () => root.dataset.composing = 'false';
          const yearField = root.querySelector('#c{year_input.id}');
          const edited = event => {{
            if (event.isTrusted && !yearField?.contains(event.target)) {{
              root.dataset.dirty = document.body.dataset.syPolicyDirty = document.body.dataset.syFormDirty = 'true';
            }}
          }};
          root.addEventListener('compositionstart', start);
          root.addEventListener('compositionend', end);
          root.addEventListener('input', edited, true);
          root.addEventListener('change', edited, true);
          const guard = event => {{ if(root.dataset.dirty === 'true') {{event.preventDefault(); event.returnValue='';}} }};
          const cleanup = () => {{
            root.removeEventListener('compositionstart', start);
            root.removeEventListener('compositionend', end);
            root.removeEventListener('input', edited, true);
            root.removeEventListener('change', edited, true);
            window.removeEventListener('beforeunload', guard);
            window.removeEventListener('pagehide', cleanup);
            delete root.__syPolicyCleanup;
            if (document.body.__syPolicyCleanup === cleanup) delete document.body.__syPolicyCleanup;
          }};
          document.body.__syPolicyCleanup = root.__syPolicyCleanup = cleanup;
          window.addEventListener('beforeunload', guard);
          window.addEventListener('pagehide', cleanup, {{once:true}});
        }}""")
        ui.timer(.05, load, once=True)
    return {'root': root, 'return': return_action}
