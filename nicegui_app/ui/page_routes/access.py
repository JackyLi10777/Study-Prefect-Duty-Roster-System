"""Local access-control console route."""

from nicegui import ui

from nicegui_app.access_context import AccessMode, Capability
from nicegui_app.runtime import current_page_context, get_workflow
from nicegui_app.ui.access_control import render_access_control_console
from nicegui_app.ui.date_display import history_time_text
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import t
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.lazy_sections import lazy_expansion
from nicegui_app.ui.page_access import (
    is_guest_mode as _is_guest_mode,
    render_restricted_capability as _render_restricted_capability,
)
from nicegui_app.ui.shell import page_shell


@ui.page("/access-control")
def access_control_page() -> None:
    context = current_page_context()
    principal = context.principal
    role = {
        AccessMode.ADMIN: "access_admin_mode",
        AccessMode.LOCAL_MAINTENANCE: "access_host_maintenance",
        AccessMode.GUEST: "access_guest_mode",
    }[principal.mode]
    with page_shell("/access-control"):
        ui.label(t("access_control")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        rows = [("access_summary_identity", t(role))]
        if principal.mode is AccessMode.ADMIN and "@" in principal.subject:
            rows.append(("access_summary_security", principal.subject))
        if principal.expires_at is not None:
            rows.append(("access_summary_session", history_time_text(principal.expires_at)))
        with ui.element("dl").classes("sw-access-summary w-full max-w-4xl").props(
            f'data-testid=access-status-summary aria-label="{attr(t("access_summary_title"))}"'
        ):
            for label_key, value in rows:
                with ui.element("div"):
                    with ui.element("dt"):
                        ui.label(t(label_key))
                    with ui.element("dd"):
                        ui.label(value)
        if _is_guest_mode():
            _render_restricted_capability(icon="admin_panel_settings")
        else:
            if principal.mode is AccessMode.LOCAL_MAINTENANCE:
                ui.link(L("設定成員授權信箱（本機維護）", "Configure authorized member mailboxes (local maintenance)"),
                    "/members/setup").classes("min-h-11").props("data-testid=access-member-setup")
            def render_technical() -> None:
                current_page_context().require(Capability.EXTERNAL_DELIVERY)
                render_access_control_console(get_workflow())

            lazy_expansion(t("access_technical_controls"), icon="admin_panel_settings",
                           test_id="access-technical-controls", render=render_technical).classes(
                "sy-surface sy-operations-panel max-w-4xl"
            )
