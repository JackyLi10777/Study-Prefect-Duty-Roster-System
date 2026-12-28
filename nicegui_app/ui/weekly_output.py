"""On-demand output theme preview next to the roster editor."""
from nicegui_app.ui.date_display import date_selection_text
from nicegui import ui,run
from nicegui_app.services.dated_document import dated_document
from nicegui_app.services.export_appearance import ExportAppearance
from nicegui_app.services.head_roster_exports import HeadRosterExportOptions, prepare
from nicegui_app.services.weekly_output import official_weekly, preview_image_svg, preview_svg
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.roster_themes import DEFAULT_THEME, roster_theme_appearance, roster_theme_select, roster_preview_zoom


def _theme_preview_svg(document, theme, page):
    presentation = document.presentation
    appearance = roster_theme_appearance(theme)
    if appearance is None and official_weekly(presentation):
        return preview_svg(presentation)
    fixed = appearance is None and presentation.mode == 'weekly'
    options = HeadRosterExportOptions('png', page=page,
        style='fixed' if fixed else 'custom',
        appearance=None if fixed else (appearance or ExportAppearance()))
    section, _ = options.section(document)
    return preview_image_svg(section, prepare(document, options).file[2])


def render_weekly_preview(snapshot, *, read_current, read_profile=None, on_denied=None):
    document = dated_document(snapshot)
    presentation = document.presentation
    withdrawn = presentation.status == 'withdrawn'
    if withdrawn and not official_weekly(presentation):
        return
    sections = (presentation,) if presentation.mode == 'weekly' else presentation.date_pages()
    state = {'loading': False, 'revision': 0}

    def authorized_svg(theme, selected_page):
        if not document.matches_revision(read_current()):
            raise WorkflowConflictError("The preview source has changed.")
        if theme == DEFAULT_THEME:
            from nicegui_app.services.weekly_output import normalize_roster, preview_roster_svg, profile_date_limit
            from nicegui_app.services.roster_export_profile import built_in_profile
            profile = read_profile().profile if read_profile is not None else built_in_profile()
            dates = normalize_roster(document.presentation, profile).dates
            limit = profile_date_limit(profile)
            return ''.join(preview_roster_svg(document, profile, page=index + 1)
                           for index in range((len(dates) + limit - 1) // limit))
        return _theme_preview_svg(document, theme, selected_page)

    async def redraw(_=None):
        state['revision'] += 1
        if target.is_deleted:
            return
        zoom.set_visibility(False)
        if not disclosure.value:
            target.clear()
            return
        if state['loading']:
            return
        state['loading'] = True
        try:
            while not target.is_deleted and disclosure.value:
                revision = state['revision']
                key, selected_page = theme.value if theme else DEFAULT_THEME, page.value if page else 1
                if page is not None:
                    page.set_visibility(key != DEFAULT_THEME)
                target.clear()
                with target:
                    ui.label(L('正在準備預覽…', 'Preparing preview…')).props('role=status')
                try:
                    svg = await run.io_bound(authorized_svg, key, selected_page)
                except PermissionError:
                    if on_denied is not None:
                        on_denied()
                        return
                    svg = None
                    message = L('目前無法查看這份預覽。', 'This preview is unavailable with the current access.')
                except Exception as error:
                    svg = None
                    if isinstance(error, WorkflowConflictError):
                        message = L('更表已更新。請重新載入後核對預覽。', 'The roster changed. Reload before viewing the preview.')
                    else:
                        message = L('未能載入預覽。請重新開啟預覽。', 'Could not load the preview. Reopen to retry.')
                if target.is_deleted or not disclosure.value:
                    return
                if revision != state['revision']:
                    continue
                target.clear()
                with target:
                    if svg is None:
                        ui.label(message).props('role=status')
                    else:
                        with ui.element('div').classes('w-full sy-roster-sheet').props(
                            f'tabindex=0 role=region aria-label="{attr(L("更表預覽", "Roster preview"))}" data-testid=weekly-output-scroll'
                        ):
                            ui.html(svg, sanitize=False).classes('w-full').style('min-width:0')
                        zoom.set_visibility(True)
                return
        finally:
            state['loading'] = False

    with ui.expansion(L('更表樣式預覽', 'Roster style preview')).classes('w-full').style('min-width:0;max-width:100%').props('data-testid=weekly-output-preview') as disclosure:
        with ui.row().classes('w-full items-center gap-2 flex-wrap') as options:
            theme = None if withdrawn else roster_theme_select(on_change=redraw)
        page = None
        if len(sections) > 1:
            page = ui.select({i: f'{i}/{len(sections)} · ' + date_selection_text(day.duty_date for day in part.days).replace('\n', ' · ')
                              for i, part in enumerate(sections, 1)}, value=1, label=L('預覽頁面', 'Preview page'),
                             on_change=redraw).classes('w-full max-w-sm')
        target = ui.column().classes('w-full').style('min-width:0;display:grid;grid-template-columns:minmax(0,1fr)')
        with options:
            zoom = roster_preview_zoom(target, test_id='weekly-output-zoom')
    disclosure.on_value_change(redraw)
