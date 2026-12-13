"""Privacy-conscious local logging for operator support and handover."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import threading
from types import TracebackType
from time import perf_counter
import traceback as traceback_module
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from nicegui_app.config import PROJECT_ROOT


LOGGER_NAME = "sing_yin_roster"
_REFERENCE_PATTERN = re.compile(r"^OP-[A-F0-9]{8}$")
_REQUEST_REFERENCE_PATTERN = re.compile(r"^REQ-[A-F0-9]{8}$")
_request_reference: ContextVar[str] = ContextVar("sing_yin_request_reference", default="-")
_hooks_installed = False
_ASYNCIO_HOOK_MARKER = "_sing_yin_asyncio_exception_handler_installed"
_WINDOWS_CLIENT_DISCONNECT_CODES = frozenset({64, 10054})
_HIGH_VOLUME_SUCCESS_CATEGORIES = frozenset({"asset", "health", "nicegui_internal"})
_DEFAULT_SLOW_REQUEST_MS = 1_000
_actor_request_reference: ContextVar[str] = ContextVar("sing_yin_log_actor_reference", default="-")
_bridge_state = threading.local()
_SERVICE_EVENTS = {
    "policy_workflow": (logging.WARNING, "Policy command committed; recovery snapshot pending (%s)", "backup_pending", "committed"),
    "dated_draft_workflow": (logging.WARNING, "Dated draft committed; backup pending (%s)", "backup_pending", "committed"),
    "publication_workflow": (logging.WARNING, "Publication committed; backup pending (%s)", "backup_pending", "committed"),
    "member_exchange_jobs": (logging.WARNING, "%s deferred (%s)", "job_deferred", "unknown"),
    "guest_downloads": (logging.ERROR, "event=generated_download_cleanup_failed", "download_cleanup_failed", "unknown"),
    "member_review_migration": (logging.WARNING, "Selected review migration unconfirmed (%s)", "review_migration_unconfirmed", "unknown"),
}


@contextmanager
def bind_actor_request_reference(reference):
    """Bind only the validated logging copy; never rewrite the audit actor."""
    value = reference if type(reference) is str and _REQUEST_REFERENCE_PATTERN.fullmatch(reference) else "-"
    token = _actor_request_reference.set(value)
    try:
        yield
    finally:
        _actor_request_reference.reset(token)


def current_actor_request_reference() -> str:
    return _actor_request_reference.get()


class _SafeHandlerErrors:
    def handleError(self, record):
        # logging's default prints record.msg/args and the active exception.
        if getattr(self, "_sing_yin_error_reported", False):
            return
        self._sing_yin_error_reported = True
        try:
            sys.stderr.write("Local support logging unavailable.\n")
            sys.stderr.flush()
        except Exception:
            pass


class _SafeRotatingFileHandler(_SafeHandlerErrors, RotatingFileHandler):
    pass


class _SafeStreamHandler(_SafeHandlerErrors, logging.StreamHandler):
    pass


def _safe_error_label(value):
    return value if type(value) is str and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", value) else "unknown"


def _record_exception(record, fallback):
    info = record.exc_info
    if (type(info) is tuple and len(info) == 3 and isinstance(info[0], type)
            and isinstance(info[1], BaseException) and type(info[1]) is info[0]
            and (info[2] is None or isinstance(info[2], TracebackType))):
        name = _safe_error_label(type.__getattribute__(info[0], "__name__"))
        frames, trace = [], info[2]
        while trace is not None and len(frames) < 16:
            code = trace.tb_frame.f_code
            leaf = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(code.co_filename).name)[:120]
            function = re.sub(r"[^A-Za-z0-9_.<>-]", "_", code.co_name)[:80]
            frames.append(f"{leaf}:{trace.tb_lineno}:{function}")
            trace = trace.tb_next
        return name, ">".join(frames)[:4096] or "unknown"
    return _safe_error_label(fallback), "unknown"


class _ServiceLogBridge(logging.Handler):
    """Translate allowlisted records; never format or forward the raw record."""
    def emit(self, record):
        if getattr(_bridge_state, "active", False):
            return
        _bridge_state.active = True
        try:
            source = record.name.removeprefix("nicegui_app.services.")
            expected = _SERVICE_EVENTS.get(source)
            if expected is None:
                return
            known = type(record.msg) is str and record.msg == expected[1] and record.levelno == expected[0]
            event, durable = expected[2:] if known else ("service_diagnostic", "unknown")
            args = record.args if type(record.args) is tuple else ()
            job = "-"
            if known and source == "member_exchange_jobs":
                job = args[0] if len(args) == 2 and type(args[0]) is str and args[0] in {"reconcile_exchanges", "reconcile_reciprocal"} else "unknown"
                fallback = args[1] if len(args) == 2 else None
            else:
                fallback = args[0] if known and len(args) == 1 else None
            error_type, location = _record_exception(record, fallback)
            http, actor = current_request_reference(), current_actor_request_reference()
            relation = ("same" if http == actor else "different") if http != "-" and actor != "-" else (
                "http_only" if http != "-" else "actor_only" if actor != "-" else "none")
            severity = record.levelno if type(record.levelno) is int and logging.DEBUG <= record.levelno <= logging.CRITICAL else logging.WARNING
            logger().log(severity,
                "event=%s source=%s durable_state=%s error_type=%s location=%s job=%s actor_req=%s relation=%s",
                event, source, durable, error_type, location, job, actor, relation)
        except Exception:
            # Diagnostics cannot change the outcome of the original operation.
            pass
        finally:
            _bridge_state.active = False


def _install_service_bridges():
    for name in _SERVICE_EVENTS:
        source = logging.getLogger("nicegui_app.services." + name)
        if not any(isinstance(handler, _ServiceLogBridge) for handler in source.handlers):
            source.addHandler(_ServiceLogBridge())


def _positive_int_from_environment(name: str, default: int) -> int:
    """Accept only positive local logging limits; retain a safe default otherwise."""
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return default
    try:
        value = int(raw_value)
    except ValueError:
        return default
    return value if value > 0 else default


def _configured_log_level() -> int:
    configured_name = os.getenv("SING_YIN_LOG_LEVEL", "INFO").upper()
    return getattr(logging, configured_name, logging.INFO)


def _console_logging_enabled() -> bool:
    return os.getenv("SING_YIN_LOG_CONSOLE", "true").strip().lower() not in {"0", "false", "no", "off"}


def current_request_reference() -> str:
    """Return the short trace token assigned to the current HTTP request, if any."""
    return _request_reference.get()


def new_request_reference() -> str:
    reference = f"REQ-{uuid4().hex[:8].upper()}"
    assert _REQUEST_REFERENCE_PATTERN.fullmatch(reference)
    return reference


class _RequestTraceFilter(logging.Filter):
    """Attach a request trace to every local line without recording request content."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = current_request_reference()
        return True


def _attach_trace_filter(handler: logging.Handler) -> None:
    if not any(isinstance(existing, _RequestTraceFilter) for existing in handler.filters):
        handler.addFilter(_RequestTraceFilter())


def _trace_location(traceback) -> str:  # type: ignore[no-untyped-def]
    """Return code locations without exception messages or local values."""
    frames = traceback_module.extract_tb(traceback) if traceback else []
    if not frames:
        return "unknown"
    return ">".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in frames)


def configure_local_logging(log_path: Path | None = None) -> Path:
    """Configure privacy-safe rotating file and optional live-console handlers."""
    configured_directory = Path(os.getenv("SING_YIN_LOG_DIR", PROJECT_ROOT / "logs"))
    destination = (log_path or configured_directory / "app.log").resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(LOGGER_NAME)
    # Recover defensively if another library has applied a logging configuration
    # with ``disable_existing_loggers=True``.  Alembic is configured not to do so,
    # but this keeps an explicit call to this public setup function authoritative.
    logger.disabled = False
    logger.setLevel(_configured_log_level())
    logger.propagate = False
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s trace=%(request_id)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    owned_files = [handler for handler in logger.handlers if isinstance(handler, RotatingFileHandler)
        and (getattr(handler, "_sing_yin_file", False)
             or any(isinstance(item, _RequestTraceFilter) for item in handler.filters))]
    configured_file_handler = next((handler for handler in owned_files
        if isinstance(handler, _SafeRotatingFileHandler)
        and Path(handler.baseFilename).resolve() == destination), None)
    if configured_file_handler is None:
        # Open the replacement before detaching any existing sink.
        configured_file_handler = _SafeRotatingFileHandler(
            destination,
            maxBytes=_positive_int_from_environment("SING_YIN_LOG_MAX_BYTES", 2_000_000),
            backupCount=_positive_int_from_environment("SING_YIN_LOG_BACKUP_COUNT", 5),
            encoding="utf-8",
        )
        configured_file_handler._sing_yin_file = True
        logger.addHandler(configured_file_handler)
    for handler in owned_files:
        if handler is not configured_file_handler:
            logger.removeHandler(handler)
            handler.close()
    configured_file_handler.setLevel(logger.level)
    configured_file_handler.setFormatter(formatter)
    _attach_trace_filter(configured_file_handler)

    owned_console = [handler for handler in logger.handlers if getattr(handler, "_sing_yin_console", False)]
    configured_console_handler = next((handler for handler in owned_console
        if isinstance(handler, _SafeStreamHandler)), None) if _console_logging_enabled() else None
    if _console_logging_enabled() and configured_console_handler is None:
        configured_console_handler = _SafeStreamHandler()
        configured_console_handler._sing_yin_console = True
        logger.addHandler(configured_console_handler)
    for handler in owned_console:
        if handler is not configured_console_handler:
            logger.removeHandler(handler)
            handler.close()
    if configured_console_handler is not None:
        configured_console_handler.setLevel(logger.level)
        configured_console_handler.setFormatter(formatter)
        _attach_trace_filter(configured_console_handler)
    _install_service_bridges()

    logger.info(
        "event=logging_ready log_file=%s rotation_bytes=%s backups=%s console=%s",
        destination.name,
        configured_file_handler.maxBytes,
        configured_file_handler.backupCount,
        _console_logging_enabled(),
    )
    return destination


def logger() -> logging.Logger:
    """Return the application logger without configuring external outputs."""
    return logging.getLogger(LOGGER_NAME)


def new_operation_reference() -> str:
    """Create a short, non-identifying reference suitable for the UI."""
    reference = f"OP-{uuid4().hex[:8].upper()}"
    assert _REFERENCE_PATTERN.fullmatch(reference)
    return reference


def _request_target_category(path: str) -> str:
    """Classify a route without putting URLs, query strings, or user input in logs."""
    if path == "/":
        return "dashboard"
    if path == "/healthz":
        return "health"
    if path in {"/rosters", "/prefects", "/settings", "/handover", "/getting-started", "/guide", "/devotional"}:
        return path.removeprefix("/")
    if re.fullmatch(r"/rosters/\d+(?:/adjustments)?", path):
        return "roster_workflow"
    if path.startswith("/assets/") or path == "/favicon.ico":
        return "asset"
    if path.startswith("/_nicegui/"):
        return "nicegui_internal"
    return "other"


def _slow_request_threshold_ms() -> int:
    return _positive_int_from_environment("SING_YIN_SLOW_REQUEST_MS", _DEFAULT_SLOW_REQUEST_MS)


def _request_log_level(*, category: str, status_code: int, is_slow: bool) -> int:
    """Choose signal-preserving severity for one payload-free request summary.

    Successful, fast framework/static/health traffic is intentionally DEBUG-only:
    it is available during a focused diagnosis without filling normal support logs.
    Slow traffic and all HTTP failures stay visible at the default INFO level or
    above, regardless of route category.
    """
    if status_code >= 500:
        return logging.ERROR
    if status_code >= 400:
        return logging.WARNING
    if is_slow:
        return logging.WARNING
    if category in _HIGH_VOLUME_SUCCESS_CATEGORIES:
        return logging.DEBUG
    return logging.INFO


class RequestTracingMiddleware(BaseHTTPMiddleware):
    """Give each HTTP response and safe local log lines one non-identifying trace."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        reference = new_request_reference()
        token = _request_reference.set(reference)
        started_at = perf_counter()
        category = _request_target_category(request.url.path)
        try:
            response = await call_next(request)
        except Exception as error:
            logger().error(
                "event=http_request_failed method=%s target=%s error_type=%s duration_ms=%s",
                request.method,
                category,
                type(error).__name__,
                round((perf_counter() - started_at) * 1000),
            )
            raise
        else:
            response.headers["X-Request-ID"] = reference
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
            if category not in {"asset", "nicegui_internal"}:
                # NiceGUI 3.13 serves import-map/inline modules and Vue's
                # runtime template compiler. Removing 'unsafe-eval' leaves the
                # HTTP shell visible but prevents Vue from rendering any page;
                # removing 'unsafe-inline' blocks the framework bootstrap.
                # Keep this explicit framework exception narrow: third-party
                # script/style hosts remain blocked and dynamic attributes go
                # through nicegui_app.ui.html_safety.
                response.headers["Content-Security-Policy"] = (
                    "default-src 'self'; "
                    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
                    "style-src 'self' 'unsafe-inline'; "
                    "img-src 'self' data: https://i.ytimg.com https://img.youtube.com; "
                    "font-src 'self'; "
                    "connect-src 'self' ws: wss:; "
                    "media-src 'self'; "
                    "frame-src https://www.youtube-nocookie.com; "
                    "frame-ancestors 'none'; "
                    "base-uri 'none'; "
                    "form-action 'self'; "
                    "object-src 'none'"
                )
                response.headers["Cache-Control"] = "no-store"
                response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive, nosnippet"
            duration_ms = round((perf_counter() - started_at) * 1000)
            is_slow = duration_ms >= _slow_request_threshold_ms()
            request_logger = logger()
            request_logger.log(
                _request_log_level(
                    category=category,
                    status_code=response.status_code,
                    is_slow=is_slow,
                ),
                "event=http_request method=%s target=%s status=%s duration_ms=%s slow=%s",
                request.method,
                category,
                response.status_code,
                duration_ms,
                str(is_slow).lower(),
            )
            return response
        finally:
            _request_reference.reset(token)


def install_request_tracing(application: object) -> None:
    """Install HTTP trace correlation once without changing NiceGUI route behavior."""
    if getattr(application, "_sing_yin_request_tracing_installed", False):
        return
    add_middleware = getattr(application, "add_middleware", None)
    if not callable(add_middleware):
        raise TypeError("The application does not support HTTP middleware.")
    add_middleware(RequestTracingMiddleware)
    setattr(application, "_sing_yin_request_tracing_installed", True)


def record_operator_event(
    *,
    action: str,
    outcome: str,
    reference: str,
    started_at: float | None = None,
) -> None:
    """Record a payload-free operator event with optional elapsed time."""
    duration_ms = round((perf_counter() - started_at) * 1000) if started_at is not None else None
    logger().info(
        "event=operator_action reference=%s action=%s outcome=%s duration_ms=%s",
        reference,
        action,
        outcome,
        duration_ms if duration_ms is not None else "not_recorded",
    )


def record_operator_failure(
    error: BaseException,
    *,
    action: str,
    reference: str | None = None,
    started_at: float | None = None,
) -> str:
    """Record a local traceback and return a safe reference for the operator.

    Action names are developer-controlled constants.  No form values, names,
    leave reasons, roster rows, or PDF content are passed to this function.
    """
    reference = reference or new_operation_reference()
    duration_ms = round((perf_counter() - started_at) * 1000) if started_at is not None else None
    logger().warning(
        "event=operator_action_failed reference=%s action=%s error_type=%s location=%s duration_ms=%s",
        reference,
        action,
        type(error).__name__,
        _trace_location(error.__traceback__),
        duration_ms if duration_ms is not None else "not_recorded",
    )
    return reference


def record_operator_partial_failure(
    error: BaseException,
    *,
    action: str,
    reference: str,
    started_at: float | None = None,
) -> None:
    """Record that the durable write committed but its recovery snapshot failed."""
    duration_ms = round((perf_counter() - started_at) * 1000) if started_at is not None else None
    logger().warning(
        "event=operator_action_partial reference=%s action=%s durable_state=committed backup=failed error_type=%s location=%s duration_ms=%s",
        reference,
        action,
        type(error).__name__,
        _trace_location(error.__traceback__),
        duration_ms if duration_ms is not None else "not_recorded",
    )


def install_exception_hooks() -> None:
    """Keep otherwise uncaught process and thread failures in the local log."""
    global _hooks_installed
    if _hooks_installed:
        return
    previous_sys_hook = sys.excepthook

    def handle_exception(error_type, error, traceback) -> None:  # type: ignore[no-untyped-def]
        if issubclass(error_type, KeyboardInterrupt):
            previous_sys_hook(error_type, error, traceback)
            return
        logger().critical(
            "event=uncaught_process_exception error_type=%s location=%s",
            error_type.__name__,
            _trace_location(traceback),
        )

    def handle_thread_exception(args: threading.ExceptHookArgs) -> None:
        logger().critical(
            "event=uncaught_thread_exception thread=%s error_type=%s location=%s",
            args.thread.name if args.thread else "unknown",
            args.exc_type.__name__,
            _trace_location(args.exc_traceback),
        )

    if sys.excepthook is not handle_exception:
        sys.excepthook = handle_exception
    if threading.excepthook is not handle_thread_exception:
        threading.excepthook = handle_thread_exception
    _hooks_installed = True


def _is_expected_client_disconnect(error: object) -> bool:
    """Recognise the Windows socket reset emitted when a browser closes a local connection."""
    if not isinstance(error, ConnectionResetError):
        return False
    codes = {getattr(error, "errno", None), getattr(error, "winerror", None)}
    return bool(codes & _WINDOWS_CLIENT_DISCONNECT_CODES)


def install_asyncio_exception_handler(loop: asyncio.AbstractEventLoop | None = None) -> None:
    """Capture uncaught event-loop failures without exposing exception messages.

    Windows' proactor transport reports a browser closing a localhost socket as
    an event-loop exception.  That condition is recorded as an informational
    disconnect instead of alarming the operator.  Every other asynchronous
    failure remains critical. The default handler receives a safe reference;
    an explicitly installed host handler retains its context contract.
    """
    event_loop = loop or asyncio.get_running_loop()
    if getattr(event_loop, _ASYNCIO_HOOK_MARKER, False):
        return
    previous_handler = event_loop.get_exception_handler()

    def handle_asyncio_exception(
        active_loop: asyncio.AbstractEventLoop,
        context: dict[str, object],
    ) -> None:
        error = context.get("exception")
        if _is_expected_client_disconnect(error):
            logger().info("event=client_connection_closed error_type=ConnectionResetError")
            return

        error_type = type(error).__name__ if isinstance(error, BaseException) else "UnknownAsyncioError"
        traceback = error.__traceback__ if isinstance(error, BaseException) else None
        reference = new_operation_reference()
        logger().critical(
            "event=uncaught_async_exception error_type=%s reference=%s location=%s",
            error_type,
            reference,
            _trace_location(traceback),
        )
        if previous_handler is not None:
            previous_handler(active_loop, context)
        else:
            active_loop.default_exception_handler({
                "message": f"Unhandled event loop failure ({error_type}); reference={reference}",
            })

    event_loop.set_exception_handler(handle_asyncio_exception)
    setattr(event_loop, _ASYNCIO_HOOK_MARKER, True)
