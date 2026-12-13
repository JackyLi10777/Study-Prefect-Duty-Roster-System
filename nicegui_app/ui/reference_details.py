"""Collapsible identifiers already authorized and required for support or recovery."""
from nicegui import ui
from nicegui_app.ui.roster_ui_common import L


def reference_details(*fields):
    with ui.expansion(L("追溯資料", "Reference details")).classes("w-full") as details:
        for title, value in fields:
            ui.label(f"{title} · {value}").classes("text-sm").style("overflow-wrap:anywhere")
    return details
