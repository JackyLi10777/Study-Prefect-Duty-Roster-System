"""Local NiceGUI entry point for the Sing Yin Study Prefect Duty Roster System."""

from __future__ import annotations

import asyncio
import json
import os
import re
from urllib.parse import quote

from nicegui import app, ui
from dotenv import load_dotenv
from fastapi import Request
from fastapi.responses import JSONResponse, Response

from nicegui_app.access_context import AccessMode, Capability, CapabilityPolicy
from nicegui_app.application_mode import current_application_mode
from nicegui_app.config import BRAND_ASSET_DIR, MUSIC_DIR, PROJECT_ROOT
from nicegui_app.deployment import (
    DeploymentSettings,
    liveness_snapshot,
    service_snapshot,
    install_trusted_host_protection,
    resolve_storage_secret,
)
from nicegui_app.observability import (
    configure_local_logging,
    install_asyncio_exception_handler,
    install_exception_hooks,
    install_request_tracing,
    logger,
    current_request_reference,
)
from nicegui_app.process_lock import acquire_origin_process_lock
from nicegui_app.gateway_identity import ORIGIN_PRINCIPAL_HEADER, OriginPrincipalError, principal_from_request
from nicegui_app.runtime import (
    SessionRevoked,
    cleanup_guest_session,
    get_admin_workflow,
    require_runtime_principal_active,
    revoke_authenticated_session,
    restore_guest_browser_snapshot,
    runtime_readiness,
)
from nicegui_app.services.guest_downloads import (
    GuestDownloadError,
    guest_download_registry,
)
from nicegui_app.services.guest_workspace import DEFAULT_MAX_SNAPSHOT_BYTES
from nicegui_app.services.public_support import (
    PUBLIC_SUPPORT_MAX_BODY_BYTES,
    PublicSupportRequestTooLarge,
    create_public_support_incident,
    read_bounded_public_support_body,
)
from nicegui_app.services.support_incidents import (
    IncidentValidationError,
    SupportStorageError,
)
from nicegui_app.ui import pages as _pages  # noqa: F401 - registers @ui.page routes
from nicegui_app.ui.product_identity import PRODUCT_IDENTITY


@app.exception_handler(OriginPrincipalError)
async def sign_in_required(_request: Request, _error: OriginPrincipalError) -> Response:
    from nicegui_app.login_presentation import sign_in_required_document

    return Response(
        sign_in_required_document(),
        status_code=403,
        media_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex, nofollow, noarchive, nosnippet",
            "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",
        },
    )


@app.get("/healthz", include_in_schema=False)
def healthz() -> JSONResponse:
    """Process liveness only. Use /readyz for current service/write readiness."""
    payload = liveness_snapshot()
    e2e_run_id = os.getenv("SING_YIN_E2E_RUN_ID", "").strip()
    if os.getenv("SING_YIN_E2E_ISOLATED") == "1" and re.fullmatch(r"E2E-[A-F0-9]{12}", e2e_run_id):
        payload = {**payload, "e2eRunId": e2e_run_id}
    return JSONResponse(
        payload,
        status_code=200 if payload["status"] == "ok" else 503,
        headers={"Cache-Control": "no-store"},
    )


def compose_readiness_payload(
    health: dict[str, str],
    runtime: dict[str, object],
) -> tuple[dict[str, object], int]:
    """Combine data-free storage and process evidence into one readiness result."""

    ready = (
        health.get("status") == "ok"
        and bool(runtime.get("workflowInitialized"))
        and not bool(runtime.get("maintenance"))
        and not bool(runtime.get("recoveryRequired"))
        and int(runtime.get("pendingBackupObligations") or 0) == 0
        and not bool(runtime.get("backupRepairFailed"))
    )
    return (
        {
            **health,
            **runtime,
            "status": "ready" if ready else "degraded",
            "writeReady": ready,
        },
        200 if ready else 503,
    )


@app.get("/readyz", include_in_schema=False)
def readyz() -> JSONResponse:
    """Report whether this origin may safely accept a new write."""

    from nicegui_app.release_access import validate_origin_release
    try:
        validate_origin_release(os.environ)
    except ValueError:
        return JSONResponse(
            {"status": "degraded", "writeReady": False, "releaseAdmission": "configuration_error"},
            status_code=503, headers={"Cache-Control": "no-store"},
        )
    application_mode = current_application_mode()
    from sqlalchemy.exc import SQLAlchemyError
    from nicegui_app.services.maintenance import MaintenanceModeError
    from nicegui_app.services.workflow_types import WorkflowMaintenanceError
    try:
        # A lease closes the status-sample/restore race without scanning data.
        with get_admin_workflow().maintenance.operation():
            runtime = runtime_readiness()
            storage = ({**liveness_snapshot(), "status": "degraded", "database": "maintenance"}
                       if runtime.get("maintenance") or runtime.get("recoveryRequired")
                       else service_snapshot(application_mode.database_path))
            payload, status_code = compose_readiness_payload(storage, runtime)
    except MaintenanceModeError:
        payload, status_code = {**liveness_snapshot(), "status": "degraded", "writeReady": False,
                                "database": "maintenance", "maintenance": True}, 503
    except (SQLAlchemyError, WorkflowMaintenanceError):
        payload, status_code = {**liveness_snapshot(), "status": "degraded", "writeReady": False,
                                "database": "unavailable"}, 503
    return JSONResponse(
        payload,
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _guest_download_not_found() -> JSONResponse:
    return JSONResponse(
        {"error": "not_found"},
        status_code=404,
        headers={"Cache-Control": "no-store, max-age=0"},
    )


def _public_support_response(payload: dict[str, object], status_code: int) -> JSONResponse:
    return JSONResponse(
        payload,
        status_code=status_code,
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/api/support/incidents", include_in_schema=False)
async def submit_public_support_incident(request: Request) -> Response:
    """Store one bounded public report in the local, redacted support inbox."""

    reference = current_request_reference() or "REQ-UNAVAILABLE"
    try:
        content_length = int(request.headers.get("content-length", "0") or 0)
    except ValueError:
        return _public_support_response({"error": "invalid_request", "reference": reference}, 400)
    if content_length > PUBLIC_SUPPORT_MAX_BODY_BYTES:
        return _public_support_response({"error": "request_too_large", "reference": reference}, 413)
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return _public_support_response({"error": "invalid_content_type", "reference": reference}, 415)
    try:
        principal = principal_from_request(request)
        require_runtime_principal_active(principal)
        CapabilityPolicy.require(principal.mode, Capability.SUPPORT_REPORT_SUBMIT)
        if principal.mode is not AccessMode.PUBLIC:
            raise PermissionError("public support endpoint requires a public principal")
        body = await read_bounded_public_support_body(request.stream())
        payload = json.loads(body)
        submission = await asyncio.to_thread(
            create_public_support_incident,
            payload,
            request_reference=reference,
        )
    except (OriginPrincipalError, PermissionError):
        return _public_support_response({"error": "not_found"}, 404)
    except PublicSupportRequestTooLarge:
        return _public_support_response({"error": "request_too_large", "reference": reference}, 413)
    except (UnicodeDecodeError, json.JSONDecodeError, IncidentValidationError):
        return _public_support_response({"error": "invalid_report", "reference": reference}, 400)
    except SupportStorageError:
        logger().warning("public support storage unavailable reference=%s", reference)
        return _public_support_response(
            {"error": "support_temporarily_unavailable", "reference": reference},
            503,
        )
    return _public_support_response(
        {"status": "saved", "incidentId": submission.incident_id},
        201,
    )


@app.post("/api/guest/snapshot/restore", include_in_schema=False)
async def restore_guest_snapshot(request: Request) -> Response:
    """Restore one signed, tab-bound browser snapshot without durable writes."""

    try:
        content_length = int(request.headers.get("content-length", "0") or 0)
    except ValueError:
        return _guest_download_not_found()
    if content_length > DEFAULT_MAX_SNAPSHOT_BYTES + 2_048:
        return _guest_download_not_found()
    try:
        principal = principal_from_request(request)
        require_runtime_principal_active(principal)
        body = bytearray()
        async for chunk in request.stream():
            # Bound accumulation before copying; an ASGI chunk is already supplied
            # by the server and is not an application-level allocation guarantee.
            if len(chunk) > DEFAULT_MAX_SNAPSHOT_BYTES + 2_048 - len(body):
                return _guest_download_not_found()
            body.extend(chunk)
        payload = json.loads(body)
    except (OriginPrincipalError, PermissionError, UnicodeDecodeError, ValueError):
        return _guest_download_not_found()
    if principal.mode is not AccessMode.GUEST or not principal.session_id:
        return _guest_download_not_found()
    if not isinstance(payload, dict) or set(payload) != {
        "nonce",
        "tabId",
        "token",
        "workspaceId",
    }:
        return _guest_download_not_found()
    nonce = payload.get("nonce")
    tab_id = payload.get("tabId")
    token = payload.get("token")
    workspace_id = payload.get("workspaceId")
    if not (
        isinstance(nonce, str)
        and 16 <= len(nonce) <= 128
        and isinstance(tab_id, str)
        and 1 <= len(tab_id) <= 256
        and isinstance(workspace_id, str)
        and 1 <= len(workspace_id) <= 256
        and isinstance(token, str)
        and 1 <= len(token.encode("utf-8")) <= DEFAULT_MAX_SNAPSHOT_BYTES
    ):
        return _guest_download_not_found()
    try:
        result = restore_guest_browser_snapshot(
            session_id=principal.session_id,
            workspace_id=workspace_id,
            tab_id=tab_id,
            nonce=nonce,
            token=token,
        )
    except (OriginPrincipalError, PermissionError, ValueError):
        return _guest_download_not_found()
    return JSONResponse(
        result,
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/api/guest/download/{token}", include_in_schema=False)
def guest_download(token: str, request: Request) -> Response:
    """Consume one session-bound in-memory guest export exactly once."""

    return _consume_generated_download(token, request, guest_only=True)


@app.get("/api/generated-download/{token}", include_in_schema=False)
def generated_download(token: str, request: Request) -> Response:
    """Consume one authenticated, session-bound generated file exactly once."""

    return _consume_generated_download(token, request, guest_only=False)


def _consume_generated_download(
    token: str,
    request: Request,
    *,
    guest_only: bool,
) -> Response:

    try:
        principal = principal_from_request(request)
        require_runtime_principal_active(principal)
    except (OriginPrincipalError, PermissionError):
        return _guest_download_not_found()
    allowed_modes = {AccessMode.GUEST} if guest_only else {AccessMode.GUEST, AccessMode.ADMIN, AccessMode.MEMBER}
    if principal.mode not in allowed_modes or not principal.session_id:
        return _guest_download_not_found()
    authorize_head=None
    if principal.mode is AccessMode.MEMBER:
        # Authentication grants no generic export capability. The stored ticket
        # and its source are checked by the current Head domain owner at GET.
        from nicegui_app.access_context import PageContext
        from nicegui_app.services.member_portal import MemberPortal
        portal=MemberPortal(get_admin_workflow(),PageContext.create(principal),
            identity_guard=require_runtime_principal_active)
        authorize_head=portal.head_authorize_export
    else:
        CapabilityPolicy.require(principal.mode,Capability.DEMO_RESULT_DOWNLOAD
            if principal.mode is AccessMode.GUEST else Capability.REAL_EXPORT)
    try:
        payload = guest_download_registry().consume(
            token=token,
            access_mode=principal.mode,
            session_id=principal.session_id,
            **({'authorize_head':authorize_head} if authorize_head is not None else {}),
        )
    except GuestDownloadError:
        if guest_only:
            return _guest_download_not_found()
        reference = current_request_reference() or "DL-UNAVAILABLE"
        logger().warning(
            "generated download was unavailable mode=%s reference=%s",
            principal.mode.value,
            reference,
        )
        return JSONResponse(
            {"error": "download_unavailable", "reference": reference},
            status_code=410,
            headers={"Cache-Control": "no-store, max-age=0"},
        )
    extension = payload.filename.rsplit(".", 1)[-1].lower()
    # Keep the ASCII fallback aligned with the download's source.
    prefix = "SYSS_DEMO" if principal.mode is AccessMode.GUEST else "SYSS_Roster"
    fallback = f"{prefix}_download"
    if re.fullmatch(r"[a-z0-9]{1,8}", extension):
        fallback += f".{extension}"
    return Response(
        content=payload.content,
        media_type=payload.media_type,
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "Content-Disposition": (
                f'attachment; filename="{fallback}"; '
                f"filename*=UTF-8''{quote(payload.filename, safe='')}"
            ),
            "Cross-Origin-Resource-Policy": "same-origin",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/api/guest/downloads/cleanup", include_in_schema=False)
def cleanup_guest_downloads(request: Request) -> Response:
    """Clear pending one-shot exports before a guest session signs out."""

    try:
        principal = principal_from_request(request)
        require_runtime_principal_active(principal)
    except (OriginPrincipalError, PermissionError):
        return _guest_download_not_found()
    if principal.mode is not AccessMode.GUEST or not principal.session_id:
        return _guest_download_not_found()
    guest_download_registry().cleanup_session(principal.session_id)
    cleanup_guest_session(principal.session_id)
    return Response(
        status_code=204,
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/api/auth/session/status", include_in_schema=False)
def origin_session_status(request: Request) -> Response:
    """Only a signed, active session may receive the liveness result."""
    headers = {"Cache-Control": "no-store"}
    if not request.headers.get(ORIGIN_PRINCIPAL_HEADER):
        return Response(status_code=404, headers=headers)
    try:
        principal = principal_from_request(request)
        if principal.mode not in {AccessMode.ADMIN, AccessMode.MEMBER, AccessMode.GUEST}:
            return Response(status_code=404, headers=headers)
        require_runtime_principal_active(principal)
    except SessionRevoked:
        return Response(status_code=401, headers=headers)
    except PermissionError:
        return Response(status_code=503, headers=headers)
    return healthz()


@app.post("/api/auth/session/revoke", include_in_schema=False)
def revoke_origin_session(request: Request) -> Response:
    """Invalidate one signed gateway session before its cookies are cleared.

    This endpoint is intentionally idempotent: a second logout notification
    for an already-revoked session still succeeds after the signed principal
    itself has been verified and confirmed unexpired.
    """

    try:
        principal = principal_from_request(request)
        principal.require_active()
    except (OriginPrincipalError, PermissionError):
        return _guest_download_not_found()
    if (
        principal.mode not in {AccessMode.ADMIN, AccessMode.GUEST, AccessMode.MEMBER}
        or not principal.session_id
    ):
        return _guest_download_not_found()
    from nicegui_app.services.member_sessions import MemberSessionStoreUnavailable
    try:
        revoke_authenticated_session(principal)
    except MemberSessionStoreUnavailable:
        # The gateway retains the cookie and offers retry; do not acknowledge
        # durable logout while the origin cannot store it. No private details.
        return Response(status_code=503, headers={"Cache-Control": "no-store, max-age=0", "Retry-After": "5"})
    guest_download_registry().cleanup_session(principal.session_id)
    if principal.mode is AccessMode.GUEST:
        cleanup_guest_session(principal.session_id)
    return Response(
        status_code=204,
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Pragma": "no-cache",
        },
    )


def open_browser_on_startup() -> bool:
    """Keep local first-run friendly while allowing headless verification and managed launches."""
    return os.getenv("SING_YIN_OPEN_BROWSER", "true").strip().lower() not in {"0", "false", "no", "off"}


def run(*, bounded_shutdown: bool = False) -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    from nicegui_app.release_access import validate_origin_release
    validate_origin_release(os.environ)
    application_mode = current_application_mode()
    deployment = DeploymentSettings.from_environment()
    configure_local_logging()
    install_exception_hooks()
    managed_secret_path = (
        application_mode.database_path.parent / ".nicegui-storage-secret"
        if application_mode.is_practice
        else PROJECT_ROOT / "data" / "runtime" / ".nicegui-storage-secret"
    )
    storage_secret = resolve_storage_secret(deployment, managed_path=managed_secret_path)
    from nicegui_app.ui.preferences import configure_sound_scope
    configure_sound_scope(storage_secret)
    app.on_startup(install_asyncio_exception_handler)
    from nicegui_app.static_compression import PrecompressedStaticMiddleware, load_assets
    app.add_middleware(PrecompressedStaticMiddleware, assets=load_assets())
    from nicegui_app.socketio_transport import SocketIOAbortMiddleware
    app.add_middleware(SocketIOAbortMiddleware)
    install_trusted_host_protection(app, deployment)
    install_request_tracing(app)
    logger().info(
        "event=application_starting application_mode=%s deployment_mode=%s host=%s port=%s",
        application_mode.mode,
        deployment.mode,
        deployment.host,
        deployment.port,
    )
    origin_lease = acquire_origin_process_lock(application_mode.database_path)
    try:
        workflow = get_admin_workflow()
        if os.getenv("MEMBER_ACCESS_ENABLED", "0") == "1":
            from nicegui_app.services.member_exchange_jobs import install_exchange_jobs
            install_exchange_jobs(app, workflow)
        app.add_static_files(url_path="/assets/brand", local_directory=BRAND_ASSET_DIR)
        app.add_static_files(url_path="/assets/workflow", local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "workflow")
        app.add_static_files(url_path="/assets/atmosphere", local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "atmosphere")
        app.add_static_files(url_path="/assets/fonts", local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "fonts")
        app.add_static_files(url_path="/assets/css", local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "css")
        # Source-owned synthetic tutorial images only; never runtime/student uploads.
        app.add_static_files(url_path="/assets/help", local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "help")
        app.add_static_files(url_path="/assets/materials", local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "materials")
        app.add_static_files(url_path="/assets/motion", local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "motion")
        app.add_static_files(
            url_path="/assets/runtime/music",
            local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "music",
        )
        app.add_static_files(url_path="/assets/vendor", local_directory=PROJECT_ROOT / "nicegui_app" / "assets" / "vendor")
        app.add_static_files(url_path="/assets/music", local_directory=MUSIC_DIR)
        favicon_asset = PRODUCT_IDENTITY.product_asset(
            PRODUCT_IDENTITY.delivery["faviconVariant"]
        )
        # Same locked UnoCSS engine, compiled from all UI sources at build time.
        # The framework keeps its public CSS layer order; lazy controls already
        # have their utilities without a first-paint runtime extraction barrier.
        ui.add_head_html('<link rel="stylesheet" href="/assets/css/utilities.generated.css">', shared=True)
        ui.run(
            title=(
                f"{PRODUCT_IDENTITY.product_name_en} · "
                f"{PRODUCT_IDENTITY.functional_name_en}"
            ),
            viewport="width=device-width, initial-scale=1, viewport-fit=cover",
            favicon=str(favicon_asset.path),
            host=deployment.host,
            port=deployment.port,
            reload=False,
            # Windows can linger in Server.wait_closed even after the last client
            # disconnects. Bound ASGI draining in practice and the local host only.
            timeout_graceful_shutdown=10 if application_mode.is_practice or bounded_shutdown else None,
            show=open_browser_on_startup(),
            storage_secret=storage_secret,
            tailwind=False,
            unocss=None,
        )
    finally:
        origin_lease.release()


if __name__ in {"__main__", "__mp_main__"}:
    run()
