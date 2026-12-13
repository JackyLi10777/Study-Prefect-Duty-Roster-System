"""Secondary directory actions, mounted only when requested."""
from uuid import uuid4
import inspect
from nicegui import ui
from nicegui_app.observability import record_operator_failure
from nicegui_app.ui.components import dialog
from nicegui_app.ui.i18n import t
from nicegui_app.ui.lazy_sections import lazy_expansion
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _run_with_progress
from nicegui_app.ui.person_labels import directory_person_options


def render_directory_management(workflow, people, *, flush, reviewed_version, full_edit, on_archived=None):
    def render():
        options = directory_person_options(people)
        selected = ui.select(label=t("select_prefect"), options=options, value=None, with_input=True).classes("sy-choice-wrap w-full").props("data-testid=directory-managed-person", remove="hide-selected fill-input")
        busy = [False]
        archived = set()
        async def edit():
            identity = selected.value
            if identity in options and identity not in archived and await flush():
                opened = full_edit(workflow.prefect(identity))
                if inspect.isawaitable(opened):
                    await opened
        async def archive():
            identity = selected.value
            if identity not in options or identity in archived or busy[0]:
                return
            busy[0] = True
            try:
                if not await flush():
                    return
                # Only this page's reviewed/saved version authorizes removal.
                version = reviewed_version(identity)
                command = f"prefect-archive-ui:{uuid4().hex}"
                with ui.element("div").classes("hidden") as owner, dialog(title=t("confirm_archive_prefect"), description=t("archive_prefect_warning"),
                        presentation="alert", test_id="archive-prefect-confirm") as modal:
                    ui.label(options[identity]).classes("font-semibold")
                    def confirm():
                        confirm_button.disable()
                        modal.submit(True)
                    with ui.row().classes("w-full justify-end gap-3"):
                        ui.button(t("cancel"), on_click=modal.close).props("flat")
                        confirm_button = ui.button(t("confirm_archive"), icon="archive", on_click=confirm).props("color=negative data-testid=confirm-archive-prefect")
                try:
                    confirmed = await modal
                finally:
                    owner.delete()
                if confirmed:
                    def settled(value):
                        if value is not _OPERATION_FAILED:
                            archived.add(identity)
                            choose()
                    result = await _run_with_progress(lambda: workflow.archive_prefect(identity, expected_version=version, command_id=command),
                        title_key="progress_prefect_archive_title", working_key="progress_prefect_archive_working", icon="person_off",
                        on_settled=settled,
                        on_conflict=lambda _: ui.notify(t("prefect_write_conflict"), type="warning", timeout=8000))
                    if result is not _OPERATION_FAILED:
                        settled(result)
                        try:
                            ui.notify(t("prefect_archived"), type="positive")
                            if on_archived is not None:
                                notification = on_archived()
                                if inspect.isawaitable(notification):
                                    await notification
                        except Exception as error:
                            reference = record_operator_failure(error, action='prefect_archive_result_presentation')
                            ui.notify(L('已封存；畫面未能更新，請重新讀取名冊核對，勿重複封存。',
                                        'The person was archived but the view could not update. Reload to review; do not archive again.')+' · '+reference, type='warning')
            finally:
                busy[0] = False
        with ui.row().classes("w-full flex-wrap"):
            edit_button = ui.button(t("edit_prefect"), icon="edit", on_click=edit).props("outline")
            archive_button = ui.button(t("archive_prefect"), icon="archive", on_click=archive).props("flat color=negative data-testid=open-archive-prefect")
        def choose():
            edit_button.set_enabled(selected.value in options and selected.value not in archived)
            archive_button.set_enabled(selected.value in options and selected.value not in archived)
        selected.on_value_change(lambda _: choose())
        choose()
    return lazy_expansion(f"{t('edit_prefect')} / {t('archive_prefect')}", icon="manage_accounts",
        test_id="directory-management", render=render)
