"""Small member UI surface; shared components do not import route registration."""
from pathlib import Path
from nicegui import run, ui

from nicegui_app.ui.i18n import current_locale, render_locale, ZH_HK
from nicegui_app.ui.theme import apply_theme
from nicegui_app.ui.navigation import install_route_focus_management


def L(zh, en):
    return zh if current_locale() == ZH_HK else en


async def recheck_access(check, *args):
    """A cancelled NiceGUI worker may return None. Only a current grant permits delivery."""
    if await run.io_bound(check, *args) is not True:
        raise PermissionError('Access could not be confirmed.')


def has_study_work_access(grants):
    """Presentation of the live team grant or the administrator's selected scope."""
    return bool(grants and (grants.get('teamHead') or
                            grants.get('systemAdministrator') and grants.get('studyWorkYear') is not None))


def _watch_study_page(main, content, year):
    from nicegui_app.runtime import get_member_portal
    portal = get_member_portal()
    checking = False
    with main:
        retry = ui.column().props('role=status')
    retry.set_visibility(False)

    async def recheck():
        nonlocal checking
        if checking or content.is_deleted:
            return
        checking = True
        try:
            scope = await run.io_bound(portal.study_work_scope)
            valid = scope['selected'] and scope['systemAdministrator'] and scope['yearStart'] == year
        except PermissionError:
            valid = False
        except Exception:
            if not content.is_deleted:
                content.set_visibility(False)
                retry.set_visibility(True)
            return
        finally:
            checking = False
        if content.is_deleted:
            return
        if valid:
            retry.set_visibility(False)
            content.set_visibility(True)
            return
        main.clear()
        with main:
            ui.label(L('權限或工作範圍已變更。請重新選擇隊伍及學年。',
                       'Your access or scope changed. Select the team and school year again.')).props('role=alert')
            ui.link(L('返回系統管理', 'Return to system administration'), '/members/security/manage')

    with retry:
        ui.label(L('暫時未能核對此頁的隊伍工作範圍。', 'The team scope for this page could not be verified.'))
        ui.button(L('重新核對', 'Recheck access'), on_click=recheck)
    with main:
        ui.timer(15, recheck)
    ui.context.client.on_connect(recheck)


def workbench_theme():
    from nicegui_app.ui.theme import theme_preference, current_theme, apply_quasar_palette, initial_theme_head_html
    preference = theme_preference()
    dark = current_theme() == "dark"
    dark_mode = ui.dark_mode(value=None if preference == "system" else dark)
    apply_quasar_palette(dark)
    ui.add_head_html(initial_theme_head_html(preference) + '\n'
        '<link rel="stylesheet" href="/assets/css/sing-yin-tokens-v1.css">'
        '<link rel="stylesheet" href="/assets/css/sing-yin-base-v1.css">'
        '<link rel="stylesheet" href="/assets/css/sing-yin-components-v1.css">')
    return dark_mode


def surface(title, *, home=False, on_language_toggle=None):
    from nicegui_app.ui.trial_navigation import navigation_context, render as render_role_navigation
    from nicegui_app.runtime import current_page_context
    from nicegui_app.ui.shell import _install_auth_status_monitor
    role_navigation = navigation_context()
    try:
        principal = current_page_context().principal
    except PermissionError:
        # The route renders its own denial. Do not reuse a previously resolved menu.
        role_navigation = None
    else:
        _install_auth_status_monitor(principal)
    ui.add_css(Path(__file__).with_name('workbench_controls.css').read_text(encoding='utf8'))
    if home or role_navigation is not None:
        # Authenticated role pages share one workbench foundation.
        # Loading the legacy shell here would reintroduce its !important
        # control overrides on every page except the lightweight Member home.
        dark_mode = workbench_theme()
        ui.add_head_html(
            '<script defer src="/assets/runtime/music/sing-yin-music-controller.js" '
            'data-sy-runtime="music-controller"></script>')
        if not home:
            # Preserve the existing non-home interaction APIs without loading
            # the unrelated compatibility/narrative stylesheet stack.
            from nicegui_app.ui.motion import MOTION_HEAD_HTML
            ui.add_head_html(MOTION_HEAD_HTML)
    else:
        dark_mode = apply_theme()
    ui.page_title(title)
    from nicegui_app.ui.preferences import install_browser_audio_preferences
    install_browser_audio_preferences()
    # Use the content area below as the sole main landmark, with or without navigation.
    ui.context.client.content.parent_slot.parent.props('role=presentation')
    main = ui.column().classes("member-surface workbench-controls w-full max-w-3xl mx-auto gap-5 p-4 sm:p-6").props(
        "id=main-content role=main tabindex=-1").style(
        "min-width:0;padding-bottom:calc(max(32px,env(safe-area-inset-bottom)) + var(--sy-visual-viewport-bottom-inset,0px))")
    # Capture this document's locale during construction, before any socket work.
    # A queued assignment can arrive after the page is already usable.
    locale = current_locale()
    ui.context.client._sy_member_locale = locale
    language = 'en' if locale == 'en' else 'zh-Hant-HK'
    ui.add_head_html(f"<script>document.documentElement.lang = {language!r};</script>", shared=False)
    install_route_focus_management()
    from nicegui_app.ui.shell import _install_dirty_form_guard, _install_mobile_select_focus, _install_mobile_viewport_accessibility
    _install_dirty_form_guard()
    _install_mobile_select_focus()
    _install_mobile_viewport_accessibility()
    with render_locale(locale):
        main._trial_navigation_enabled = bool(role_navigation is not None and
            render_role_navigation(main, title, dark_mode=dark_mode, context=role_navigation,
                                   on_language_toggle=on_language_toggle))
    if main._trial_navigation_enabled:
        # The shared site controls are siblings of the business landmark, not
        # part of the content that keyboard users ask to skip to.
        main.props(remove='id role tabindex')
        with main:
            content = ui.column().classes('member-surface trial-page-content w-full').props(
                'id=main-content role=main tabindex=-1')
        content._trial_navigation_enabled = True
        path = ui.context.client.request.url.path
        if (role_navigation.get('studyWorkYear') is not None and
                (path.startswith('/members/head') or path == '/members/security/occupancy')):
            _watch_study_page(main, content, role_navigation['studyWorkYear'])
        return content
    return main
