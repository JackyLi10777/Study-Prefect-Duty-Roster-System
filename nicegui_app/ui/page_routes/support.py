"""Local-first incident feedback for verified administrators and guests."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import sys
from uuid import uuid4

from nicegui import events, ui, run

from nicegui_app.access_context import AccessMode, Capability
from nicegui_app.application_mode import current_application_mode
from nicegui_app.config import POLICY_VERSION
from nicegui_app.contact import FEEDBACK_EMAIL, mailto_href
from nicegui_app.observability import new_operation_reference, record_operator_failure
from nicegui_app.gateway_identity import ADMIN_SESSION_MAX_SECONDS
from nicegui_app.release_evidence import release_source_fingerprint
from nicegui_app.runtime import current_page_context, get_member_portal
from nicegui_app.services.support_incidents import (
    ALLOWED_ROUTE_CATEGORIES,
    ALLOWED_WORKFLOW_ACTIONS,
    AttachmentInput,
    IncidentReportInput,
    IncidentNotFoundError,
    IncidentValidationError,
    INCIDENT_ID_PATTERN,
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENTS,
    MAX_REPRODUCTION_STEPS,
    MAX_REPRODUCTION_STEP_CHARACTERS,
    OP_REFERENCE_PATTERN,
    REQ_REFERENCE_PATTERN,
    SupportCapacityError,
    SupportIncidentError,
    SupportInbox,
)
from nicegui_app.ui.components import action, list_upload_button, status
from nicegui_app.ui.downloads import deliver_generated_download
from nicegui_app.ui.html_safety import attr, text
from nicegui_app.ui.i18n import current_locale, t
from nicegui_app.ui.operation_gate import OPERATION_LOCK_KEY
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _run_with_progress
from nicegui_app.ui.shell import page_shell
from nicegui_app.ui.lazy_sections import lazy_expansion
from nicegui_app.ui.member_surface import surface, L


@dataclass
class _SupportDetails:
    """Defaults exist before controls; retained controls bind to these values."""
    route: str
    workflow_action: str
    impact: str = ""
    frequency: str = ""
    last_good: str = ""
    operation_reference: str = ""
    request_reference: str = ""


_ATTACHMENT_MEDIA_TYPES = {
    ".txt": "text/plain",
    ".json": "application/json",
    ".png": "image/png",
}


def _option_label(value: str) -> str:
    key = f"support_option_{value}"
    translated = t(key)
    return translated if translated != key else value.replace("_", " ").title()


_ROUTE_CATEGORY_BY_PATH = {
    "/": "dashboard",
    "/rosters": "rosters",
    "/prefects": "prefects",
    "/handover": "handover",
    "/settings": "settings",
    "/access-control": "access_control",
    "/platform": "platform",
    "/engineering": "engineering",
    "/system-architecture": "system_architecture",
    "/getting-started": "getting_started",
    "/guide": "guide",
    "/devotional": "devotional",
    "/view": "viewer",
}


def _support_defaults(source_path: str) -> tuple[str, str]:
    """Infer safe, stable diagnostic metadata from the source route."""

    normalized = "/" + str(source_path or "").split("?", 1)[0].strip("/")
    if normalized == "//":
        normalized = "/"
    if normalized.startswith("/rosters/"):
        return "roster_workflow", "page_view"
    return _ROUTE_CATEGORY_BY_PATH.get(normalized, "other"), "page_view"


def _support_source_path() -> str:
    try:
        requested = str(ui.context.client.request.query_params.get("source", ""))
    except (AttributeError, RuntimeError):
        return ""
    normalized = "/" + requested.split("?", 1)[0].strip("/")
    return normalized if normalized in _ROUTE_CATEGORY_BY_PATH or normalized.startswith("/rosters/") else ""


def _safe_optional_reference(value: object, pattern: re.Pattern[str]) -> tuple[str, ...]:
    normalized = str(value or "").strip().upper()
    if not normalized:
        return ()
    if not pattern.fullmatch(normalized):
        raise IncidentValidationError("invalid support reference")
    return (normalized,)


def _guest_report_markup(source_path: str = "") -> str:
    required_fields = (
        ("expected", "support_expected", True),
        ("actual", "support_actual", True),
        ("steps", "support_reproduction", True),
    )
    optional_fields = (
        ("impact", "support_impact", False),
        ("frequency", "support_frequency", False),
        ("last-good", "support_last_good", False),
    )

    def render_fields(fields: tuple[tuple[str, str, bool], ...]) -> str:
        rendered: list[str] = []
        for identifier, label_key, required in fields:
            suffix = " *" if required else f" ({text(t('optional'))})"
            required_attribute = "required" if required else ""
            rendered.append(
                f'<label class="sy-support-browser-field" for="sy-support-{attr(identifier)}">'
                f'<span>{text(t(label_key))}{suffix}</span>'
                f'<textarea id="sy-support-{attr(identifier)}" maxlength="4000" '
                f'{required_attribute}></textarea></label>'
            )
        return "".join(rendered)

    route_default, action_default = _support_defaults(source_path)
    route_options = "".join(
        f'<option value="{attr(value)}" {"selected" if value == route_default else ""}>{text(_option_label(value))}</option>'
        for value in sorted(ALLOWED_ROUTE_CATEGORIES)
    )
    action_options = "".join(
        f'<option value="{attr(value)}" {"selected" if value == action_default else ""}>{text(_option_label(value))}</option>'
        for value in sorted(ALLOWED_WORKFLOW_ACTIONS)
    )
    email_action = (
        f'<button type="button" id="sy-support-browser-email">{text(t("support_email_action"))}</button>'
        if FEEDBACK_EMAIL else ""
    )
    return f"""
    <section class="sy-support-browser" data-testid="guest-browser-only-support"
      data-required-message="{attr(t('support_required_error'))}"
      data-copy-failed-message="{attr(t('support_guest_copy_failed'))}"
      data-default-route="{attr(route_default)}" data-default-workflow="{attr(action_default)}"
      data-email="{attr(FEEDBACK_EMAIL)}" data-locale="{attr(current_locale())}">
      <form id="sy-support-browser-form" novalidate>
        <div class="sy-support-browser-grid">
          {render_fields(required_fields)}
        </div>
        <details class="sy-support-details" id="sy-support-details" data-testid="support-progressive-details">
          <summary>{text(t('support_add_details'))}</summary>
          <div id="sy-support-details-content"></div>
          <template>
          <div class="sy-support-browser-grid">
            <label class="sy-support-browser-field" for="sy-support-route"><span>{text(t('support_route_category'))}</span>
              <select id="sy-support-route">{route_options}</select></label>
            <label class="sy-support-browser-field" for="sy-support-action"><span>{text(t('support_workflow_action'))}</span>
              <select id="sy-support-action">{action_options}</select></label>
            {render_fields(optional_fields)}
          </div>
          </template>
        </details>
        <p id="sy-support-browser-error" class="sy-field-error" role="alert" aria-live="polite"></p>
        <div class="sy-support-browser-actions">
          <button type="submit" class="sy-support-browser-primary">{text(t('support_guest_build'))}</button>
          <button type="reset" class="sy-support-browser-reset">{text(t('support_guest_reset'))}</button>
        </div>
        <output id="sy-support-browser-result" aria-live="polite"></output>
        <div id="sy-support-browser-result-actions" class="sy-support-browser-actions" hidden>
          <button type="button" id="sy-support-browser-download">{text(t('support_guest_download'))}</button>
          <button type="button" id="sy-support-browser-copy">{text(t('support_guest_copy'))}</button>
          {email_action}
        </div>
      </form>
    </section>
    """


def _render_guest_support(source_path: str) -> None:
    ui.add_head_html('<script defer src="/assets/motion/support-feedback-v1.js"></script>')
    ui.html(_guest_report_markup(source_path), sanitize=False).classes("w-full")


# Keep only the exact read-only check (inbox, incident and manifest digest).
# The UI loop owns these short-lived checks, never a login or the report text.
_pending_checks = {}


def _report_owner(principal):
    return sha256(f"{principal.mode.value}\0{principal.subject}".encode()).digest()


def _pending_for(owner):
    now = monotonic()
    for lookup, (_, deadline) in tuple(_pending_checks.items()):
        if deadline <= now:
            del _pending_checks[lookup]
    return [lookup for lookup, (scope, _) in _pending_checks.items() if scope == owner]


def _render_admin_support(source_path: str) -> None:
    context = current_page_context()
    context.require(Capability.PERSISTENT_WRITE)
    owner = _report_owner(context.principal)
    pending = _pending_for(owner)
    attachments: list[AttachmentInput] = []
    route_default, action_default = _support_defaults(source_path)
    state = dict(phase='editing', lost_access=False, operation=None, receipt=None, lookup=None, checking=False, uploads=0, transferring=False)
    receipts = []
    controls = []
    detail_controls = {}

    with ui.element("section").classes("sy-operations-panel sy-support-admin w-full") as form_owner:
        if pending:
            with ui.column().classes("w-full") as recovery:
                recover = action(t('support_resume_check'), icon='receipt_long', variant='secondary',
                    on_click=lambda: recover_previous(), test_id='resume-support-check')
                recovery_status = ui.label().props('role=status')
        with ui.element("div").classes("sy-support-form-grid w-full") as report_fields:
            expected = ui.textarea(label=t("support_expected")).props("maxlength=4000 autogrow").classes("w-full")
            actual = ui.textarea(label=t("support_actual")).props("maxlength=4000 autogrow").classes("w-full")
            reproduction = ui.textarea(label=t("support_reproduction")).props("maxlength=6000 autogrow").classes("w-full")
        controls.extend((expected, actual, reproduction))
        details = _SupportDetails(route_default, action_default)
        attachment_summary = uploader = None

        def render_details() -> None:
            nonlocal attachment_summary, uploader
            if not has_report_access():
                return
            with ui.element("div").classes("sy-support-form-grid w-full"):
                detail_controls['route'] = ui.select(
                    label=t("support_route_category"),
                    options={value: _option_label(value) for value in sorted(ALLOWED_ROUTE_CATEGORIES)},
                    value=route_default,
                ).bind_value(details, "route").classes("w-full")
                detail_controls['workflow_action'] = ui.select(
                    label=t("support_workflow_action"),
                    options={value: _option_label(value) for value in sorted(ALLOWED_WORKFLOW_ACTIONS)},
                    value=action_default,
                ).bind_value(details, "workflow_action").classes("w-full")
                detail_controls['impact'] = ui.textarea(label=t("support_impact") + f" ({t('optional')})").bind_value(details, "impact").props("maxlength=4000 autogrow").classes("w-full")
                detail_controls['frequency'] = ui.input(label=t("support_frequency") + f" ({t('optional')})").bind_value(details, "frequency").props("maxlength=500").classes("w-full")
                detail_controls['last_good'] = ui.input(label=t("support_last_good") + f" ({t('optional')})").bind_value(details, "last_good").props("maxlength=1000").classes("w-full")
                detail_controls['operation_reference'] = ui.input(label=t("support_operation_reference") + f" ({t('optional')})").bind_value(details, "operation_reference").props(
                    "maxlength=11 autocomplete=off"
                ).classes("w-full")
                detail_controls['request_reference'] = ui.input(label=t("support_request_reference") + f" ({t('optional')})").bind_value(details, "request_reference").props(
                    "maxlength=12 autocomplete=off"
                ).classes("w-full")

            ui.label(t("support_attachments")).classes("font-semibold mt-2")
            ui.label(t("support_attachment_rules")).classes("sy-reading-measure text-xs leading-5 text-[var(--sy-muted)]")
            attachment_summary = ui.column().classes("w-full gap-1")
            pending = ui.label(t('support_upload_pending')).classes('text-sm').props(
                'role=status data-testid=support-upload-pending')
            pending.set_visibility(False)

            def invalidate_preview():
                preview_consent.set_value(False)
                if preview_dialog.value:
                    preview_dialog.close()

            def transfer_busy(active: bool):
                # Browser transfer starts before NiceGUI can read the file.
                state['transferring'] = active
                pending.set_visibility(active)
                if state['phase'] == 'editing':
                    preview_button.set_enabled(not active)
                    if active:
                        invalidate_preview()
                if not active:
                    uploader.reset()

            def remove_attachment(attachment, row):
                if state['phase'] != 'editing' or row.is_deleted:
                    return
                if not has_report_access():
                    return
                invalidate_preview()
                attachments.remove(attachment)
                row.delete()

            async def accept_attachment(event: events.UploadEventArguments) -> None:
                if not has_report_access():
                    return
                suffix = Path(event.file.name).suffix.lower()
                media_type = _ATTACHMENT_MEDIA_TYPES.get(suffix)
                if state['phase'] != 'editing':
                    return
                state['uploads'] += 1
                try:
                    content = await event.file.read()
                finally:
                    state['uploads'] -= 1
                if not has_report_access():
                    return
                if state['phase'] != 'editing':
                    return
                if media_type is None or len(content) > MAX_ATTACHMENT_BYTES or len(attachments) >= MAX_ATTACHMENTS:
                    ui.notify(t("support_attachment_rejected"), type="negative")
                    return
                invalidate_preview()
                attachment = AttachmentInput(
                    filename=event.file.name, media_type=media_type, content=content,
                    consent_at_utc=datetime.now(timezone.utc).isoformat(),
                )
                attachments.append(attachment)
                with attachment_summary, ui.row().classes("w-full items-center gap-2") as row:
                    ui.label(t("support_attachment_added", name=event.file.name)).classes("flex-1 min-w-0 break-words text-sm")
                    remove = action(t("support_remove_attachment"), icon="close", variant="quiet",
                        on_click=lambda: remove_attachment(attachment, row))
                    remove.props['aria-label'] = t('support_remove_attachment') + ' ' + event.file.name

            uploader = ui.upload(
                label=t("support_attachments"),
                multiple=True,
                max_file_size=MAX_ATTACHMENT_BYTES,
                max_total_size=MAX_ATTACHMENT_BYTES * MAX_ATTACHMENTS,
                max_files=MAX_ATTACHMENTS,
                on_upload=accept_attachment,
                on_rejected=lambda: ui.notify(t("support_attachment_rejected"), type="negative"),
                auto_upload=True,
            ).props("accept=.txt,.json,.png").classes("w-full")
            list_upload_button(uploader, choose=t("support_choose_attachments"),
                cancel=t("cancel"), test_id="support-choose-files")
            uploader.on("start", lambda: transfer_busy(True), args=[])
            uploader.on("finish", lambda: transfer_busy(False), args=[])
            uploader.on("failed", lambda: ui.notify(t("support_attachment_interrupted"), type="warning"), args=[])
            controls.extend((*detail_controls.values(), uploader))
            for control in (*detail_controls.values(), uploader):
                control.set_enabled(state['phase'] == 'editing')

        details_section = lazy_expansion(t("support_add_details"), icon="add_circle_outline",
            test_id="support-progressive-details", render=render_details).classes("sy-support-details")
        save_status = ui.label().classes('w-full whitespace-pre-line break-words').props(
            'role=status aria-live=polite data-testid=support-save-result')
        result_area = ui.column().classes("w-full")
        result_area.set_visibility(False)
        with ui.dialog().props('persistent data-testid=support-save-preview') as preview_dialog, ui.card().classes("sy-dialog w-full max-w-xl p-6"):
            ui.label(t("support_preview_title")).classes("sy-dialog-title")
            ui.label(t("support_preview_body")).classes("sy-dialog-description")
            preview_summary = ui.label().classes("text-sm leading-6 whitespace-pre-line")
            preview_consent = ui.checkbox(t("support_consent"))
            consent_error = ui.label().classes("text-sm").props("role=alert data-testid=support-consent-error")
            preview_consent.on_value_change(lambda _: consent_error.set_text(""))
            with ui.row().classes("w-full justify-end gap-3 mt-4"):
                cancel_preview = action(t("cancel"), icon="close", on_click=preview_dialog.close, variant="quiet")
                save_button = action(t("support_save_action"), icon="save", variant="primary", test_id="save-support-incident")

        def validate_form() -> tuple[str, ...] | None:
            steps = tuple(line.strip() for line in str(reproduction.value or "").splitlines() if line.strip())
            if not str(expected.value or "").strip() or not str(actual.value or "").strip() or not steps:
                ui.notify(t("support_required_error"), type="negative")
                return None
            if len(steps) > MAX_REPRODUCTION_STEPS or any(len(step) > MAX_REPRODUCTION_STEP_CHARACTERS for step in steps):
                ui.notify(t("support_step_limit", steps=MAX_REPRODUCTION_STEPS, length=MAX_REPRODUCTION_STEP_CHARACTERS), type="warning")
                return None
            try:
                _safe_optional_reference(details.operation_reference, OP_REFERENCE_PATTERN)
                _safe_optional_reference(details.request_reference, REQ_REFERENCE_PATTERN)
            except IncidentValidationError:
                ui.notify(t("support_reference_error"), type="negative")
                return None
            return steps

        def show_receipt_actions(*, saved: bool, readback: bool) -> None:
            show_fields = not saved and not state['lost_access']
            report_fields.set_visibility(show_fields)
            details_section.set_visibility(show_fields)
            save_status.set_visibility(not saved or readback)
            can_check = state['phase'] == 'unknown' and state['lookup'] is not None
            check_button.set_visibility(can_check)
            check_button.set_enabled(can_check and not state['checking'])
            preview_button.set_visibility(state['phase'] == 'editing')
            new_button.set_enabled(saved)
            new_button.set_visibility(saved)
            readback_button.set_enabled(readback)
            readback_button.set_visibility(readback)
            receipt_actions.set_visibility(saved or readback or can_check)

        def open_preview() -> None:
            if state['phase'] != 'editing' or not has_report_access():
                return
            if state['transferring'] or state['uploads']:
                ui.notify(t('support_upload_pending'), type='warning')
                return
            steps = validate_form()
            if steps is None:
                return
            characters = sum(len(str(value or "")) for value in (
                expected.value,
                actual.value,
                reproduction.value,
                details.impact,
                details.frequency,
                details.last_good,
            ))
            preview_summary.text = t(
                "support_preview_summary",
                route=_option_label(str(details.route)),
                action=_option_label(str(details.workflow_action)),
                characters=characters,
                attachments=len(attachments),
            )
            if receipts:
                result_area.set_visibility(False)
                show_receipt_actions(saved=False, readback=True)
            preview_consent.set_value(False)
            consent_error.set_text("")
            preview_dialog.open()

        async def save_incident() -> None:
            if state['phase'] != 'editing' or preview_dialog.is_deleted:
                return
            if state['transferring'] or state['uploads']:
                ui.notify(t('support_upload_pending'), type='warning')
                return
            if form_owner.client.storage.get(OPERATION_LOCK_KEY):
                consent_error.set_text(t("operation_already_running"))
                return
            if not preview_consent.value:
                consent_error.set_text(t("support_consent_error"))
                return
            steps = validate_form()
            if steps is None:
                preview_dialog.close()
                return
            operation_id = new_operation_reference()
            try:
                active_context = current_page_context()
                active_context.require(Capability.PERSISTENT_WRITE)
                if _report_owner(active_context.principal) != owner:
                    raise PermissionError("Support account changed.")
                page_request_reference = active_context.request_reference.strip().upper()
                request_references = list(_safe_optional_reference(details.request_reference, REQ_REFERENCE_PATTERN))
                if REQ_REFERENCE_PATTERN.fullmatch(page_request_reference) and page_request_reference not in request_references:
                    request_references.append(page_request_reference)
                report = IncidentReportInput(
                    source="admin_ui",
                    actor_mode="admin",
                    route_category=str(details.route),
                    workflow_action=str(details.workflow_action),
                    expected_behavior=str(expected.value or ""),
                    actual_behavior=str(actual.value or ""),
                    reproduction_steps=steps,
                    impact=str(details.impact or ""),
                    frequency=str(details.frequency or ""),
                    last_known_good=str(details.last_good or ""),
                    operation_references=tuple({operation_id, *_safe_optional_reference(details.operation_reference, OP_REFERENCE_PATTERN)}),
                    request_references=tuple(request_references),
                    safe_error_type="operator_report",
                    safe_code_locations=(f"route:{details.route}",),
                )
            except PermissionError as error:
                reference = record_operator_failure(
                    error,
                    action="create_support_incident",
                    reference=operation_id,
                )
                receipt_access_lost(refused=reference)
                return

            application_mode = current_application_mode()
            active_locale = current_locale()
            attachment_snapshot = tuple(attachments)
            prepared = []
            refusal = None

            def create_incident():
                # The waiter may leave before on_failure runs. Only a known
                # refusal before preparation can safely unlock the report.
                nonlocal refusal
                try:
                    return write_incident()
                except SupportIncidentError as error:
                    if not prepared:
                        refusal = error
                    raise

            def write_incident():  # type: ignore[no-untyped-def]
                source_fingerprint, _ = release_source_fingerprint()
                return SupportInbox().create_incident(
                    report,
                    application_version=os.getenv("SING_YIN_RELEASE_VERSION", POLICY_VERSION),
                    source_fingerprint=source_fingerprint,
                    application_mode=application_mode.mode,
                    environment={
                        "platform_family": platform.system().lower(),
                        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
                        "locale": active_locale,
                    },
                    health_summary={"capture": "ok"},
                    events=({
                        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                        "category": "operator_report",
                        "outcome": "submitted",
                    },),
                    attachments=attachment_snapshot,
                    on_prepared=prepared.append,
                )

            state.update(phase='in_flight', operation=operation_id, receipt=None)
            set_form_locked(True)
            show_receipt_actions(saved=False, readback=False)
            save_status.set_text(t('support_save_pending', reference=operation_id))
            settled = [False]

            def retain_receipt(summary):
                if settled[0]:
                    return
                settled[0] = True
                # This service has no command deduplication. Never resend an
                # unacknowledged create, even after its waiting caller ends.
                if summary is _OPERATION_FAILED or summary is None:
                    if refusal is None:
                        state.update(phase='unknown', lookup=prepared[0] if prepared else None)
                        if prepared:
                            if len(_pending_checks) >= 64:
                                _pending_checks.pop(next(iter(_pending_checks)))
                            _pending_checks[prepared[0]] = (owner, monotonic() + ADMIN_SESSION_MAX_SECONDS)
                    if form_owner.is_deleted:
                        return
                    # Worker callbacks have no active page for access or locale lookups.
                    with form_owner:
                        if refusal is not None:
                            save_failed(refusal)
                            return
                        if not has_report_access():
                            show_receipt_actions(saved=False, readback=False)
                            return
                        preview_dialog.close()
                        for field in (expected, actual, reproduction):
                            field.props('readonly')
                            field.enable()
                        show_receipt_actions(saved=False, readback=False)
                        save_status.set_text(t('support_save_unknown', reference=operation_id))
                    return
                accept_receipt(summary)

            def save_failed(error):
                if form_owner.is_deleted or state['operation'] != operation_id or state['phase'] == 'saved':
                    return
                if isinstance(error, SupportIncidentError) and not prepared:
                    # Validation and capacity refusals precede publication.
                    # A failed rename, on the other hand, must be reconciled.
                    settled[0] = True
                    state.update(phase='editing', operation=None, receipt=None)
                    if not has_report_access():
                        return
                    preview_consent.set_value(False)
                    preview_dialog.close()
                    set_form_locked(False)
                    show_receipt_actions(saved=False, readback=bool(receipts))
                    key = 'support_save_full' if isinstance(error, SupportCapacityError) else 'support_not_saved'
                    save_status.set_text(t(key, reference=operation_id))
                elif not state['lost_access']:
                    save_status.set_text(t('support_save_unknown', reference=operation_id))

            summary = await _run_with_progress(
                create_incident,
                title_key="progress_support_save_title",
                working_key="progress_support_save_working",
                icon="support_agent",
                operation_reference=operation_id,
                on_failure=save_failed,
                on_settled=retain_receipt,
            )
            # A progress UI error may return before the worker has settled.
            if summary is not _OPERATION_FAILED:
                retain_receipt(summary)

        def receipt_access_lost(*, refused=None):
            if form_owner.is_deleted or preview_dialog.is_deleted:
                return
            preview_dialog.close()
            state['lost_access'] = True
            if not history.is_deleted:
                history.delete()
            if pending and not recovery.is_deleted:
                recovery.delete()
            if state['phase'] in {'editing', 'saved'}:
                saved = state['phase'] == 'saved'
                form_owner.clear()
                with form_owner:
                    message = (t('support_saved') + ' ' if saved else '') + t('support_receipt_denied')
                    if refused:
                        message = t('support_save_failed')
                    ui.label(message).props('role=alert data-testid=support-saved-denied')
                    ui.link(L('重新登入', 'Sign in again'), '/auth/login').classes('sy-feedback-channel-action')
                    if refused:
                        from nicegui_app.ui.reference_details import reference_details
                        reference_details((L('支援編號', 'Support reference'), refused))
                return
            # A denied lookup does not tell us whether the report was saved.
            # Keep the original lookup for a return of access, never re-submit.
            result_area.clear()
            with result_area:
                ui.link(L('重新登入（另開分頁）', 'Sign in again (new tab)'), '/auth/login', new_tab=True
                        ).classes('sy-feedback-channel-action').props('data-testid=support-sign-in rel=noopener')
            result_area.set_visibility(True)
            report_fields.set_visibility(False)
            details_section.set_visibility(False)
            preview_button.set_visibility(False)
            readback_button.set_visibility(False)
            if state['lookup'] is None:
                save_status.set_text(t('support_check_unconfirmed', reference=state['operation']))
            else:
                save_status.set_text(t('support_check_denied'))

        def has_report_access():
            if preview_dialog.is_deleted:
                return False
            try:
                current = current_page_context()
                current.require(Capability.PERSISTENT_WRITE)
                if _report_owner(current.principal) != owner:
                    raise PermissionError("Support account changed.")
            except PermissionError:
                receipt_access_lost()
                return False
            return True

        async def download_receipt(incident_id):
            if not has_report_access():
                return
            try:
                content = await run.io_bound(lambda: SupportInbox().export_bundle_bytes(incident_id))
            except (OSError, SupportIncidentError) as error:
                record_operator_failure(error, action='support_download')
                if has_report_access():
                    ui.notify(t('support_download_unavailable'), type='negative')
                return
            if has_report_access():
                deliver_generated_download(content, f"{incident_id}.zip", media_type="application/zip")

        def accept_receipt(summary):
            nonlocal history
            from_worker = state['phase'] == 'in_flight'
            state.update(phase='saved', receipt=summary, lookup=None)
            receipts.append(summary)
            attachments.clear()
            if form_owner.is_deleted:
                return
            with form_owner:
                if from_worker and not has_report_access():
                    return
                try:
                    if state['lost_access']:
                        state['lost_access'] = False
                        with form_owner.parent_slot:
                            history = mount_history()
                    preview_dialog.close()
                    if attachment_summary is not None:
                        attachment_summary.clear()
                    render_saved_receipts()
                except Exception as error:
                    reference = record_operator_failure(error, action='support_result_presentation')
                    save_status.set_text(t('support_saved_view_failed', incident=summary.incident_id, reference=reference))
                    show_receipt_actions(saved=True, readback=True)

        async def recover_previous():
            if recovery.is_deleted or not recover.enabled or not has_report_access():
                return
            recover.disable()
            recovery_status.set_text(t('support_checking'))
            try:
                checks = _pending_for(owner)
                if not checks:
                    recovery_status.set_text(t('support_resume_expired'))
                    recover.set_visibility(False)
                    return
                for lookup in checks:
                    try:
                        summary = await run.io_bound(lookup)
                    except (OSError, SupportIncidentError) as error:
                        record_operator_failure(error, action='support_resume_check')
                        continue
                    if recovery.is_deleted or not has_report_access():
                        return
                    if summary is not None:
                        with recovery:
                            ui.label(t('support_saved') + ' ' + summary.incident_id).props(
                                'role=status data-testid=recovered-support-receipt')
                            action(t('support_download_bundle'), icon='archive', variant='secondary',
                                on_click=lambda key=summary.incident_id: download_receipt(key))
                        _pending_checks.pop(lookup, None)
                if not recovery.is_deleted and has_report_access():
                    remaining = bool(_pending_for(owner))
                    recover.set_visibility(remaining)
                    recovery_status.set_text(t('support_resume_missing') if remaining else '')
            finally:
                if not recovery.is_deleted:
                    recover.enable()

        async def check_original_save():
            lookup = state['lookup']
            if state['phase'] != 'unknown' or lookup is None or state['checking']:
                return
            state['checking'] = True
            check_button.disable()
            save_status.set_text(t('support_checking'))
            try:
                if not has_report_access():
                    return
                try:
                    summary = await run.io_bound(lookup)
                except (OSError, SupportIncidentError) as error:
                    record_operator_failure(error, action='support_check_receipt', reference=state['operation'])
                    summary = None
                if form_owner.is_deleted or state['lookup'] is not lookup or not has_report_access():
                    return
                if summary is not None:
                    accept_receipt(summary)
                    _pending_checks.pop(lookup, None)
                    return
            finally:
                state['checking'] = False
                if not form_owner.is_deleted and state['phase'] == 'unknown':
                    check_button.enable()
            if not form_owner.is_deleted:
                save_status.set_text(t('support_check_unconfirmed', reference=state['operation']))

        def set_form_locked(locked):
            if not locked:
                for field in (expected, actual, reproduction):
                    field.props(remove='readonly')
            for control in (*controls, preview_consent, cancel_preview, save_button, preview_button):
                control.set_enabled(not locked)
            if attachment_summary is not None:
                for button in attachment_summary.descendants():
                    if isinstance(button, ui.button):
                        button.set_enabled(not locked)

        def render_saved_receipts():
            result_area.clear()
            with result_area:
                for summary in reversed(receipts):
                    with ui.column().classes("w-full gap-2").props("role=status aria-live=polite"):
                        if summary is state["receipt"]:
                            status(t("support_saved"), "stable")
                        else:
                            ui.label(t("support_previous_receipt")).classes("text-sm font-semibold")
                        ui.label(t("support_incident_id")).classes("text-sm text-[var(--sy-muted)]")
                        ui.label(summary.incident_id).classes("text-xl font-semibold font-mono").props("data-testid=support-incident-id")
                        with ui.row().classes("w-full gap-3 flex-wrap"):
                            action(
                                t("support_copy_id"),
                                icon="content_copy",
                                variant="secondary",
                                on_click=lambda summary=summary: has_report_access() and ui.run_javascript(
                                    f"navigator.clipboard.writeText({json.dumps(summary.incident_id)})"
                                ),
                            )
                            action(
                                t("support_download_bundle"),
                                icon="archive",
                                variant="secondary",
                                on_click=lambda summary=summary: download_receipt(summary.incident_id),
                            )
                            if FEEDBACK_EMAIL:
                                subject = f"Incident {summary.incident_id} / 事件報告"
                                mailto = mailto_href(FEEDBACK_EMAIL, subject=subject, body=summary.incident_id)
                                action(
                                    t("support_email_action"),
                                    icon="mail_outline",
                                    variant="quiet",
                                    motion_role="forward",
                                    icon_story_to="forward_to_inbox",
                                    icon_story_category="preview",
                                    on_click=lambda mailto=mailto: has_report_access() and ui.run_javascript(f"window.location.href={json.dumps(mailto)}"),
                                )

            result_area.set_visibility(True)
            if state["phase"] == "saved":
                save_status.set_text("")
            show_receipt_actions(saved=state["phase"] == "saved", readback=False)
            if state["phase"] == "saved":
                result_area.props("tabindex=-1")
                form_owner.client.run_javascript(f"""requestAnimationFrame(() => {{
                    const receipt = document.getElementById('c{result_area.id}');
                    receipt?.focus({{preventScroll:true}});
                    receipt?.scrollIntoView({{block:'center'}});
                }})""")

        def read_saved_receipts():
            if has_report_access() and receipts:
                render_saved_receipts()

        def new_report():
            if state['phase'] != 'saved' or not has_report_access():
                return
            state.update(phase='editing', operation=None, receipt=None)
            for control in (expected, actual, reproduction):
                control.set_value('')
            defaults = _SupportDetails(route_default, action_default)
            for name, value in vars(defaults).items():
                setattr(details, name, value)
                if name in detail_controls:
                    detail_controls[name].set_value(value)
            preview_consent.set_value(False)
            attachments.clear()
            if uploader is not None:
                uploader.reset()
            if attachment_summary is not None:
                attachment_summary.clear()
            set_form_locked(False)
            result_area.set_visibility(False)
            show_receipt_actions(saved=False, readback=True)
            save_status.set_text(t('support_new_report_ready'))
            expected.run_method('focus')

        save_button.on("click", save_incident)
        preview_button = action(
            t("support_preview_action"),
            icon="preview",
            on_click=open_preview,
            variant="primary",
            test_id="preview-support-incident",
        ).classes("mt-2")
        with ui.row().classes('w-full gap-3 flex-wrap') as receipt_actions:
            check_button = action(t('support_check_save'), icon='receipt_long',
                on_click=check_original_save, variant='secondary', test_id='check-support-save')
            readback_button = action(t('support_read_saved_receipt'), icon='receipt_long',
                on_click=read_saved_receipts, variant='secondary', test_id='read-saved-support-receipts')
            new_button = action(t('support_new_report'), icon='add', on_click=new_report,
                variant='secondary', test_id='new-support-report')
        show_receipt_actions(saved=False, readback=False)

    from nicegui_app.ui.trial_navigation import confirm_native_page_leave, register_page_leave_guard
    async def leave_report():
        if state['lost_access'] and state['phase'] != 'in_flight':
            return True  # Allow sign-in after losing permission to check the receipt.
        def blocked():
            return state['phase'] in {'in_flight', 'unknown'} or state['transferring'] or state['uploads'] > 0
        if blocked():
            ui.notify(L('請先核對原報告的提交結果或等待附件完成；不要離頁另建相同報告。',
                'Reconcile the original report or wait for its attachment before leaving; do not create a duplicate.'), type='warning')
            return False
        if state['phase'] == 'saved' and state['receipt'] is not None:
            return True  # Locked fields describe the committed report.
        if not await confirm_native_page_leave():
            return False
        return not form_owner.is_deleted and not blocked()
    register_page_leave_guard(leave_report)

    def render_lookup() -> None:
        if not has_report_access():
            return
        ui.label(t("support_lookup_body")).classes(
            "sy-reading-measure text-sm leading-6 text-[var(--sy-muted)]"
        )
        lookup_id = ui.input(label=t("support_lookup_label")).props(
            "maxlength=21 autocomplete=off spellcheck=false data-testid=support-lookup-id"
        ).classes("w-full max-w-md font-mono")
        def entered_id():
            return str(lookup_id.value or "").strip().upper()

        def clear_result():
            lookup_result.clear()
            lookup_result.set_visibility(False)

        async def lookup_incident() -> None:
            if not has_report_access():
                return
            incident_id = entered_id()
            clear_result()
            if not INCIDENT_ID_PATTERN.fullmatch(incident_id):
                ui.notify(t("support_lookup_invalid"), type="warning")
                return

            def inspect_incident():  # type: ignore[no-untyped-def]
                try:
                    return SupportInbox().validate_bundle(incident_id)
                except IncidentNotFoundError:
                    return None

            summary = await _run_with_progress(
                inspect_incident,
                title_key="progress_support_lookup_title",
                working_key="progress_support_lookup_working",
                icon="manage_search",
            )
            if (lookup_result.is_deleted or not has_report_access()
                    or summary is _OPERATION_FAILED or entered_id() != incident_id):
                return
            if summary is None:
                ui.notify(t("support_lookup_not_found"), type="warning")
                return
            lookup_result.set_visibility(True)
            with lookup_result:
                with ui.column().classes("w-full gap-2").props(
                    "role=status aria-live=polite data-testid=support-lookup-result"
                ):
                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                        ui.label(_member_report_status(summary.lifecycle_status)).classes("font-semibold")
                        ui.label(summary.incident_id).classes("text-sm font-mono break-words")
                    ui.label(
                        t(
                            "support_lookup_summary",
                            page=_option_label(summary.route_category),
                            action=_option_label(summary.workflow_action),
                        )
                    ).classes("text-sm leading-6 text-[var(--sy-muted)]")
                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                        action(
                            t("support_download_bundle"),
                            icon="archive",
                            variant="secondary",
                            on_click=lambda incident_id=summary.incident_id: download_receipt(incident_id),
                        )
                        ui.label(t("support_lookup_verified")).classes("text-sm text-[var(--sy-muted)]")

        action(
            t("support_lookup_action"),
            icon="manage_search",
            on_click=lookup_incident,
            variant="secondary",
            test_id="lookup-support-incident",
        )
        lookup_result = ui.column().classes("w-full")
        lookup_result.set_visibility(False)
        lookup_id.on_value_change(clear_result)
        lookup_id.on('keydown.enter.prevent', lookup_incident)

    def mount_history():
        return lazy_expansion(t("support_lookup_title"), icon="manage_search",
                              test_id="support-history-lookup", render=render_lookup).classes("sy-operations-panel sy-support-lookup")

    history = mount_history()


def _member_report_status(state):
    labels = {
        "new": ("已收到", "Received"), "validated": ("已核實", "Validated"),
        "triaged": ("已分類", "Triaged"), "reproduced": ("已重現", "Reproduced"),
        "fixed": ("已修正", "Fixed"), "verified": ("已核對修正", "Fix verified"),
        "released": ("已發布", "Released"), "closed": ("已結束", "Closed"),
        "needs_information": ("待補充資料", "More details needed"),
        "duplicate": ("重複報告", "Duplicate report"), "rejected": ("未獲接納", "Declined"),
        "quarantined": ("已隔離", "Quarantined"), "deferred": ("稍後處理", "Deferred"),
    }
    return L(*labels.get(state, ("待核對", "Awaiting review")))


@ui.page("/members/support")
async def member_support_page():
    """Authenticated text support has its own narrow service, not admin access."""
    from nicegui_app.ui.date_display import history_time_text
    with surface(L("報告問題", "Report a problem")) as protected:
        ui.label(L("報告問題", "Report a problem")).classes(
            "text-2xl font-semibold").props("role=heading aria-level=1")
        try:
            portal = get_member_portal()
            support = portal.support()

            def require_same_session():
                if get_member_portal() is not portal:
                    raise PermissionError("Support session changed.")

            receipts = list(await run.io_bound(support.receipts))
            if not protected.is_deleted:
                require_same_session()
        except PermissionError:
            if not protected.is_deleted:
                ui.label(L("目前身份未能使用問題回報，請重新登入或聯絡管理人員。",
                    "This identity cannot use support now. Sign in again or contact an administrator.")).props("role=alert data-testid=member-support-denied")
            return
        except Exception as error:
            reference = new_operation_reference()
            record_operator_failure(error, action="member_support_read", reference=reference)
            if not protected.is_deleted:
                ui.label(L("暫時未能顯示回報紀錄。請保留原報告，稍後再查看。參考編號：",
                    "Report history is unavailable. Keep your report and check again later. Reference: ")
                    + reference).props("role=alert data-testid=member-support-unavailable")
            return
        if protected.is_deleted:
            return
        state = {"phase": "editing", "intent": None, "inflight": False, "receipt": None, "receiptVersion": 0,
                 "readSequence": 0, "denied": False}
        layout = ui.element("div").classes("member-report-layout w-full")
        with layout, ui.column().classes("w-full gap-3").props("id=member-support-form"):
            with ui.column().classes("w-full gap-3") as fields:
                ui.label(L("請勿填寫學生個人資料、密碼或驗證碼。報告不會以電郵寄出。",
                    "Leave out student details, passwords and verification codes. Reports are not emailed.")).classes("text-sm")
                category = ui.select({key: _option_label(key) for key in sorted(ALLOWED_ROUTE_CATEGORIES)},
                    value="other", label=L("問題所在", "Area")).classes("w-full").props("data-testid=member-support-category")
                expected = ui.textarea(L("預期結果", "What you expected")).classes("w-full").props("autogrow rows=2 maxlength=1200 data-testid=member-support-expected")
                actual = ui.textarea(L("實際情況", "What happened")).classes("w-full").props("autogrow rows=2 maxlength=1200 data-testid=member-support-actual")
                steps = ui.textarea(L("操作步驟（每行一步）", "Steps to reproduce (one per line)")).classes("w-full").props("autogrow rows=2 maxlength=1600 data-testid=member-support-steps")
                impact = ui.textarea(L("影響（選填）", "Impact (optional)")).classes("w-full").props("autogrow rows=2 maxlength=800 data-testid=member-support-impact")
                for control in (expected, actual, steps, impact):
                    control.on("compositionstart", js_handler="e => { e.target.dataset.supportComposing = 'true'; }")
                    control.on("compositionend", js_handler="e => { delete e.target.dataset.supportComposing; }")
                consent = ui.checkbox(L("我同意將報告儲存在網站內，供管理人員跟進。",
                    "I agree to save this report on the website for an administrator to follow up.")).props("data-testid=member-support-consent")
            message = ui.label().classes("workbench-receipt").props(
                "role=status aria-live=polite tabindex=-1 data-testid=member-support-result")

            def alive():
                return not state["denied"] and not protected.is_deleted

            def deny():
                if not alive():
                    return
                state["denied"] = True
                protected.clear()
                with protected:
                    ui.label(L("登入或權限已失效；請重新登入核對原提交。",
                        "Sign-in or access changed. Sign in again to check the original submission.")).props(
                            "role=alert data-testid=member-support-denied")
                    ui.link(L("重新登入", "Sign in again"), "/auth/member")

            def still_authorized():
                if not alive():
                    return False
                try:
                    require_same_session()
                except PermissionError:
                    deny()
                    return False
                return True

            def sync():
                if not alive():
                    return
                editing = state["phase"] == "editing"
                saved = state["phase"] == "saved"
                fields.set_visibility(not saved)
                layout.props('data-saved=true' if saved else 'data-saved=false')
                for control in (category, expected, actual, steps, impact, consent, submit):
                    control.set_enabled(editing)
                submit.set_visibility(editing or state["phase"] in ("capturing", "submitting"))
                unresolved = state["phase"] == "unresolved"
                check.set_visibility(unresolved)
                refresh.set_visibility(not unresolved)
                retry.set_visibility(unresolved)
                new.set_visibility(state["phase"] == "saved")
                retry.set_enabled(state["phase"] == "unresolved" and not state["inflight"])
                new.set_enabled(state["phase"] == "saved" and not state["inflight"])

            def show_receipts():
                if not alive():
                    return
                history.clear()
                with history:
                    if not receipts:
                        ui.label(L("暫無收據。", "No receipts yet.")).classes("text-sm")
                        return
                    for receipt in receipts:
                        when = history_time_text(receipt["createdAt"])
                        area = _option_label(receipt.get("routeCategory", "other"))
                        progress = _member_report_status(receipt["status"])
                        with ui.element("details").classes("w-full"):
                            with ui.element("summary"):
                                ui.label(f"{area} · {progress}")
                                ui.label(when).classes("text-sm font-normal member-report-date")
                            ui.label(L("跟進編號", "Report reference")).classes("text-sm")
                            ui.label(receipt["incidentId"]).props("data-testid=member-support-incident-id").classes("font-mono")

            async def readback():
                if not still_authorized():
                    return
                if state["phase"] == "unresolved":
                    message.set_text(L("正在核對提交結果…", "Checking your submission…"))
                state["readSequence"] += 1
                sequence, version, intent = state["readSequence"], state["receiptVersion"], state["intent"]

                def is_current():
                    return (alive() and state["readSequence"] == sequence
                            and state["receiptVersion"] == version and state["intent"] is intent)

                original_id = intent["id"] if intent else None
                options = {"original_submission": original_id} if original_id is not None else {}
                try:
                    current = await run.io_bound(support.receipts, **options)
                    if not still_authorized():
                        return
                except PermissionError:
                    deny()
                    return
                except Exception:
                    if is_current():
                        message.set_text(L("暫時未能更新回報紀錄。請稍後再核對，毋須重新填寫。",
                            "Could not refresh your reports. Check again later. You do not need to fill in the form again."))
                    return
                if not is_current():
                    return
                receipts[:] = current[:20]
                if original_id is not None:
                    match = next((row for row in current if row["submissionId"] == original_id), None)
                    if match is not None:
                        state.update(receipt=match, phase="saved")
                        receipts[:] = [match, *(row for row in receipts if row["submissionId"] != original_id)][:20]
                    elif state["phase"] == "unresolved":
                        message.set_text(L("暫時未找到這份報告。請稍後再核對，或重試原提交。",
                                           "No receipt yet. Check again later or retry the same report."))
                show_receipts()
                if state["receipt"]:
                    message.set_text(L("問題報告已儲存。", "Report saved."))
                sync()

            async def dispatch():
                if (not still_authorized() or state["inflight"] or state["intent"] is None
                        or state["phase"] not in {"capturing", "unresolved"}):
                    return
                intent = state["intent"]
                first_attempt = state["phase"] == "capturing"
                state.update(phase="submitting", inflight=True)
                sync()

                refused = None

                def submit_report():
                    # Settlement also runs when the page stops waiting for the worker.
                    nonlocal refused
                    try:
                        return support.submit(intent["payload"], submission_id=intent["id"])
                    except (SupportCapacityError, PermissionError) as error:
                        refused = error
                        raise

                def save_failed(error):
                    if isinstance(error, PermissionError):
                        deny()
                        return
                    # A refused retry cannot settle an earlier uncertain submission.
                    if (first_attempt and isinstance(error, SupportCapacityError)
                            and state["intent"] is intent and not state["receipt"] and alive()):
                        state.update(phase="editing", intent=None, inflight=False)
                        consent.set_value(False)
                        message.set_text(L("收件箱已滿，報告未儲存。文字仍在此頁，請稍後重新確認並提交。",
                                           "Report not saved. The inbox is full. Your text is still here. Review it and submit again later."))
                        sync()

                def settled(result):
                    if state["intent"] is not intent:
                        return
                    # Retain the authoritative outcome before touching the page.
                    state["inflight"] = False
                    if result is _OPERATION_FAILED:
                        state["phase"] = "saved" if state["receipt"] else "unresolved"
                    else:
                        state["receiptVersion"] += 1
                        state.update(receipt=result, phase="saved")
                        receipts[:] = [result, *(row for row in receipts if row["incidentId"] != result["incidentId"])][:20]
                    if not alive():
                        return
                    try:
                        with protected:
                            if not still_authorized():
                                return
                            if refused is not None:
                                save_failed(refused)
                                if not alive() or state["intent"] is not intent:
                                    return
                            message.set_text(L("問題報告已儲存。", "Report saved.")
                                             if state["receipt"] else L("未能確認網站是否收到報告。請先核對提交結果。",
                                                                        "We could not confirm receipt. Check your submission before retrying."))
                            show_receipts()
                            sync()
                    except Exception as error:
                        record_operator_failure(error, action="member_support_presentation", reference=intent["reference"])

                result = await _run_with_progress(
                    submit_report,
                    title_key="progress_support_save_title", working_key="progress_support_save_working",
                    icon="save", operation_reference=intent["reference"], on_failure=save_failed, on_settled=settled)
                # A progress UI failure can return before the worker settles.
                # Only the actual settlement callback releases this attempt.
                if result is _OPERATION_FAILED and state["inflight"] and alive():
                    message.set_text(L("仍在等候提交結果。你可以更新回報紀錄查看進度。",
                        "Still waiting for a result. Refresh your reports to check."))

            async def save():
                if not still_authorized() or state["phase"] != "editing":
                    return
                state["phase"] = "capturing"
                submit.disable()
                try:
                    snapshot = await ui.run_javascript("""(() => {
                        const root = document.getElementById('member-support-form');
                        const read = id => {
                            const element = root.querySelector('[data-testid="member-support-'+id+'"]');
                            return element?.matches('textarea') ? element : element?.querySelector('textarea');
                        };
                        const fields = ['expected','actual','steps','impact'].map(read);
                        if (fields.some(e => !e || e.dataset.supportComposing === 'true')) return null;
                        const consent = root.querySelector('[data-testid="member-support-consent"]');
                        return {expected_behavior:fields[0].value, actual_behavior:fields[1].value,
                            reproduction_steps:fields[2].value, impact:fields[3].value,
                            consent:consent?.getAttribute('role') === 'checkbox'
                                && consent.getAttribute('aria-checked') === 'true'};
                    })()""")
                    if not alive():
                        return
                    if not isinstance(snapshot, dict) or snapshot.pop("consent", False) is not True:
                        raise ValueError("Confirm the text after finishing text input.")
                    payload = dict(snapshot, route_category=category.value)
                    from nicegui_app.services.member_support import report_from_member_payload
                    report_from_member_payload(payload)
                except asyncio.CancelledError:
                    # No worker exists during native capture; retain editable text.
                    state["phase"] = "editing"
                    sync()
                    raise
                except Exception:
                    state["phase"] = "editing"
                    if alive():
                        message.set_text(L("請填妥預期結果、實際情況及操作步驟，並勾選同意儲存報告。",
                            "Complete the first three text fields and agree to save the report."))
                        sync()
                    return
                state["intent"] = {"id": uuid4().hex, "payload": payload, "reference": new_operation_reference()}
                await dispatch()

            def new_report():
                if not still_authorized() or state["phase"] != "saved" or state["inflight"]:
                    return
                state.update(phase="editing", intent=None, receipt=None)
                for control in (expected, actual, steps, impact):
                    control.set_value("")
                consent.set_value(False)
                message.set_text("")
                sync()
                expected.run_method("focus")

            with ui.row().classes("gap-3 flex-wrap"):
                submit = action(L("提交報告", "Submit report"), on_click=save, test_id="member-support-submit")
                check = action(L("核對提交結果", "Check submission"), on_click=readback, test_id="member-support-check")
                retry = action(L("重試原提交", "Retry original submission"), on_click=dispatch, variant="secondary", test_id="member-support-retry")
                new = action(L("建立新報告", "New report"), on_click=new_report, variant="secondary", test_id="member-support-new")
            with layout, ui.element("section").classes("member-report-history"):
                with ui.row().classes("w-full items-center justify-between gap-1"):
                    ui.label(L("回報紀錄", "Your reports")).classes("text-lg font-semibold").props("role=heading aria-level=2")
                    refresh = action(L("更新紀錄", "Refresh"), on_click=readback, variant="quiet", test_id="member-support-readback")
                history = ui.column().classes("w-full gap-0").props("data-testid=member-support-receipts")
            show_receipts()
            sync()

        from nicegui_app.ui.trial_navigation import confirm_native_page_leave, register_page_leave_guard
        async def leave_report():
            if state['denied']:
                return True

            def blocked():
                return state['inflight'] or state['phase'] in {'capturing', 'submitting', 'unresolved'}
            if blocked():
                ui.notify(L('請留在原報告核對提交結果，再離開此頁；不要另建相同報告。',
                    'Reconcile the original submission before leaving; do not create a duplicate report.'), type='warning')
                return False
            if state['phase'] == 'saved' and state['receipt'] is not None:
                return True  # The disabled form and receipt describe a saved report.
            if not await confirm_native_page_leave():
                return False
            return not protected.is_deleted and not blocked()
        register_page_leave_guard(leave_report)


@ui.page("/support")
def support_page() -> None:
    context = current_page_context()
    source_path = _support_source_path()
    with page_shell("/support"):
        with ui.element("section").classes("sy-support-hero w-full").props(
            f'aria-label="{attr(t("support_hero_title"))}" data-testid=support-hero'
        ):
            with ui.column().classes("sy-support-hero-copy gap-2"):
                ui.label(t("support_hero_title")).classes("sy-support-hero-title").props("role=heading aria-level=2")
                with ui.element("ol").classes("sy-support-hero-steps"):
                    for index, key in enumerate(
                        ("support_hero_step_one", "support_hero_step_two", "support_hero_step_three"),
                        start=1,
                    ):
                        with ui.element("li"):
                            ui.label(f"{index:02d}").classes("sy-support-hero-step-number")
                            ui.label(t(key))
                ui.label(
                    t("support_hero_guest_scope" if context.principal.mode is AccessMode.GUEST else "support_hero_admin_scope")
                ).classes("sy-support-hero-scope")
        with ui.element("div").classes("sy-support-layout w-full"):
            if context.principal.mode is AccessMode.GUEST:
                _render_guest_support(source_path)
            else:
                _render_admin_support(source_path)
            with ui.column().classes("sy-support-aside gap-4"):
                with ui.element("aside").classes("sy-developer-reference-card"):
                    ui.icon("privacy_tip").classes("sy-developer-reference-icon")
                    ui.label(t("support_exclusions_title")).classes("sy-developer-reference-title")
                    ui.label(t("support_exclusions_body")).classes("sy-developer-reference-copy")
