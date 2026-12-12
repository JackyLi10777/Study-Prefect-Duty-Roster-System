"""Reuse roster renderers under their actual operator or current-Head owner."""
from contextlib import contextmanager
from nicegui import ui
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
            yield main
    else:
        from nicegui_app.ui.shell import page_shell
        with page_shell(*args, **kwargs) as main:
            yield main
