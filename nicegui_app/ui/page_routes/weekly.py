"""Roster URLs dispatch only to the dated, versioned workspace.

Historical numeric-week editors remain recoverable in Git and matching old
release bundles, never reachable through the fresh-database application.
"""
from nicegui import ui

from nicegui_app.services.dated_draft_types import draft_identity
from nicegui_app.services.workflow_types import WorkflowError
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.roster_context import navigate_to, roster_shell as page_shell
from roster_core.publication import PublicationId, PublicationError


@ui.page("/rosters")
def rosters_page(mode: str = "weekly", cp_edit: str = "", cp_version: int = 0,
                 custom_edit: str = "", custom_version: int = 0, custom_copy: bool = False) -> None:
    if mode == "custom" and custom_edit:
        from nicegui_app.ui.custom_rosters import render_custom_hub
        render_custom_hub(identity=custom_edit, version=custom_version, copy=custom_copy)
    elif mode == "cp" and cp_edit:
        from nicegui_app.ui.cp_rosters import render_cp_settings
        render_cp_settings(cp_edit, cp_version)
    else:
        from nicegui_app.ui.dated_rosters import render_hub
        render_hub(mode=mode)


@ui.page("/rosters/new")
def generate_roster_page() -> None:
    navigate_to("/rosters")


@ui.page("/rosters/history")
def roster_history_page(page: int = 1, mode: str = "weekly") -> None:
    from nicegui_app.ui.dated_rosters import render_hub
    render_hub(history=True, page=page, mode=mode)


def _unavailable_roster() -> None:
    english = current_locale() == "en"
    with page_shell("/rosters", compact=True):
        with ui.column().classes("gap-3").props("role=status data-testid=roster-unavailable-state"):
            ui.label("Open a current roster" if english else "請開啟目前版本的值班表").classes("text-lg font-semibold")
            ui.label("This link is invalid or belongs to an earlier rehearsal version. Previous data has not been changed."
                     if english else "這個連結無效，或屬於較早的演練版本；先前資料沒有被改動。")
            ui.button("Open rosters" if english else "開啟值班表", on_click=lambda: navigate_to("/rosters")).props(
                "data-testid=back-to-roster-hub")


def _open_workspace(identity: str, *, adjustment: bool = False, from_task: str = '', page: int = 1) -> None:
    try:
        from nicegui_app.ui.roster_tasks import history_context
        history_context(from_task, page)
        if identity.startswith("ROSTER-"):
            PublicationId(identity)
        else:
            draft_identity(identity)
    except (WorkflowError, PublicationError, ValueError):
        _unavailable_roster()
        return
    from nicegui_app.ui.dated_rosters import render_detail
    render_detail(identity, adjustment=adjustment, from_task=from_task, page=page)


@ui.page("/rosters/{roster_week_id}")
def roster_detail_page(roster_week_id: str, from_task: str = '', page: int = 1) -> None:
    _open_workspace(roster_week_id, from_task=from_task, page=page)


def _head_page(render):
    from nicegui_app.ui.roster_context import get_roster_workflow, head_workspace
    try:
        if not head_workspace():
            raise PermissionError("Use a signed-in school account for this workspace.")
        get_roster_workflow()
        render()
    except PermissionError:
        from nicegui_app.ui.member_surface import surface, L
        with surface(L('Head 排表工作區', 'Head roster workspace')):
            ui.label(L('請核對本學年的 Head 隊籍，或以系統管理員身份選擇導學風紀隊工作範圍。',
                'Check your Head membership for this school year or select the Study Prefects scope as a system administrator.')).props('role=status')
            from nicegui_app.ui.trial_navigation import navigation_context, guarded_navigation_link
            if (navigation_context() or {}).get('systemAdministrator'):
                guarded_navigation_link(ui.link(L('選擇隊伍工作範圍', 'Choose team work scope'), '/members/security/manage?task=study'))


# Keep the in-memory editor and its original command across a brief network change.
# Readback and writes still use the current Head scope and draft version.
@ui.page('/members/head/rosters', reconnect_timeout=20)
def head_rosters_page(mode: str = 'weekly', cp_edit: str = '', cp_version: int = 0,
                      custom_edit: str = '', custom_version: int = 0, custom_copy: bool = False):
    _head_page(lambda: rosters_page(mode, cp_edit, cp_version, custom_edit, custom_version, custom_copy))


@ui.page('/members/head/rosters/history')
def head_roster_history_page(page: int = 1, mode: str = 'weekly'):
    _head_page(lambda: roster_history_page(page, mode))


@ui.page('/members/head/rosters/{roster_week_id}', reconnect_timeout=20)
def head_roster_detail_page(roster_week_id: str, from_task: str = '', page: int = 1):
    _head_page(lambda: _open_workspace(roster_week_id, from_task=from_task, page=page))


@ui.page('/members/head/reports')
def head_reports_page():
    def render():
        from nicegui_app.ui.roster_context import get_roster_workflow, roster_shell
        from nicegui_app.ui.service_reports import render_service_reports
        with roster_shell('/rosters'):
            from nicegui_app.ui.trial_navigation import register_page_leave_guard
            # Only this dedicated page has no editable business state. Embedded
            # reports must retain their containing editor's leave guard.
            register_page_leave_guard(lambda: True)
            render_service_reports(get_roster_workflow(), pdf_preview=True)
    _head_page(render)


@ui.page("/adjustments")
def adjustments_page() -> None:
    navigate_to("/rosters")


@ui.page("/rosters/{roster_week_id}/adjustments")
def adjustment_detail_page(roster_week_id: str, from_task: str = '', page: int = 1) -> None:
    _open_workspace(roster_week_id, adjustment=True, from_task=from_task, page=page)
