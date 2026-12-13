"""Custom entry reuses the dated editor, calendar form and publication services."""
from nicegui import run, ui
from roster_core.cp_draft import CpDraft
from nicegui_app.ui.roster_context import get_roster_workflow as get_workflow
from nicegui_app.ui.cp_rosters import render_creation
from nicegui_app.ui.roster_context import navigate_with_guard as navigate_to
from nicegui_app.ui.page_shared import _next_monday
from nicegui_app.ui.roster_ui_common import L, status_text, install_roster_styles
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.roster_context import roster_shell as page_shell
from nicegui_app.ui.roster_tasks import (
    render_hub_navigation, render_saved_heading, render_empty_history,
    render_summary_identity, detail_destination,
)


def render_custom_hub(*, history=False, page=1, identity="", version=0, copy=False):
    install_roster_styles()
    workflow = get_workflow()
    with page_shell("/rosters", compact=True, workspace=True), ui.column().classes("sy-dated-work sy-weave-hub"):
        render_hub_navigation('custom', history=history, settings=bool(identity))
        if identity:
            try:
                reviewed = workflow.dated_draft_snapshot(identity)
                if reviewed.version != version or reviewed.draft.custom is None:
                    raise ValueError()
            except ValueError:
                ui.label(L("設定版本已變，請返回原表重新選擇。", "Settings changed. Return to the original roster and select again."))
                return
            ui.button(L("返回原表", "Back to roster"), on_click=lambda: navigate_to(f"/rosters/{identity}")).props("flat")
            if copy:
                ui.label(L("沿用這份表的設定建立新草稿，不複製安排或服務分鐘。日期及不可當值記錄請重新核對。",
                    "Use these settings for a new draft, without copying assignments or service minutes. Review dates and unavailability."))
                _render_creation_sources(workflow,
                    initial_profile="cp" if isinstance(reviewed.draft, CpDraft) else "weekly",
                    initial_copy=reviewed.draft,
                    initial_label=L(f"重用設定：{reviewed.draft.custom.title} · 草稿 v{reviewed.version}",
                                    f"Reused settings: {reviewed.draft.custom.title} · draft v{reviewed.version}"))
                return
            render_creation(workflow, reviewed=None if copy else reviewed,
                custom_profile="cp" if isinstance(reviewed.draft, CpDraft) else "weekly",
                source_label=L(f"修改原草稿設定 · v{reviewed.version}", f"Edit existing draft settings · v{reviewed.version}"))
            return
        if not history:
            if not workflow.dashboard_summary(_next_monday())["hasPrefects"]:
                ui.label(L("先建立名冊，再開始排班。", "Set up the directory before generating."))
                ui.button(L("建立名冊", "Set up directory"), on_click=lambda: navigate_to("/prefects"))
                return
            ui.label(L("自訂日期、地點與時段；先明確選擇沿用哪一套規則。", "Choose dates, rooms and hours. First select the rules to reuse."))
            _render_creation_sources(workflow)
        render_saved_heading(history=history)
        entries = workflow.dated_roster_summaries(mode="custom", page=page)
        if history and not entries:
            render_empty_history('custom')
        for item in entries if history else entries[:1]:
            with ui.row().classes("w-full justify-between items-center border-b py-3"):
                render_summary_identity(item)
                ui.button(L("查看", "View"), on_click=lambda value=item: navigate_to(
                    detail_destination(value.route_id, from_task='history' if history else '', page=page))).props("outline")
                ui.button(L("重用設定", "Reuse settings"), on_click=lambda value=item: navigate_to(
                    f"/rosters?mode=custom&custom_edit={value.draft_id}&custom_version={value.draft_version}&custom_copy=true")).props("flat")
                from nicegui_app.ui.custom_templates import template_dialog
                ui.button(L("存為範本", "Save as template"), on_click=lambda value=item: template_dialog(workflow,
                    source=(value.draft_id, value.draft_version, value.title))).props("flat data-testid=custom-save-template")
        with ui.row():
            if history and page > 1:
                ui.button(L("上一頁", "Previous"), on_click=lambda: navigate_to(f"/rosters/history?mode=custom&page={page-1}")).props("flat")
            if history and len(entries) == 20:
                ui.button(L("下一頁", "Next"), on_click=lambda: navigate_to(f"/rosters/history?mode=custom&page={page+1}")).props("flat")


def _render_creation_sources(workflow, *, initial_profile=None, initial_copy=None, initial_label=None):
    """Own one retained form; selecting a new settings source is explicit."""
    from roster_policy.configurable import CpPolicy
    from nicegui_app.ui.custom_templates import template_library

    active = {"container": None, "permit": None, "changing": False, "choosing": True, "epoch": 0}
    with ui.column().classes("w-full gap-3").props("data-testid=custom-source-workspace"):
        status = ui.label().props("role=status aria-live=polite data-testid=custom-source-status")
        chooser = ui.column().classes("w-full gap-3").props("data-testid=custom-source-chooser")
        form_body = ui.column().classes("w-full").props("data-testid=custom-source-form")

    def show_current():
        has_form = active["container"] is not None
        active.update(choosing=not has_form, epoch=active["epoch"] + 1)
        chooser.set_visibility(not has_form)
        form_body.set_visibility(has_form)

    def selection_epoch():
        return active["epoch"] if active["choosing"] and not chooser.is_deleted else None

    def open_chooser():
        # Do not clear controls, native values or the original form owner.
        active.update(choosing=True, epoch=active["epoch"] + 1)
        status.set_text(L("選擇另一個設定來源；取消會返回目前表單。尚未更改或生成。",
                          "Choose another settings source. Cancel returns to the current form; nothing has changed or been generated."))
        chooser.set_visibility(True)
        form_body.set_visibility(False)
        cancel.set_visibility(True)

    def mount(profile, label, *, template_settings=None, copy_source=None):
        previous = active["container"]
        with form_body:
            replacement = ui.column().classes("w-full")
            replacement.set_visibility(False)
            try:
                with replacement:
                    permit = render_creation(workflow, custom_profile=profile,
                        template_settings=template_settings, copy_source=copy_source,
                        source_label=label, on_change_source=open_chooser)
            except Exception:
                # Construction failed before replacement: restore the retained
                # form and preserve the original cause for its page owner.
                replacement.delete()
                show_current()
                raise
        active.update(container=replacement, permit=permit)
        if previous is not None:
            previous.delete()
        replacement.set_visibility(True)
        status.set_text(L("設定來源已帶入，尚未生成。請核對日期、房間與人手。",
                          "Settings loaded, not generated. Review dates, rooms and staffing."))
        show_current()

    async def apply(profile, label, *, template_settings=None, copy_source=None):
        epoch = selection_epoch()
        if active["changing"] or epoch is None:
            return
        active["changing"] = True
        try:
            permit = active["permit"]
            if permit is not None:
                accepted = await permit()
                if selection_epoch() != epoch:
                    return
                if not accepted:
                    show_current()
                    return
            mount(profile, label, template_settings=template_settings, copy_source=copy_source)
        finally:
            active["changing"] = False

    with chooser:
        ui.label(L("選擇設定來源", "Choose settings source")).classes("text-lg font-semibold").props("role=heading aria-level=2")
        ui.label(L("從規則開始、套用範本，或重用已保存排表的設定；不帶入舊安排、請假或服務時數。",
                   "Start from rules, use a template or reuse saved roster settings; old assignments, leave and service totals are excluded.")).classes("text-sm")
        cancel = ui.button(L("取消改選，返回目前表單", "Cancel selection and return to current form"),
            on_click=show_current).props("flat data-testid=custom-source-cancel")
        cancel.set_visibility(False)
        profile = ui.radio({"weekly": L("常規週表規則", "Regular roster rules"), "cp": "CP Test Revision"}).props("data-testid=custom-profile")
        async def select():
            if profile.value in {"weekly", "cp"}:
                await apply(profile.value, L("設定來源：常規週表規則", "Settings source: regular roster rules")
                    if profile.value == "weekly" else L("設定來源：CP Test Revision", "Settings source: CP Test Revision"))
        start = ui.button(L("使用這套規則", "Use these rules"), on_click=select).props("data-testid=custom-start")
        start.disable()
        profile.on_value_change(lambda event: start.set_enabled(event.value in {"weekly", "cp"}))

        async def apply_template(settings):
            await apply("cp" if isinstance(settings.policy, CpPolicy) else "weekly",
                L(f"設定來源：範本「{settings.name}」", f"Settings source: template “{settings.name}”"), template_settings=settings)
        template_library(workflow, apply_template, selection_epoch=selection_epoch)

        with ui.expansion(L("重用已保存排表的設定", "Reuse saved roster settings")).classes("w-full").props("data-testid=custom-reuse-library") as reuse:
            reuse_body = ui.column().classes("w-full")
        mounted = [False]
        async def load_reuse(event):
            if not event.value or mounted[0]:
                return
            epoch = selection_epoch()
            if epoch is None:
                return
            entries = await run.io_bound(lambda: workflow.dated_roster_summaries(mode="custom", page=1))
            if selection_epoch() != epoch:
                return
            options = {entry.draft_id: entry for entry in entries}
            with reuse_body:
                ui.label(L("選擇最近保存的排表，只帶入設定，生成前仍須重新核對。", "Choose a recently saved roster. Only settings are reused; review them before generating.")).classes("text-sm")
                if not options:
                    ui.label(L("目前沒有可重用的自訂排表。", "There are no saved custom rosters to reuse."))
                else:
                    source = ui.select({key: f"{entry.title} · {date_range_text(entry.week_start, entry.week_start)} · v{entry.draft_version}" for key, entry in options.items()},
                        label=L("重用設定來源", "Settings to reuse"), with_input=True).classes("sy-choice-wrap w-full").props("data-testid=custom-reuse-source", remove="hide-selected fill-input")
                    async def use_saved():
                        entry = options.get(source.value)
                        epoch = selection_epoch()
                        if entry is None or epoch is None:
                            return
                        reviewed = await run.io_bound(lambda: workflow.dated_draft_snapshot(entry.draft_id))
                        if selection_epoch() != epoch:
                            return
                        if reviewed.version != entry.draft_version or reviewed.draft.custom is None:
                            status.set_text(L("來源版本已變，請重新開啟排表後選擇。", "The source version changed. Reopen the roster and select again."))
                            return
                        await apply("cp" if isinstance(reviewed.draft, CpDraft) else "weekly",
                            L(f"重用設定：{reviewed.draft.custom.title} · 草稿 v{reviewed.version}",
                              f"Reused settings: {reviewed.draft.custom.title} · draft v{reviewed.version}"), copy_source=reviewed.draft)
                    ui.button(L("帶入這份設定", "Use these settings"), on_click=use_saved).props("outline data-testid=custom-reuse-apply")
            mounted[0] = True
        reuse.on_value_change(load_reuse)

    if initial_profile is not None:
        mount(initial_profile, initial_label, copy_source=initial_copy)
    else:
        show_current()


def open_custom_settings(editor):
    if editor.dirty or editor.saving or editor.recovery_pending:
        ui.notify(L("請先保存本頁修改及處理備份。", "Save page edits and resolve backup recovery first."))
        return
    return navigate_to(f"/rosters?mode=custom&custom_edit={editor.snapshot.schedule_id}&custom_version={editor.snapshot.version}")
