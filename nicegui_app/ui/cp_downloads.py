"""One CP export dialog, one reviewed snapshot, one file per explicit action."""
from nicegui import run, ui

from nicegui_app.services.dated_document import dated_document
from nicegui_app.services.roster_export import render_roster_pdf
from nicegui_app.services.roster_image_export import render_calendar_png_page
from nicegui_app.ui.components import dialog
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.date_display import date_selection_text
from nicegui_app.ui.downloads import deliver_generated_download
from nicegui_app.ui.export_appearance import AppearanceInput, ExportAppearanceEditor
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.page_access import is_demo_export
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _run_with_progress
from nicegui_app.ui.roster_themes import current_roster_theme, roster_theme_appearance, roster_theme_label


def open_cp_download(workflow, publication):
    client = ui.context.client
    cached = getattr(client, "_sy_cp_download", None)
    if cached is not None and not cached.is_deleted:
        cached.open()
        return
    document = dated_document(publication)
    saved_draft = hasattr(publication, 'schedule_id')
    plan = publication.draft if saved_draft else publication.plan
    if document.presentation.mode not in {"cp", "custom"} or (not saved_draft and publication.status != "published"):
        raise ValueError("Select a saved draft or published CP/custom roster before downloading.")
    def current_source():
        from nicegui_app.services.dated_document import current_dated_snapshot
        return current_dated_snapshot(workflow, publication.schedule_id if saved_draft else publication.identity)
    state = {"busy": False, "open": True}
    appearance = AppearanceInput()
    theme = current_roster_theme()
    named_appearance = roster_theme_appearance(theme)
    practice = is_demo_export()
    with dialog(title=L("自訂 PDF／圖片", "Custom PDF / images") if document.presentation.mode == "custom" else L("CP PDF／圖片", "CP PDF / images"),
                description=L("共用款式與配色；PDF 包含全部日期，圖片按頁下載。", "Shared appearance and colors. PDF contains all dates; download images by page."),
                presentation="sheet", test_id="cp-download") as modal:
        with ui.column().classes("w-full gap-3") as controls:
            from nicegui_app.ui.roster_tasks import render_snapshot_identity
            render_snapshot_identity(publication, test_id='cp-download-source')
            ui.label(f"v{publication.version}").classes("text-sm").props("data-testid=cp-download-version")
            status = ui.label().classes("w-full break-words").props("role=status aria-live=polite data-testid=cp-download-status")
            ui.label(L("檔案語言：English", "File language: English")).classes("text-sm")

            theme_caption = ui.label().classes('text-sm').props('data-testid=cp-export-theme')
            if named_appearance is not None:
                theme_caption.set_text(L('更表主題', 'Roster theme') + ' · ' + roster_theme_label(theme))
            custom_appearance = ui.checkbox(L('自訂匯出配色', 'Custom export colors')).props('data-testid=cp-export-custom-colors')
            custom_appearance.set_visibility(named_appearance is not None)

            def uses_custom_appearance():
                return named_appearance is None or bool(custom_appearance.value)

            def changed(event):
                if not uses_custom_appearance():
                    return
                try:
                    if appearance.accept(event.args):
                        palette.acknowledge(appearance)
                        status.set_text(L("請調整文字與底色對比後再下載。", "Adjust text/background contrast before downloading.") if appearance.error else L("款式已更新。", "Appearance updated."))
                except ValueError:
                    status.set_text(L("無法讀取款式，請重新選擇。", "Appearance could not be read; select it again."))
            palette_mode = f"custom-{plan.schedule.mode.value}" if document.presentation.mode == "custom" else "cp"
            palette = ExportAppearanceEditor(english=current_locale() == "en", on_change=changed, mode=palette_mode).classes("w-full")

            def refresh_appearance():
                palette.set_visibility(uses_custom_appearance())
                theme_caption.set_visibility(not uses_custom_appearance())

            custom_appearance.on_value_change(lambda _: refresh_appearance())
            refresh_appearance()
            with ui.expansion(L("校徽與頁尾", "Crest and footer") if saved_draft else L("校徽", "Crest")).classes("w-full"):
                crest = ui.checkbox(L("顯示校徽", "Show crest"), value=True)
                footer = ui.checkbox(L("顯示頁尾說明", "Show footer note"), value=False) if saved_draft else None
            sections = document.presentation.date_pages()
            options = {i: f"{i}/{len(sections)} · " + date_selection_text(day.duty_date for day in section.days).replace('\n', ' · ')
                       for i, section in enumerate(sections, 1)}
            selected = ui.select(options, value=1, with_input=len(options) > 15,
                label=L("圖片頁面（每頁最多十日期）", "Image page (up to ten dates)")).classes("w-full").props("data-testid=cp-image-page")
            selected.set_visibility(not saved_draft)

            async def export(kind):
                if state["busy"] or not state["open"]:
                    return
                state["busy"] = True
                controls.props("inert")
                try:
                    custom = uses_custom_appearance()
                    packet = None
                    if custom:
                        packet = await palette.run_method("snapshot", timeout=5)
                        if not state["open"] or modal.is_deleted:
                            return
                        appearance.accept(packet)
                        palette.acknowledge(appearance)
                        if appearance.error:
                            status.set_text(L("配色未通過，輸入保留。", "Colors are invalid; input is retained."))
                            return
                    colors = appearance.value if custom else named_appearance
                    options_snapshot = (bool(crest.value), bool(footer and footer.value), selected.value, colors)
                    show_crest, show_footer, page, colors = options_snapshot
                    def work():
                        if current_source() != publication:
                            raise ValueError("This publication changed; reopen its current version.")
                        args = dict(language="en", practice=practice, show_crest=show_crest,
                                    show_footer_note=show_footer, appearance=colors)
                        result = render_roster_pdf(document, **args) if kind == "pdf" else render_calendar_png_page(document, page=page, **args)
                        if current_source() != publication:
                            raise ValueError("Publication changed during rendering; reopen its current version.")
                        return result
                    result = await _run_with_progress(work,
                        title_key="progress_export_title" if kind == "pdf" else "progress_roster_image_title",
                        working_key="progress_export_working" if kind == "pdf" else "progress_roster_image_working",
                        icon="picture_as_pdf" if kind == "pdf" else "image", success_feedback=False)
                    if not state["open"] or modal.is_deleted:
                        return
                    final = await palette.run_method("snapshot", timeout=5) if custom else None
                    if not state["open"] or modal.is_deleted:
                        return
                    current_colors = appearance.value if uses_custom_appearance() else named_appearance
                    if (final != packet or custom != uses_custom_appearance()
                            or options_snapshot != (bool(crest.value), bool(footer and footer.value), selected.value, current_colors)):
                        status.set_text(L("選擇已更改，請重新生成。", "Options changed; generate again."))
                        return
                    if result is _OPERATION_FAILED:
                        status.set_text(L("未能下載；請核對連線及目前發布版本，選擇已保留。", "Download failed; check the connection and current publication. Choices remain."))
                    else:
                        media_type = 'application/pdf' if kind == 'pdf' else 'image/png'
                        from nicegui_app.access_context import AccessMode
                        if getattr(workflow, 'access_mode', None) is AccessMode.MEMBER:
                            from nicegui_app.ui.downloads import single_use_download_script
                            ticket = await run.io_bound(lambda: workflow.portal.head_issue_export(document,
                                (result.filename, media_type, result.content)))
                            if not state['open'] or modal.is_deleted:
                                return
                            ui.run_javascript(single_use_download_script('/api/generated-download/' + ticket.token,
                                result.filename, L('下載失敗，請核對身份及此版本。', 'Download failed; check access and this version.'),
                                expected_media_type=media_type))
                            delivered = True
                        else:
                            delivered = deliver_generated_download(result.content, result.filename, media_type=media_type)
                        if delivered:
                            status.set_text(L("已開始下載；請查看瀏覽器下載項目。", "Download started; check the browser's downloads."))
                except (ValueError, TypeError, TimeoutError):
                    if state["open"] and not modal.is_deleted:
                        status.set_text(L("未能讀取完整選擇，請重試。", "Could not read the complete selection; retry."))
                finally:
                    state["busy"] = False
                    if not controls.is_deleted:
                        controls.props(remove="inert")
            ui.button(L("下載完整 PDF", "Download complete PDF"), icon="picture_as_pdf", on_click=lambda: export("pdf")).props("data-testid=cp-download-pdf")
            if not saved_draft:
                ui.button(L("下載這頁 PNG", "Download this PNG page"), icon="image", on_click=lambda: export("png")).props("outline data-testid=cp-download-png")
        ui.button(L("關閉", "Close"), on_click=modal.close).props("flat")
    def close():
        state["open"] = False
        palette.release_image()
        modal.delete()
    modal.on("hide", close)
    client._sy_cp_download = modal
    modal.open()
