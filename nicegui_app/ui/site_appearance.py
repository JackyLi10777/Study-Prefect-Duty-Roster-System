"""Browser-owned site palette and background controls."""

from functools import lru_cache
from pathlib import Path

from nicegui import ui
from nicegui.elements.mixins.text_element import TextElement

from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import ZH_HK, current_locale


@lru_cache(maxsize=1)
def site_appearance_head_html() -> str:
    script = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
    return (
        '<link rel="stylesheet" href="/assets/css/sing-yin-site-appearance-v1.css">\n'
        '<script data-sy-runtime="site-appearance">' + script + '</script>'
    )


def render_site_appearance():
    """Open local appearance choices from a shared header."""
    def label(zh, en):
        return zh if current_locale() == ZH_HK else en

    title = label('外觀設定', 'Appearance settings')
    scenic_options = [
        ('coast', label('寧靜海岸', 'Quiet Coast')),
        ('woodland', label('晨光林間', 'Morning Woodland')),
    ]
    backgrounds = [('default', label('各頁預設', 'Page defaults')),
        ('plain', label('純色背景', 'Solid background')), *scenic_options]
    palettes = [
        ('default', label('原有配色', 'Original palette')),
        ('coast', label('海岸藍', 'Coast blue')),
        ('woodland', label('林間綠', 'Woodland green')),
    ]

    def control(field, text, options):
        with ui.element('label').classes('sy-appearance-field'):
            TextElement(tag='span', text=text)
            with ui.element('select').props(f'data-sy-appearance-field={field} data-testid=site-appearance-{field}'):
                for value, name in options:
                    TextElement(tag='option', text=name).props(f'value={value}')

    with ui.element('div').classes('sy-site-appearance'):
        with ui.element('button').classes('sy-site-appearance-trigger').props(
            f'type=button aria-label="{attr(title)}" title="{attr(title)}" aria-haspopup=dialog data-testid=site-appearance-open'
        ) as trigger:
            ui.icon('palette').props('aria-hidden=true')
        with ui.element('dialog').classes('sy-site-appearance-dialog').props(
            'data-testid=site-appearance-dialog'
        ) as dialog:
            dialog.props(f'aria-labelledby=site-appearance-title-{dialog.id}')
            ui.label(title).classes('sy-appearance-title').props(
                f'role=heading aria-level=2 id=site-appearance-title-{dialog.id}')
            control('palette', label('整站配色', 'Site palette'), palettes)
            control('global', label('整站及側邊欄背景', 'Site and sidebar background'), backgrounds)
            control('page', label('目前頁面背景', 'Background on this page'), [
                ('inherit', label('沿用整站背景', 'Use site background')), *backgrounds,
            ])
            ui.label(label('此瀏覽器無法保存外觀設定。', 'This browser could not save appearance settings.')).classes(
                'sy-appearance-storage-status').props('role=status hidden')
            TextElement(tag='button', text=label('完成', 'Done')).classes('sy-site-appearance-close').props(
                'type=button data-testid=site-appearance-close')
        trigger.props(f'aria-controls={dialog.html_id}')
    return trigger
