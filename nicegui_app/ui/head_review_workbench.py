"""Task-first presentation for existing authorized Head review projections."""
from pathlib import Path
from urllib.parse import quote, urlencode
from nicegui import ui
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.member_workbench import member_chrome
from nicegui_app.ui.workflow_navigation import render_page_shortcuts


def review_groups():
    return {"swap": L("互調", "Swaps"), "cover": L("代崗", "Cover requests"),
        "return": L("補當值", "Return duties"), "other": L("其他調更", "Other duty changes")}


def head_exchange_destination(phase="", group="", *, request_id=""):
    route = "/members/head/exchanges"
    if request_id:
        route += "/" + quote(request_id, safe="")
    query = urlencode({key: value for key, value in (("view", phase), ("filter", group)) if value})
    return f"{route}?{query}" if query else route


def review_chrome(root, title, links):
    ui.add_css(Path(__file__).with_suffix('.css').read_text(encoding='utf8'))
    root.classes('head-review-workbench')
    member_chrome(root)
    if title:
        review_heading(title, level=1)
    if links:
        render_page_shortcuts(links, label=L('審核相關入口', 'Review shortcuts'))


def review_heading(title, *, level=2):
    ui.label(title).classes('head-review-title' if level == 1 else 'head-review-heading').props(
        f'role=heading aria-level={level}')


def head_exchange_chrome(root, title, links):
    review_chrome(root, title, links)
    ui.add_css(Path(__file__).with_name('member_exchange_workbench.css').read_text(encoding='utf8'))
    root.classes('exchange-workbench')


def effective_comparison(current, after, days_label):
    # Both lists come from the same authoritative preview, not local inference.
    with ui.element('dl').classes('head-review-comparison'):
        for label, values in ((L('目前生效', 'Currently effective'), current),
                              (L('批准後生效', 'Effective if approved'), after)):
            with ui.element('div'):
                with ui.element('dt'):
                    ui.label(label).classes('font-semibold')
                with ui.element('dd'):
                    ui.label(days_label(values))


def request_context(record, days_label):
    ui.label(record['name']).classes('font-semibold head-review-person-name')
    ui.label(L('申請減少：', 'Requested reduction: ') + days_label(record['removals']))
    scope = record.get('scope')
    if scope:
        period = scope['start'] if scope['start'] == scope['end'] else f"{scope['start']} → {scope['end']}"
        ui.label(L('指定日期：', 'Dates: ') + period).classes('head-review-meta')
    else:
        ui.label(L('恆常可當值日', 'Recurring available weekdays')).classes('head-review-meta')
