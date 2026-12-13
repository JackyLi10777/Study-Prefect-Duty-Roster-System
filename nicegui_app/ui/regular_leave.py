"""On-demand weekly leave editing; scheduling and publication stay server-owned."""
from datetime import timedelta
import logging
from uuid import uuid4

from nicegui import run, ui
from roster_policy import SchoolDay
from nicegui_app.ui.components import dialog
from nicegui_app.ui.i18n import day_label, t
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _run_with_progress
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.person_labels import class_detail, person_options
from nicegui_app.ui.reference_details import reference_details


async def open_regular_leave(workflow, monday):
    # The week is frozen when opened. Changing the underlying generator later
    # cannot silently move a reviewed absence to another week.
    with dialog(title=L("生成前請假", "Pre-generation leave"),
                description=L("先選人員及日期。保存請假不會自動重排既有草稿；請返回重新生成並核對。",
                              "Choose a person and date. Saving leave does not rearrange an existing draft; regenerate and review it."),
                presentation="sheet", test_id="regular-leave") as modal:
        ui.label(date_range_text(monday, monday + timedelta(days=4)))
        status = ui.label(L("正在讀取…", "Loading…")).classes("sy-dated-receipt").props("role=status aria-live=polite data-testid=regular-leave-status")
        people = ui.select({}, with_input=True, label=L("搜尋人員", "Search people")).classes("sy-choice-wrap w-full").props("data-testid=regular-leave-person", remove="hide-selected fill-input")
        dates = {day.name: f"{date_range_text(monday + timedelta(days=int(day)), monday + timedelta(days=int(day)))} · {day_label(day)}" for day in SchoolDay}
        selected_day = ui.select(dates, label=L("請假日期", "Leave date")).classes("w-full").props("data-testid=regular-leave-day")
        reason = ui.input(t("leave_reason")).classes("w-full").props("data-testid=regular-leave-reason")
        summary = ui.label().classes("sy-dated-receipt").props("data-testid=regular-leave-summary")
        records, busy, ready, intent = {}, [False], [False], [None]
        cancellation_intents = {}
        references = ui.column().classes("w-full")
        list_host = ui.column().classes("w-full")

        def update():
            if busy[0]:
                modal.props("persistent")
            else:
                modal.props(remove="persistent")
            valid = ready[0] and not busy[0] and people.value in people.options and selected_day.value in dates
            save.set_enabled(valid)
            refresh.set_enabled(not busy[0])
            close.set_enabled(not busy[0])
            for control in (people, selected_day, reason):
                control.set_enabled(ready[0] and not busy[0])
            summary.set_text(f"{people.options.get(people.value, '—')} · {dates.get(selected_day.value, '—')}")

        async def read():
            busy[0], ready[0] = True, False
            update()
            try:
                entries = await run.io_bound(lambda: workflow.pre_generation_leaves(monday, include_inactive=True))
                choices = await run.io_bound(workflow.cp_people_choices)
                if modal.is_deleted:
                    return
                records.clear()
                records.update({(item["prefectId"], item["day"]): item for item in entries})
                people.set_options(person_options((item.person_id, item.name, class_detail(item.class_name, item.form))
                                                 for item in choices))
                ready[0] = True
                list_host.clear()
                with list_host:
                    for entry in entries:
                        if entry["active"]:
                            with ui.row().classes("w-full items-center justify-between flex-wrap"):
                                ui.label(f"{people.options.get(entry['prefectId'], entry['prefectName'])} · {dates[entry['day']]}")
                                ui.button(t("cancel_leave"), on_click=lambda item=entry: cancel(item)).props(f"flat data-testid=regular-leave-cancel-{entry['id']}")
                return True
            except Exception as error:
                logging.getLogger(__name__).warning("leave_review_read_failed error_type=%s", type(error).__name__)
                status.set_text(L("未能讀取請假記錄，請保留本頁並重新讀取。", "Could not read leave records. Keep this page and refresh."))
                return False
            finally:
                busy[0] = False
                if not modal.is_deleted:
                    update()

        async def submit():
            if not ready[0] or busy[0] or people.value not in people.options or selected_day.value not in dates:
                return
            # Read the visible last character instead of a delayed value event.
            busy[0] = True
            update()
            try:
                note = await ui.run_javascript(f"(() => {{const el = document.getElementById('c{reason.id}'); return (el?.matches('input') ? el : el?.querySelector('input'))?.value ?? null;}})()", timeout=5)
                if not isinstance(note, str):
                    raise ValueError("Visible leave reason unavailable")
            except (ValueError, TimeoutError, RuntimeError):
                busy[0] = False
                status.set_text(L("未能讀取目前輸入，尚未保存。請保留內容並重試。", "Could not read the current input; nothing saved. Keep the content and retry."))
                update()
                return
            entry = records.get((people.value, selected_day.value))
            payload = (people.value, selected_day.value, str(note).strip(), entry["version"] if entry else 0)
            if intent[0] is None or intent[0][0] != payload:
                intent[0] = (payload, "regular-leave:" + uuid4().hex)
            command = intent[0][1]
            busy[0] = True
            update()
            result = await _run_with_progress(lambda: workflow.declare_leave(week_start=monday,
                prefect_id=payload[0], day=payload[1], reason=payload[2], expected_version=payload[3], command_id=command),
                title_key="progress_leave_title", working_key="progress_leave_working", icon="event_busy")
            busy[0] = False
            if modal.is_deleted:
                return
            references.clear()
            with references:
                reference_details((L("操作參考編號", "Command reference"), command))
            if result is not _OPERATION_FAILED:
                if await read():
                    status.set_text(L(f"請假已保存 · v{result['version']}\n既有草稿請重新生成並核對。",
                                      f"Leave saved · v{result['version']}\nRegenerate and review any existing draft."))
            else:
                status.set_text(L("未能確認保存，選擇已保留。已發布週表請改用崗位調整；版本衝突請重新讀取。",
                                  "Save not confirmed; selections retained. Use seat adjustments for published rosters, or refresh after a version conflict."))
            update()

        async def cancel(entry):
            if busy[0] or not ready[0]:
                return
            busy[0] = True
            update()
            with dialog(title=L("取消這筆請假？", "Cancel this leave?"),
                        description=f"{entry['prefectName']} · {dates[entry['day']]}",
                        presentation="alert", test_id="regular-leave-cancel-confirm") as confirmation:
                ui.button(L("確認取消請假", "Confirm cancellation"), on_click=lambda: confirmation.submit(True)).props("data-testid=regular-leave-confirm-cancel")
                ui.button(t("cancel"), on_click=confirmation.close).props("flat")
            try:
                confirmed = await confirmation
                if not confirmation.is_deleted:
                    confirmation.delete()
                if confirmed:
                    command = cancellation_intents.setdefault((entry["id"], entry["version"]), "regular-leave-cancel:" + uuid4().hex)
                    result = await _run_with_progress(lambda: workflow.cancel_pre_generation_leave(entry["id"],
                        expected_version=entry["version"], command_id=command),
                        title_key="progress_leave_cancel_title", working_key="progress_leave_cancel_working", icon="event_available")
                    if result is not _OPERATION_FAILED and await read():
                        status.set_text(t("leave_cancelled"))
            finally:
                if not confirmation.is_deleted:
                    confirmation.delete()
                busy[0] = False
                update()

        save = ui.button(t("declare_leave"), on_click=submit).props("data-testid=regular-leave-save")
        refresh = ui.button(L("重新讀取記錄", "Refresh records"), on_click=read).props("flat data-testid=regular-leave-refresh")
        close = ui.button(L("返回排班", "Back to roster"), on_click=modal.close).props("flat data-testid=regular-leave-close")
        for control in (people, selected_day):
            control.on_value_change(lambda _: update())
        update()
    modal.on("hide", lambda: modal.delete() if not modal.is_deleted else None)
    modal.open()
    if await read():
        status.set_text(L("只影響這一週的常規生成；已發布安排請使用崗位調整。", "Only affects this week's regular generation. Adjust published seats from the roster."))
