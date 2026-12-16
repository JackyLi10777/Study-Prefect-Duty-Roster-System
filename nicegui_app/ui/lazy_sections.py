"""Retained first-use sections for operator details, not hidden eager forms."""
from collections.abc import Callable

from nicegui import events, ui
from nicegui.elements.mixins.value_element import ValueElement
from nicegui_app.ui.i18n import current_locale


class ResponsiveTabs(ui.tabs, component="responsive_tabs.js"):
    """Accept local selection immediately so a quick second click is not lost.

    NiceGUI's documented value contract still sends every selection to the
    server for first-use loading. It does not echo old selections to the tab bar.
    """

    # The component owns its scalar v-model. NiceGUI's generic LOOPBACK=False
    # path stores the event argument array, which is not a valid QTabs value.
    LOOPBACK = None

    def __init__(self, *, value=None, on_change=None):
        # Use the component tag rather than Tabs' fixed q-tabs tag; retain the
        # public ValueElement binding/event contract and Tab ancestor relation.
        ValueElement.__init__(self, value=value, on_value_change=on_change)


def render_lazy_tab(tabs: ui.tabs, name: str, render: Callable[[], None]) -> ui.tab_panel:
    """Mount a panel's controls on first selection; its parent must keep alive.

    Retention matters for native input, file previews and editor bindings, not
    just Python values. Changing tabs is not consent to save or discard input.
    """
    with ui.tab_panel(name).classes("px-0").props(f"data-testid=lazy-tab-{name}") as panel:
        content = ui.column().classes("w-full")
        with content:
            ui.spinner(size="sm").props("aria-hidden=true")
    mounted = False

    def mount(event=None):
        nonlocal mounted
        if mounted or (event.value if event is not None else tabs.value) != name:
            return
        content.clear()
        try:
            with content:
                render()
        except Exception:
            content.clear()
            with content:
                ui.label("Unable to load this section." if current_locale() == "en" else "未能載入此部分。").props("role=alert")
                ui.button("Retry" if current_locale() == "en" else "重試", icon="refresh", on_click=lambda: mount()).props("outline")
            raise
        mounted = True

    tabs.on_value_change(mount)
    mount()
    return panel


def lazy_expansion(label: str, *, icon: str | None = None, test_id: str, render: Callable[[], None]) -> ui.expansion:
    with ui.expansion(label, icon=icon, value=False).classes("w-full").props(
        f"data-testid={test_id}"
    ) as expansion:
        content = ui.column().classes("w-full").props(f"data-testid={test_id}-content")
    mounted = False

    def mount(event: events.ValueChangeEventArguments) -> None:
        nonlocal mounted
        if not event.value or mounted:
            return
        try:
            with content:
                render()
        except Exception:
            content.clear()
            raise
        mounted = True

    expansion.on_value_change(mount)
    expansion.on("before-hide", js_handler=f"""() => {{
        const root = document.getElementById('c{expansion.id}');
        const content = document.getElementById('c{content.id}');
        if (content?.contains(document.activeElement)) {{
            root?.querySelector('.q-expansion-item__container > .q-item')?.focus({{preventScroll:true}});
        }}
    }}""")
    return expansion
