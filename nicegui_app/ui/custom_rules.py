"""Shared CP and Custom post controls over the existing policy contract."""
from nicegui import ui
from roster_policy.configurable import WeeklyPolicy
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.business_labels import business_label


def render_custom_rules(baseline, businesses, defaults, field, workflow):
    with ui.expansion(L("各崗位配置", "Post settings"), value=True).classes("w-full").props("data-testid=custom-rules"):
        body = ui.column().classes("w-full")

    def switch(key, label):
        # Native values are included in the same last-input snapshot as text/IME.
        with ui.element("label").classes("flex items-center gap-3 min-h-[44px] w-full cursor-pointer"):
            ui.element("input").props(f'type=checkbox data-cp-field={key} data-testid=cp-{key}' +
                (" checked" if defaults[key] == "true" else "")).classes("w-5 h-5 shrink-0 accent-blue-700")
            ui.label(label).classes("min-w-0 flex-1 break-words")

    with body:
        if isinstance(baseline, WeeklyPolicy):
            from nicegui_app.ui.ordinary_allocation import OrdinaryAllocationSettings
            from nicegui_app.services.policy_form import allocation_from_native
            with ui.expansion(L('普通服務分配方式', 'Ordinary service allocation')).classes('w-full').props('data-testid=custom-allocation-panel'):
                OrdinaryAllocationSettings(allocation_from_native(defaults, previous=baseline.allocation),
                    custom_fields=True).classes('w-full').props('data-testid=custom-allocation')
        switch("rule_individual_hours", L("分別設定各崗位時段（取代上方共同時段）", "Set hours per post (overrides the common hours above)"))
        archived_names = []
        for i, business in enumerate(businesses, 1):
            if isinstance(baseline, WeeklyPolicy) and defaults[f'rule_archived_{i}'] == 'true':
                # The form snapshot already merges unrendered fields from defaults.
                archived_names.append(business_label(business.business,
                    defaults[f'rule_name_{i}'], defaults[f'rule_name_zh_{i}']))
                continue
            with ui.column().classes("w-full border-t py-3 gap-2"):
                name = business_label(business.business, business.display_name, business.display_name_zh) if business else business_label(f"cp_form_{i}")
                ui.label(name).classes("font-semibold").props("role=heading aria-level=3")
                field(f"rule_name_{i}", L("英文名稱（選填）", "English name (optional)"),
                      defaults[f"rule_name_{i}"]).props("maxlength=80")
                field(f"rule_name_zh_{i}", L('中文名稱（選填，供操作介面使用）', 'Chinese name (optional, for the interface)'),
                      defaults.get(f'rule_name_zh_{i}', '')).props('maxlength=80')
                if isinstance(baseline, WeeklyPolicy):
                    from nicegui_app.ui.workload_settings import workload_label, workload_hint
                    field(f'rule_workload_weight_{i}', workload_label(),
                          defaults.get(f'rule_workload_weight_{i}', ''), 'number').props('min=0.25 max=4 step=0.25')
                    ui.label(workload_hint(business.business)).classes('text-sm')
                    if i != 1:
                        if defaults.get(f'rule_training_required_{i}') == 'true':
                            ui.label(L('須有當值日有效的培訓紀錄。', 'A valid training record is required on the duty date.')).classes('text-sm')
                        import json
                        from nicegui_app.ui.service_eligibility import ServiceEligibility
                        from nicegui_app.services.policy_form import eligibility_form_values
                        selected = eligibility_form_values(business.eligibility)
                        for key in selected:
                            if f'rule_{key}_{i}' in defaults:
                                selected[key] = json.loads(defaults[f'rule_{key}_{i}'])
                        ServiceEligibility(selected, workflow, field_index=i).classes('w-full').props(
                            f'data-testid=custom-eligibility-{i}')
                with ui.row().classes("w-full flex-wrap"):
                    with ui.column().classes("grow basis-40 min-w-0"):
                        field(f"room_{i}", f"{name} · {L('房間', 'Room')}", defaults[f"room_{i}"])
                    with ui.column().classes("grow basis-24 min-w-0"):
                        capacity = field(f"capacity_{i}", f"{name} · {L('所需人數', 'Prefects required')}", defaults[f"capacity_{i}"],
                                         "number").props("min=1 max=20 step=1")
                if isinstance(baseline, WeeklyPolicy) and i != 1:
                    with ui.expansion(L('分配方式', 'Assignment method')).classes('w-full').props(f'data-testid=custom-allocation-order-{i}'):
                        OrdinaryAllocationSettings(allocation_from_native(defaults, previous=baseline.allocation),
                            scoped_orders=json.loads(defaults[f'rule_allocation_orders_{i}']), field_index=i,
                            workflow=workflow, capacity_input=capacity).classes('w-full')
                from nicegui_app.ui.seat_display import SeatDisplayEditor
                SeatDisplayEditor(defaults[f"rule_seats_{i}"]).classes("w-full").props(f"data-cp-field=rule_seats_{i}")
                switch(f"rule_enabled_{i}", L(f"開放{name}", f"Enable {name}"))
                if isinstance(baseline, WeeklyPolicy) and i == 1:
                    with ui.expansion(L("設定 Duty Supervisor 當值人選", "Set Duty Supervisor assignees")).classes("w-full").props("data-testid=custom-assist-owners") as owners_panel:
                        owners_body = ui.column().classes("w-full")
                    loading = [False]
                    async def mount_owners(event):
                        if not event.value or loading[0]:
                            return
                        loading[0] = True
                        from nicegui_app.ui.roster_ui_common import run_roster_action
                        from nicegui_app.ui.page_shared import _OPERATION_FAILED
                        result = await run_roster_action(lambda: workflow.cp_people_choices(only_assist=True))
                        if result is _OPERATION_FAILED:
                            loading[0] = False
                            return
                        if owners_body.is_deleted:
                            return
                        from nicegui_app.ui.assist_owners import AssistOwners
                        with owners_body:
                            ui.label(L("為所有開放日的 Duty Supervisor 安排固定人選。臨時替補不會改動固定人選。",
                                "Choose the usual Duty Supervisor for each open duty. Temporary cover leaves those choices unchanged."))
                            AssistOwners(defaults["rule_assist_owners"], result).classes("w-full").props("data-cp-field=rule_assist_owners")
                    owners_panel.on_value_change(mount_owners)
                if isinstance(baseline, WeeklyPolicy):
                    ui.label(L("開放星期", "Open weekdays")).classes("text-sm")
                    with ui.row().classes("w-full flex-wrap"):
                        for day, name in enumerate(("一", "二", "三", "四", "五")):
                            with ui.column().classes("min-w-16"):
                                switch(f"rule_day_{i}_{day}", L(f"週{name}", ("Mon", "Tue", "Wed", "Thu", "Fri")[day]))
                for edge in ("start", "end"):
                    key = f"rule_service_{edge}_{i}"
                    field(key, L("服務開始" if edge == "start" else "服務結束", f"Service {edge}"), defaults[key], "time")
                switch(f"rule_linked_{i}", L("開放時間同服務時間（不採用下方開放輸入）", "Opening follows service (opening inputs below are ignored)"))
                for edge in ("start", "end"):
                    key = f"rule_opening_{edge}_{i}"
                    field(key, L("獨立開放開始" if edge == "start" else "獨立開放結束", f"Independent opening {edge}"), defaults[key], "time")
        if archived_names:
            ui.label(L('已封存，不列入這份更表：', 'Archived; excluded from this roster: ') + '、'.join(archived_names)).classes('text-sm').props('data-testid=custom-archived-summary')
