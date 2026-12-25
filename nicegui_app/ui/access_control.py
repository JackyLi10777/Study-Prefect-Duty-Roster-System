"""Operator-facing access controls for private editing and encrypted viewing."""

from __future__ import annotations

import json
import logging
from uuid import uuid4

from nicegui_app.ui.date_display import date_range_text, history_time_text
from nicegui import ui

from nicegui_app.access_context import Capability
from nicegui_app.deployment import DeploymentSettings
from nicegui_app.runtime import current_page_context
from nicegui_app.services.member_communications import configured_member_origin
from nicegui_app.services.public_roster_share import (
    PublicRosterShareMetadata,
    PublicRosterShareService,
    PublicRosterShareSettings,
)
from nicegui_app.ui.i18n import t
from nicegui_app.ui.components import action, bind_dialog_keyboard
from nicegui_app.ui.navigation import navigate_to
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _delete_dialog_after_close, _run_with_progress


def _external_share_allowed() -> bool:
    return current_page_context().allows(Capability.EXTERNAL_DELIVERY)


def _public_share_service(
    workflow,  # type: ignore[no-untyped-def]
    *,
    settings: PublicRosterShareSettings | None = None,
) -> PublicRosterShareService:
    """Construct the external service only after a server-side capability check."""

    current_page_context().require(Capability.EXTERNAL_DELIVERY)
    resolved_settings = settings or PublicRosterShareSettings.from_environment()
    return PublicRosterShareService(workflow, settings=resolved_settings)


def _render_external_share_restricted() -> None:
    with ui.element("section").classes(
        "sy-surface sy-restricted-state w-full max-w-3xl px-6 py-5"
    ).props("role=status data-testid=guest-public-share-restricted"):
        with ui.row().classes("items-start gap-3 no-wrap"):
            ui.icon("lock").classes("sy-fg-attention text-xl").props("aria-hidden=true")
            with ui.column().classes("gap-1 min-w-0"):
                ui.label(t("access_restricted_title")).classes("font-semibold")
                ui.label(t("access_restricted_body")).classes(
                    "text-sm leading-6 text-[var(--sy-muted)]"
                )


async def _copy_value(value: str, *, feedback=None) -> None:
    current_page_context().require(Capability.EXTERNAL_DELIVERY)
    if feedback is not None:
        feedback.set_text("")
    encoded = json.dumps(value, ensure_ascii=False)
    script = f"""
        (async () => {{
            const value = {encoded};
            try {{
                if (!navigator.clipboard?.writeText) throw new Error('clipboard-unavailable');
                await navigator.clipboard.writeText(value);
                return 'copied';
            }} catch (_error) {{
                window.prompt({json.dumps(t('copy_failed_manual'))}, value);
                return 'manual';
            }}
        }})()
    """
    try:
        result = await ui.run_javascript(script, timeout=5.0)
    except Exception:
        ui.notify(t("copy_failed_manual"), type="warning", timeout=5_000)
    else:
        if result == "copied":
            if feedback is None:
                ui.notify(t("public_share_copied"), type="positive")
            elif not feedback.is_deleted:
                feedback.set_text(t("access_copy_done"))
        else:
            ui.notify(t("copy_manual_prompt"), type="warning", timeout=5_000)


def _show_share_receipt(receipt) -> None:  # type: ignore[no-untyped-def]
    with ui.context.client.content, ui.element("div").classes("hidden") as owner, ui.dialog().props(
        "persistent data-testid=public-share-receipt-dialog"
    ) as dialog, ui.card().classes("sy-surface w-full max-w-2xl p-6"):
        with ui.row().classes("items-start gap-3 no-wrap"):
            ui.icon("link").classes("sy-fg-stable text-2xl").props("aria-hidden=true")
            with ui.column().classes("gap-1 min-w-0"):
                ui.label(t("public_share_created_title")).classes("text-lg font-semibold")
                ui.label(t("public_share_created_body")).classes(
                    "text-sm leading-6 text-[var(--sy-muted)]"
                )
        link_input = ui.input(
            label=t("public_share_link_label"), value=receipt.share_url
        ).props("readonly autocomplete=off data-testid=public-share-url").classes("w-full mt-5")
        ui.label(t("public_share_expiry", value=history_time_text(receipt.expires_at))).classes(
            "text-sm text-[var(--sy-muted)]"
        )
        with ui.row().classes("sy-mobile-actions w-full justify-end gap-3 mt-5 flex-wrap"):
            ui.button(t("close"), icon="close", on_click=dialog.close).props("flat")
            ui.button(
                t("public_share_copy"),
                icon="content_copy",
                on_click=lambda: _copy_value(str(link_input.value or receipt.share_url)),
            ).props("color=primary data-testid=copy-public-share")
    bind_dialog_keyboard(dialog)
    _delete_dialog_after_close(dialog, lifetime_owner=owner)
    dialog.open()


def _open_create_confirmation(service: PublicRosterShareService, roster_week_id, *, expected_version=None) -> None:
    current_page_context().require(Capability.EXTERNAL_DELIVERY)
    share_command_id = f"public-share-create-ui:{uuid4().hex}"
    submitted = False
    with ui.element("div").classes("hidden") as owner, ui.dialog().props(
        "data-testid=public-share-confirm-dialog"
    ) as dialog, ui.card().classes("sy-surface w-full max-w-lg p-6"):
        ui.label(t("public_share_confirm_title")).classes("text-lg font-semibold")
        ui.label(t("public_share_confirm_body")).classes(
            "text-sm leading-6 text-[var(--sy-muted)] mt-2"
        )

        async def create_share() -> None:
            nonlocal submitted
            if submitted:
                return
            current_page_context().require(Capability.EXTERNAL_DELIVERY)
            submitted = True
            dialog.close()
            # Progress and receipt must outlive the closing confirmation owner.
            with dialog.client.content:
                receipt = await _run_with_progress(
                    lambda: service.create_share(
                        roster_week_id,
                        command_id=share_command_id,
                        **({"expected_version": expected_version} if expected_version is not None else {}),
                    ),
                    title_key="public_share_progress_title",
                    working_key="public_share_progress_working",
                    icon="encrypted",
                )
                if receipt is not _OPERATION_FAILED:
                    _show_share_receipt(receipt)

        with ui.row().classes("sy-mobile-actions w-full justify-end gap-3 mt-5 flex-wrap"):
            ui.button(t("cancel"), icon="close", on_click=dialog.close).props("flat")
            ui.button(
                t("public_share_confirm_action"), icon="link", on_click=create_share
            ).props("color=primary data-testid=confirm-create-public-share")
    bind_dialog_keyboard(dialog)
    _delete_dialog_after_close(dialog, lifetime_owner=owner)
    dialog.open()


def render_roster_share_action(workflow, publication) -> None:  # type: ignore[no-untyped-def]
    """Render the deliberate share decision beside one published roster."""
    if not _external_share_allowed():
        _render_external_share_restricted()
        return
    settings = PublicRosterShareSettings.from_environment()
    with ui.element("section").classes("sy-surface w-full max-w-3xl px-6 py-5").props(
        "data-testid=published-roster-sharing"
    ):
        with ui.row().classes("w-full items-start justify-between gap-4 flex-wrap"):
            with ui.column().classes("gap-1 max-w-2xl"):
                ui.label(t("public_share_title")).classes("text-lg font-semibold")
                ui.label(t("public_share_intro")).classes(
                    "text-sm leading-6 text-[var(--sy-muted)]"
                )
            ui.button(
                t("access_open_console"),
                icon="admin_panel_settings",
                on_click=lambda: navigate_to("/access-control"),
            ).props("flat")
        if not settings.configured:
            ui.label(t("public_share_not_configured")).classes(
                "text-sm text-[var(--sy-muted)] mt-3"
            )
            return
        from nicegui_app.services.dated_document import internal_only_duties
        hidden = internal_only_duties(publication.plan)
        if not any((seat.key.duty_date, seat.key.business) not in hidden
                   for row in publication.plan.schedule.rows for seat in row.seats):
            ui.label(t("public_share_no_services")).classes("text-sm mt-3").props("role=status")
            return
        service = _public_share_service(workflow, settings=settings)
        ui.button(
            t("public_share_create"),
            icon="link",
            on_click=lambda: _open_create_confirmation(service, publication.identity, expected_version=publication.version),
        ).props("color=primary data-testid=create-public-share").classes("mt-4")


async def flush_publication_revocations(workflow, identity) -> None:
    """Delivery is outside the publication transaction; failures stay recoverable."""
    if not _external_share_allowed():
        return
    from nicegui import run
    try:
        pending = await run.io_bound(workflow.pending_external_share_revocations, source=identity, limit=256)
    except Exception as error:
        # The publication is already committed. A failed follow-up must never
        # suppress its receipt or invite resubmission of the roster change.
        logging.getLogger(__name__).warning("public_share_revocation_check_failed error_type=%s", type(error).__name__)
        ui.notify(t("public_share_pending_check_failed"), type="warning", timeout=12000)
        return
    share_ids = tuple(item["shareId"] for item in pending)
    if not share_ids:
        return
    result = await revoke_roster_shares(workflow, share_ids)
    if result is _OPERATION_FAILED:
        ui.notify(t("public_share_pending_check_failed"), type="warning", timeout=12000)
    elif result[1]:
        ui.notify(t("public_share_pending_partial", count=result[1]), type="warning", timeout=12000)


async def revoke_roster_shares(workflow, share_ids: tuple[str, ...]):  # type: ignore[no-untyped-def]
    """Bind delivery on the page. The guarded workflow rechecks access for each link."""
    if not share_ids:
        return (0, 0)
    try:
        service = _public_share_service(workflow)
    except PermissionError:
        return _OPERATION_FAILED

    def deliver() -> tuple[int, int]:
        failed = 0
        for share_id in share_ids:
            try:
                # The service also settles the local receipt after a successful revoke.
                service.revoke_share(share_id)
            except PermissionError:
                raise
            except Exception as error:
                workflow.fail_external_share_revocation(share_id, error_code=type(error).__name__)
                failed += 1
        return len(share_ids) - failed, failed

    return await _run_with_progress(
        deliver, title_key="public_share_revoke_progress_title",
        working_key="public_share_revoke_progress_working", icon="link_off", success_feedback=False,
        on_denied=lambda: None,  # the caller describes the outstanding links
    )


def _render_pending_revocations(
    area,
    workflow,  # type: ignore[no-untyped-def]
    *,
    settings: PublicRosterShareSettings,
    active_area=None,
    retried=False,
) -> None:
    """Expose a truthful recovery path for durable Viewer revocation work."""

    pending = workflow.pending_external_share_revocations()
    area.clear()
    if not pending:
        if retried:
            with area:
                ui.label(t("public_share_pending_cleared")).classes("py-3 font-semibold").props(
                    "role=status data-testid=link-retry-complete")
        return
    share_ids = tuple(str(item["shareId"]) for item in pending)
    with area, ui.element("section").classes(
        "sw-link-pending w-full"
    ).props("role=status data-testid=pending-public-share-revocations"):
        with ui.row().classes("w-full items-start gap-3 no-wrap"):
            ui.icon("link_off").classes("sy-fg-attention text-xl").props("aria-hidden=true")
            with ui.column().classes("gap-1 min-w-0 flex-1"):
                ui.label(t("public_share_pending_title", count=len(share_ids))).classes(
                    "font-semibold"
                )
                ui.label(t("access_retry_again" if retried else "public_share_pending_body")).classes(
                    "text-sm leading-6 text-[var(--sy-muted)]"
                )

                if not settings.configured:
                    ui.label(t("public_share_not_configured")).classes(
                        "text-sm text-[var(--sy-muted)] mt-2"
                    )
                    return

                async def retry_pending() -> None:
                    result = await revoke_roster_shares(workflow, share_ids)
                    if active_area is not None:
                        active_area.clear()
                    if result is _OPERATION_FAILED:
                        ui.notify(t("public_share_pending_check_failed"), type="warning", timeout=8000)
                        return
                    _render_pending_revocations(area, workflow, settings=settings, active_area=active_area,
                                                retried=True)

                ui.button(
                    t("public_share_pending_retry"),
                    icon="link_off",
                    on_click=retry_pending,
                ).props(
                    "outline color=primary data-testid=retry-pending-public-share-revocations"
                ).classes("mt-2")


def _render_active_shares(
    area,
    service: PublicRosterShareService,
    shares: list[PublicRosterShareMetadata],
    *,
    roster_week_id: int | None = None,
    refresh_pending=None,
) -> None:  # type: ignore[no-untyped-def]
    area.clear()
    visible = [item for item in shares if roster_week_id is None or item.roster_week_id == roster_week_id]
    with area:
        if not visible:
            ui.label(t("public_share_active_empty")).classes("text-sm text-[var(--sy-muted)]")
            return
        for share in visible:
            with ui.element("article").classes("sw-active-link w-full").props("data-testid=active-public-share"):
                with ui.column().classes("gap-1 min-w-0"):
                    ui.label(t("access_week_label", value=date_range_text(share.week_start, share.week_start))).classes(
                        "font-semibold")
                    ui.label(t("access_link_created", value=history_time_text(share.created_at, seconds=True))).classes(
                        "text-sm text-[var(--sy-muted)]")
                    ui.label(t("public_share_expiry", value=history_time_text(share.expires_at))).classes(
                        "text-sm text-[var(--sy-muted)]")

                def confirm_revoke(item: PublicRosterShareMetadata = share) -> None:
                    with ui.context.client.content, ui.element("div").classes("hidden") as owner, ui.dialog() as revoke_dialog:
                        with ui.card().classes("sy-surface w-full max-w-md p-6"):
                            title = ui.label(t("public_share_revoke_confirm_title")).classes("text-lg font-semibold")
                            revoke_dialog.props(f'aria-labelledby="{title.html_id}"')
                            ui.label(t("access_week_label", value=date_range_text(item.week_start, item.week_start)))
                            ui.label(t("access_link_created", value=history_time_text(item.created_at, seconds=True)))
                            ui.label(t("public_share_revoke_confirm_body")).classes(
                                "text-sm leading-6 text-[var(--sy-muted)] mt-2"
                            )

                            async def revoke() -> None:
                                current_page_context().require(Capability.EXTERNAL_DELIVERY)
                                revoke_dialog.close()
                                with area:
                                    result = await _run_with_progress(
                                        lambda: service.revoke_share(item.share_id),
                                        title_key="public_share_revoke_progress_title",
                                        working_key="public_share_revoke_progress_working",
                                        icon="link_off",
                                        on_failure=lambda _: ui.notify(t("access_link_error"), type="warning"),
                                    )
                                    if result is not _OPERATION_FAILED:
                                        ui.notify(t("public_share_revoked"), type="positive")
                                        remaining = [record for record in visible if record.share_id != item.share_id]
                                        _render_active_shares(area, service, remaining,
                                            roster_week_id=roster_week_id, refresh_pending=refresh_pending)
                                    else:
                                        area.clear()
                                    if refresh_pending:
                                        refresh_pending()

                            with ui.row().classes("sy-mobile-actions w-full justify-end gap-3 mt-5"):
                                ui.button(t("cancel"), on_click=revoke_dialog.close).props("flat autofocus")
                                ui.button(t("public_share_revoke"), icon="link_off", on_click=revoke).props(
                                    "color=negative data-testid=confirm-revoke-public-share"
                                )
                    bind_dialog_keyboard(revoke_dialog)
                    _delete_dialog_after_close(revoke_dialog, lifetime_owner=owner)
                    revoke_dialog.open()

                action(t("public_share_revoke"), icon="link_off", on_click=confirm_revoke,
                       variant="secondary", test_id="revoke-active-link")


def render_access_control_console(workflow) -> None:  # type: ignore[no-untyped-def]
    """Render the administrator console for the unified guest/operator website."""
    if not _external_share_allowed():
        _render_external_share_restricted()
        return
    deployment = DeploymentSettings.from_environment()
    settings = PublicRosterShareSettings.from_environment()
    service = _public_share_service(workflow, settings=settings)
    local_url = f"http://127.0.0.1:{deployment.port}"
    website = configured_member_origin()
    address = website or local_url

    with ui.column().classes("sw-access-console w-full gap-0"):
        pending_area = ui.column().classes("w-full gap-0")
        with ui.element("section").classes("sw-access-row").props("data-testid=operator-access-card"):
            with ui.column().classes("min-w-0 gap-1"):
                ui.label(t("access_operator_title" if website else "access_operator_remote")).classes("font-semibold")
                ui.label(address).classes("sw-access-address")
                if not website:
                    ui.label(t("access_operator_warp_note")).classes("sw-access-note")
                elif deployment.protect_with_access:
                    ui.label(t("access_operator_body")).classes("sw-access-note")
            with ui.row().classes("sw-address-copy items-center gap-2"):
                action(t("access_copy_address" if website else "access_copy_host"), icon="content_copy",
                       on_click=lambda: _copy_value(address, feedback=feedback),
                       variant="secondary", test_id="access-copy-address")
                feedback = ui.label().classes("text-sm font-semibold").props(
                    "role=status aria-live=polite data-testid=access-copy-result")
        with ui.element("section").classes("sw-access-row").props("data-testid=viewer-access-card"):
            with ui.column().classes("min-w-0 gap-1"):
                ui.label(t("access_viewer_title")).classes("font-semibold")
                if settings.configured:
                    ui.label(t("access_viewer_body")).classes("sw-access-note")
                    ui.label(t("access_share_from_roster")).classes("sw-access-note")
                else:
                    ui.label(t("public_share_not_configured")).classes("sw-access-note")
            if settings.configured:
                action(t("access_open_rosters"), icon="calendar_view_week",
                       on_click=lambda: navigate_to("/rosters/history"), variant="secondary",
                       test_id="console-open-rosters")

        def refresh_pending() -> None:
            try:
                _render_pending_revocations(pending_area, workflow, settings=settings, active_area=management_area)
            except PermissionError:
                pending_area.clear()
                management_area.clear()
                _render_external_share_restricted()

        async def load_active() -> None:
            current_page_context().require(Capability.EXTERNAL_DELIVERY)
            result = await _run_with_progress(
                service.list_shares,
                title_key="public_share_manage_progress_title",
                working_key="public_share_manage_progress_working",
                icon="manage_accounts",
            )
            if result is not _OPERATION_FAILED:
                _render_active_shares(management_area, service, list(result), refresh_pending=refresh_pending)

        if settings.configured:
            action(t("access_manage_links"), icon="refresh", on_click=load_active,
                   variant="quiet", test_id="load-public-shares")
        management_area = ui.column().classes("w-full gap-0")
        refresh_pending()
