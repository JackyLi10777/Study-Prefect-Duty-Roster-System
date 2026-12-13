"""Output theme preferences shared by roster generation, preview and download."""

from nicegui import ui

from nicegui_app.services.export_appearance import ExportAppearance
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.preferences import preference_get, preference_set


_PREFERENCE = 'roster_output_theme'
DEFAULT_THEME = 'default'
_THEMES = {
    DEFAULT_THEME: ('預設版式', 'Default style', None),
    'classic': ('經典彩色', 'Classic color', ExportAppearance(layout='classic')),
    'minimal': ('簡約列印', 'Minimal print', ExportAppearance(layout='minimal')),
    'banded': ('分組間色', 'Banded rows', ExportAppearance(layout='banded')),
}


def current_roster_theme():
    value = preference_get(_PREFERENCE, DEFAULT_THEME)
    return value if isinstance(value, str) and value in _THEMES else DEFAULT_THEME


def roster_theme_label(value):
    chinese, english, _ = _THEMES[value]
    return L(chinese, english)


def roster_theme_appearance(value):
    return _THEMES[value][2]


def roster_theme_options(*, include_default=True):
    return {key: roster_theme_label(key) for key in _THEMES if include_default or key != DEFAULT_THEME}


def roster_theme_select(*, on_change=None):
    async def changed(event):
        if isinstance(event.value, str) and event.value in _THEMES:
            preference_set(_PREFERENCE, event.value)
            if on_change is not None:
                await on_change()

    hint = L('用於更表預覽和下載', 'Used for roster preview and download')
    return ui.select(roster_theme_options(),
        label=L('更表顯示主題', 'Roster display theme'), value=current_roster_theme(),
        on_change=changed).classes('w-full max-w-sm').props(f'data-testid=roster-theme persistent-hint hint="{hint}"')
