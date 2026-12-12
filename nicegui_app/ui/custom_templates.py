"""Lazy template library; applying only prefills a new, unconfirmed form."""
from uuid import uuid4
import json
from inspect import isawaitable
from nicegui import ui
from nicegui_app.ui.components import dialog
from nicegui_app.ui.roster_ui_common import L, run_roster_action, show_receipt
from nicegui_app.ui.page_shared import _OPERATION_FAILED


def template_dialog(workflow, *, source=None, template=None, on_saved=None):
    title = L("保存為獨立範本", "Save as independent template") if source else L("編輯範本設定", "Edit template settings")
    with dialog(title=title, description=L("只保存設定，不帶入人員、請假、批准依據或服務時數。日期及 Assist. in charge 負責人須重新核對。",
            "Settings only: no people, leave, approval evidence or service totals. Review dates and Assist. in charge owners on use."),
            presentation="sheet", test_id="template-dialog") as modal:
        name = ui.input(L("範本名稱", "Template name"), value=source[2] if source else template.settings.name).classes("w-full").props("maxlength=80 data-testid=template-name")
        name.on("compositionstart", js_handler="(event) => {event.target.dataset.templateComposing = 'true'}")
        name.on("compositionend", js_handler="(event) => {event.target.dataset.templateComposing = 'false'}")
        post_inputs = {}
        if template is not None:
            from nicegui_app.ui.business_labels import business_label
            from nicegui_app.ui.seat_display import SeatDisplayEditor
            ui.label(L("只更新這份範本。已生成的草稿和發布版本保留原設定。",
                       "Only this template is updated. Existing drafts and publications retain their settings."))
            for post in template.settings.policy.businesses:
                with ui.expansion(business_label(post.business, post.display_name, post.display_name_zh)).classes("w-full"):
                    display = ui.input(L("英文名稱（選填）", "English name (optional)"),
                        value=post.display_name or "").props("maxlength=80").classes("w-full")
                    display_zh = ui.input(L('中文名稱（選填，供操作介面使用）', 'Chinese name (optional, for the interface)'),
                        value=post.display_name_zh or '').props('maxlength=80').classes('w-full')
                    room = ui.input(L("預設地點", "Default location"), value=post.room or "").props("maxlength=80").classes("w-full")
                    seats = SeatDisplayEditor(json.dumps(post.seat_display)).classes("w-full")
                    post_inputs[post.business.value] = {"name": display.id, "name_zh": display_zh.id, "room": room.id, "seats": seats.id}
                    from roster_policy.configurable import WeeklyPolicy
                    if isinstance(template.settings.policy, WeeklyPolicy):
                        from nicegui_app.ui.workload_settings import workload_label, workload_hint, workload_validation
                        weight = ui.input(workload_label(), value='' if post.workload_weight is None else str(post.workload_weight),
                            validation=workload_validation).classes('w-full').props('type=number min=0.25 max=4 step=0.25')
                        weight.props['hint'] = workload_hint(post.business)
                        post_inputs[post.business.value]['workload_weight'] = weight.id
                        if post.business.value != 'assist_in_charge':
                            from nicegui_app.ui.service_eligibility import ServiceEligibility
                            from nicegui_app.services.policy_form import eligibility_form_values
                            eligibility = ServiceEligibility(eligibility_form_values(post.eligibility), roles_only=True).classes('w-full')
                            post_inputs[post.business.value]['eligibility'] = eligibility.id
        status = ui.label().props("role=status data-testid=template-receipt")
        intent, busy = [None], [False]
        async def save():
            if busy[0]:
                return
            busy[0] = True
            button.disable()
            close_button.disable()
            modal.props("persistent")
            try:
                value = await ui.run_javascript(f"""(() => {{const node=document.getElementById('c{name.id}');
                    const input=node?.matches('input')?node:node?.querySelector('input');
                    return input && input.dataset.templateComposing !== 'true' ? input.value : null;}})()""")
                if type(value) is not str or not value.strip():
                    status.set_text(L("請完成名稱輸入，再保存。", "Finish the name before saving."))
                    return
                details = await ui.run_javascript("""(() => {
                    const mapping = POST_INPUTS;
                    return Object.fromEntries(Object.entries(mapping).map(([post, fields]) =>
                        [post, Object.fromEntries(Object.entries(fields).map(([key, id]) => {
                            const root = document.getElementById('c' + id);
                            const control = root?.matches('input') ? root : root?.querySelector('input');
                            return [key, control?.value ?? null];
                        }))]));
                })()""".replace("POST_INPUTS", json.dumps(post_inputs))) if post_inputs else None
                signature = (value, details)
                if intent[0] is None or intent[0][0] != signature:
                    intent[0] = (signature, f"template:{uuid4().hex}")
                result = await run_roster_action(lambda: workflow.save_custom_template(source[0], expected_draft_version=source[1],
                    name=value, command_id=intent[0][1]) if source else workflow.update_custom_template(template.identity,
                    expected_version=template.version, name=value, post_display=details, command_id=intent[0][1]))
                if modal.is_deleted:
                    return
                if result is not _OPERATION_FAILED:
                    show_receipt(status, result)
                    name.disable()
                    if on_saved:
                        on_saved()
                    return
            except (ValueError, TypeError, TimeoutError):
                if not modal.is_deleted:
                    status.set_text(L("未能確認保存，輸入已保留；請完成輸入或重新連線後重試。", "Save not confirmed; input retained. Finish input or reconnect and retry."))
            finally:
                busy[0] = False
                if not modal.is_deleted:
                    modal.props(remove="persistent")
                    button.set_enabled(name.enabled)
                    close_button.enable()
        button = ui.button(L("保存範本", "Save template"), on_click=save).props("data-testid=template-save")
        close_button = ui.button(L("關閉", "Close"), on_click=modal.close).props("flat")
    modal.on("hide", modal.delete)
    modal.open()


def template_library(workflow, on_use, *, selection_epoch=None):
    with ui.expansion(L("使用已保存範本", "Saved templates")).classes("w-full").props("data-testid=template-library") as panel:
        host = ui.column().classes("w-full")
    mounted, page, archived = [False], [1], [False]
    @ui.refreshable
    def listing():
        entries = workflow.custom_templates(page=page[0], archived=archived[0])
        if not entries:
            ui.label(L("此頁沒有範本。可在自訂歷史保存一份表的設定。", "No templates on this page. Save roster settings from Custom history."))
        for item in entries:
            with ui.column().classes("w-full border-b py-3 gap-2"):
                ui.label(f"{item.settings.name} · v{item.version}").classes("font-medium break-words")
                with ui.row().classes("flex-wrap"):
                    if item.active:
                        async def use(value=item):
                            epoch = selection_epoch() if selection_epoch is not None else None
                            if selection_epoch is not None and epoch is None:
                                return
                            current = await run_roster_action(lambda: workflow.custom_template(value.identity))
                            if selection_epoch is not None and selection_epoch() != epoch:
                                return
                            if current is _OPERATION_FAILED:
                                return
                            if current != value or not current.active:
                                ui.notify(L("範本已變，請重新選擇。", "Template changed; select again."))
                                listing.refresh()
                                return
                            selection = on_use(current.settings)
                            if isawaitable(selection):
                                await selection
                        ui.button(L("套用設定", "Use settings"), on_click=use).props(f"outline data-testid=template-use-{item.identity}")
                        def rename(value=item):
                            # Own the dialog outside the refreshable result row:
                            # replacing that row must not delete its save receipt.
                            with host:
                                template_dialog(workflow, template=value, on_saved=listing.refresh)
                        ui.button(L("編輯範本設定", "Edit template settings"), on_click=rename).props("flat")
                    def change(value=item):
                        with dialog(title=L("封存範本？", "Archive template?") if value.active else L("恢復範本？", "Restore template?"),
                                description=L("不影響已生成的表；封存後仍可恢復。", "Existing rosters are unchanged; archived templates can be restored."),
                                presentation="alert", test_id="template-archive-confirm") as confirmation:
                            command = f"template-state:{uuid4().hex}"
                            async def confirm():
                                confirm_button.disable()
                                result = await run_roster_action(lambda: workflow.update_custom_template(value.identity,
                                    expected_version=value.version, active=not value.active, command_id=command))
                                if result is not _OPERATION_FAILED:
                                    show_receipt(receipt, result)
                                    confirmation.close()
                                    listing.refresh()
                                else:
                                    confirm_button.enable()
                            confirm_button = ui.button(L("確認", "Confirm"), on_click=confirm).props("data-testid=template-confirm-state")
                            ui.button(L("取消", "Cancel"), on_click=confirmation.close).props("flat")
                        confirmation.on("hide", confirmation.delete)
                        confirmation.open()
                    ui.button(L("封存", "Archive") if item.active else L("恢復", "Restore"), on_click=change).props("flat")
        with ui.row():
            def turn(delta):
                page[0] += delta
                listing.refresh()
            if page[0] > 1:
                ui.button(L("上一頁", "Previous"), on_click=lambda: turn(-1)).props("flat")
            if len(entries) == 20:
                ui.button(L("下一頁", "Next"), on_click=lambda: turn(1)).props("flat")
    receipt = None
    def mount(event):
        nonlocal receipt
        if not event.value or mounted[0]:
            return
        mounted[0] = True
        with host:
            def filter_changed(event):
                archived[0], page[0] = event.value, 1
                listing.refresh()
            ui.switch(L("顯示已封存", "Show archived"), on_change=filter_changed).props("data-testid=template-archived")
            receipt = ui.label().props("role=status data-testid=template-library-receipt")
            listing()
    panel.on_value_change(mount)
    return panel
