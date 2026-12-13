"""Reuse roster renderers under their actual operator or current-Head owner."""
from contextlib import contextmanager
from nicegui import run, ui
from nicegui_app.access_context import AccessMode
from nicegui_app.runtime import current_page_context


def head_workspace():
    return current_page_context().principal.mode is AccessMode.MEMBER


def get_roster_workflow():
    from nicegui_app.runtime import get_workflow, get_member_portal
    if not head_workspace():
        return get_workflow()
    portal = get_member_portal()
    workspace = portal.roster_workspace()
    # Authorization happens before a full workspace is rendered, and again in
    # each service transaction. A link is never itself a Head grant.
    portal._head_roster_call(lambda: None, operations=())
    return workspace


def roster_route(route):
    if head_workspace() and (route == '/rosters' or route.startswith(('/rosters/', '/rosters?'))):
        return '/members/head' + route
    if head_workspace() and route == '/prefects':
        return '/members/head/memberships'
    return route


def navigate_to(route):
    from nicegui_app.ui.navigation import navigate_to as navigate
    navigate(roster_route(route))


async def navigate_with_guard(route):
    """Keep role-scoped roster destinations attached to their page's edits."""
    from nicegui_app.ui.trial_navigation import navigate_with_page_guard
    await navigate_with_page_guard(roster_route(route))


def _watch_roster_reconnect(main):
    """Revalidate a retained page after a disconnect, without replaying its actions."""
    from nicegui_app.runtime import get_member_portal
    from nicegui_app.ui.member_mutation import remove_protected_content
    from nicegui_app.ui.member_surface import L

    portal = get_member_portal()
    client = ui.context.client
    disconnected = False
    # Dialogs are attached to the NiceGUI layout, outside the content column.
    def dialogs():
        return [item for item in client.elements.values() if isinstance(item, ui.dialog) and item is not retry]

    def pause():
        nonlocal disconnected
        if not main.is_deleted:
            disconnected = True
            main.set_visibility(False)
            for dialog in dialogs():
                dialog.classes(add="sy-roster-paused")

    async def resume():
        nonlocal disconnected
        if not disconnected or main.is_deleted:
            return
        disconnected = False
        try:
            await run.io_bound(portal._head_roster_call, lambda: None, operations=())
        except PermissionError:
            if not main.is_deleted:
                for dialog in dialogs():
                    dialog.delete()
                remove_protected_content(main)
        except Exception:
            if not main.is_deleted:
                disconnected = True
                retry.open()
            return
        if not main.is_deleted and not disconnected:
            retry.close()
            main.set_visibility(True)
            for dialog in dialogs():
                dialog.classes(remove="sy-roster-paused")

    ui.add_css(".q-dialog.sy-roster-paused { visibility: hidden; }")
    with ui.dialog().props("persistent") as retry, ui.card().classes("sy-dialog"):
        ui.label(L("暫時未能核對權限", "Access check unavailable")).props("role=alert")
        ui.button(L("重新核對權限", "Check access again"), on_click=resume)

    client.on_disconnect(pause)
    client.on_connect(resume)


@contextmanager
def roster_shell(*args, **kwargs):
    if head_workspace():
        from nicegui_app.ui.member_surface import surface, L
        request = ui.context.client.request
        path = request.url.path if request is not None else ''
        title = L('公平與服務報表', 'Fairness and service reports') if path.endswith('/reports') else (
            L('草稿與歷史', 'Drafts and history') if path.endswith('/history') else
            L('核對更表', 'Review roster') if '/rosters/' in path else L('排表與發布', 'Prepare and publish'))
        with surface(title).classes('max-w-none') as main:
            if path.startswith('/members/head/rosters'):
                _watch_roster_reconnect(main)
            yield main
    else:
        from nicegui_app.ui.shell import page_shell
        with page_shell(*args, **kwargs) as main:
            yield main
