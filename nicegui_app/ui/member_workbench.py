"""Presentation for the existing Member tasks; no authority or mutation owner."""
from pathlib import Path
from nicegui import ui
from nicegui_app.ui.brand import render_service_weave_mark


def member_chrome(root):
    """Keep each route's existing links/actions in a common, responsive header."""
    ui.add_css(Path(__file__).with_suffix('.css').read_text(encoding='utf8'))
    root.classes('member-workbench', remove='max-w-3xl')
    with ui.element('header').classes('member-workbench-header'):
        with ui.row().classes('member-workbench-brand'):
            render_service_weave_mark(test_id='member-workbench-mark')
            with ui.column().classes('gap-0'):
                ui.label('服事經緯').classes('member-workbench-brand-name')
                ui.label('Service Weave').classes('member-workbench-brand-en')
        actions=ui.row().classes('member-workbench-header-actions')
    return actions
