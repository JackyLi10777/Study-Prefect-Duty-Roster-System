"""Route-local scheduling hint for the verified NiceGUI bootstrap resource.

Call during initial page construction. NiceGUI retains ownership of the
original deferred script, its bytes and its execution order.
"""
from urllib.parse import quote

import nicegui
from nicegui import app, ui
from starlette.requests import Request

from nicegui_app.ui.html_safety import attr


def measured_bootstrap_route(request: Request) -> bool:
    """Limit the hint to the two measured documents, not their menu groups."""
    path = request.scope.get("path", "")
    root_path = request.scope.get("root_path", "")
    if not isinstance(path, str) or not isinstance(root_path, str):
        return False
    if root_path and path.startswith(root_path):
        suffix = path[len(root_path):]
        if not suffix or suffix.startswith("/"):
            path = suffix or "/"
    # Query variants can open other roster workflows. Leave those unchanged.
    return path in {"/", "/rosters"} and not request.scope.get("query_string", b"")


def quasar_bootstrap_url(request: Request) -> str | None:
    """Match the installed template URL, or omit the optional hint safely."""
    root_path = request.scope.get("root_path", "")
    if not isinstance(root_path, str):
        return None
    # NiceGUI 3.17.1 client.py uses this header encoding and prefix join.
    prefix = quote(request.headers.get("X-Forwarded-Prefix", ""),
                   safe="/:@!$&'()*+,;=%") + root_path
    if prefix and (not prefix.startswith("/") or prefix.startswith("//") or prefix == "/"):
        return None
    # Omit ambiguous/nonlocal hints rather than changing existing prefix rules.
    # Raw '&' can undergo character-reference decoding in the framework's HTML.
    if any(ord(char) <= 32 or ord(char) == 127 or char in '\\"<>&?#'
           for char in prefix):
        return None
    return f"{prefix}/_nicegui/{nicegui.__version__}/static/quasar.umd.prod.js"


def add_quasar_bootstrap_hint() -> bool:
    """Use public page context/head HTML only for the verified production pin."""
    if nicegui.__version__ not in {"3.17.1", "3.17.1+swstdjson1"} or not app.config.prod_js:
        return False
    request = ui.context.client.request
    if not measured_bootstrap_route(request):
        return False
    href = quasar_bootstrap_url(request)
    if href is None:
        return False
    ui.add_head_html(
        '<link rel="preload" as="script" fetchpriority="high" '
        f'href="{attr(href)}">'
    )
    return True
