"""Daily-verse selection and browser-local devotional preferences."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from nicegui import ui

from nicegui_app.ui.preferences import preference_get, preference_set
from nicegui_app.ui.theme import current_theme
from roster_core import select_daily_verse


_DEVOTIONAL_GUIDANCE_THEMES = (
    "servant-leadership",
    "justice-fairness",
    "wisdom-discernment",
    "witness-light",
)
_DEVOTIONAL_COMFORT_THEMES = (
    "prayer-peace",
    "mercy-care",
    "perseverance",
    "faithfulness",
    "spiritual-formation",
)


def devotional_tone() -> str:
    preference = str(preference_get("devotional_tone", "auto"))
    if preference == "auto":
        return "comfort" if current_theme() == "dark" else "guidance"
    return preference if preference in {"guidance", "comfort"} else "guidance"


def set_devotional_tone(value: str) -> None:
    if value not in {"auto", "guidance", "comfort"}:
        return
    preference_set("devotional_tone", value)
    preference_set("dashboard_verse_offset", 0)
    ui.navigate.reload()


def dashboard_verse() -> object:
    offset = int(preference_get("dashboard_verse_offset", 0))
    themes = (
        _DEVOTIONAL_COMFORT_THEMES
        if devotional_tone() == "comfort"
        else _DEVOTIONAL_GUIDANCE_THEMES
    )
    return select_daily_verse(date.today() + timedelta(days=offset), themes_any=themes)


def refresh_dashboard_verse() -> None:
    preference_set("dashboard_verse_offset", int(preference_get("dashboard_verse_offset", 0)) + 1)
    ui.navigate.reload()


__all__ = ("dashboard_verse", "devotional_tone", "refresh_dashboard_verse", "set_devotional_tone")


def render_daily_summary() -> None:
    """A small reading invitation; the full reflection has its own destination."""
    from nicegui_app.ui.i18n import current_locale, t, ZH_HK
    verse = dashboard_verse()
    zh = current_locale() == ZH_HK
    with ui.element('aside').classes('sy-daily-reading').props('data-testid=daily-reading-summary'):
        ui.icon('menu_book').props('aria-hidden=true')
        with ui.column().classes('gap-1 min-w-0'):
            ui.label(verse.scripture_zh if zh else verse.scripture_en).classes('sy-daily-reading-verse')
            with ui.row().classes('items-center gap-3'):
                ui.label(verse.reference_zh if zh else verse.reference_en).classes('text-sm text-[var(--sy-muted)]')
                ui.link(t('daily_verse'), '/members/devotional').props('data-testid=daily-reading-open tabindex=0')


def render_devotional_reading(*, return_to='/', return_label=None) -> None:
    """Retain the original read/reflect/pray flow without an operator shell."""
    from nicegui_app.ui.i18n import current_locale, t, ZH_HK
    from nicegui_app.ui.lazy_sections import lazy_expansion
    from nicegui_app.ui.reading_navigation import ReadingNavigation
    from nicegui_app.ui.page_shared import _navigate_with_feedback
    verse = dashboard_verse()
    locale_is_zh = current_locale() == ZH_HK
    reference = verse.reference_zh if locale_is_zh else verse.reference_en
    scripture = verse.scripture_zh if locale_is_zh else verse.scripture_en
    reflection = verse.reflection_zh if locale_is_zh else verse.reflection_en
    ui.add_css(Path(__file__).with_suffix(".css").read_text(encoding="utf-8"))
    navigation = ReadingNavigation()
    def render_details() -> None:
        with ui.element("div").classes("sy-devotional-details-grid"):
            with ui.element("article").classes("sy-devotional-reflection-card"):
                ui.label(t("devotional_reflection_title")).classes("sy-devotional-caption").props("role=heading aria-level=3")
                if reflection.get("title"):
                    ui.label(reflection["title"]).classes("text-lg font-semibold")
                ui.label(reflection.get("body", "")).classes("sy-devotional-prose")
            with ui.element("article").classes("sy-devotional-reflection-card sy-devotional-prayer-card"):
                ui.label(t("devotional_prayer_title")).classes("sy-devotional-caption").props("role=heading aria-level=3")
                ui.label(reflection.get("prayer", t("why_we_serve"))).classes("sy-devotional-prose")
                ui.label(t("devotional_prepare_body")).classes("sy-devotional-prose sy-devotional-note")
        tone = str(preference_get("devotional_tone", "auto"))
        if tone not in {"auto", "guidance", "comfort"}:
            tone = "auto"
        with ui.column().classes("sy-devotional-direction"):
            ui.label(t("devotional_tone_label")).classes("font-semibold")
            tone_select = ui.radio({
                "auto": t("devotional_tone_auto"), "guidance": t("devotional_tone_guidance"),
                "comfort": t("devotional_tone_comfort"),
            }, value=tone).props("inline data-testid=devotional-tone")
            tone_select.on_value_change(lambda event: set_devotional_tone(str(event.value)))

    with ui.element("section").classes("sy-devotional-reader").props(
        'aria-labelledby=devotional-heading data-testid=devotional-reader'
    ):
        with ui.element("header").classes("sy-devotional-header"):
            ui.label("經文與默想" if locale_is_zh else "Scripture and reflection").props(
                'id=devotional-heading role=heading aria-level=1'
            ).classes("sy-devotional-heading")
            with ui.row().classes("items-center gap-2 flex-wrap"):
                ui.button(t("refresh_verse"), icon="refresh", on_click=refresh_dashboard_verse).props(
                    "outline no-caps data-testid=devotional-next-verse")
                ui.button(return_label or t("devotional_return_work"), on_click=lambda: _navigate_with_feedback(return_to)).props(
                    "flat no-caps data-testid=devotional-return-work")
        with ui.element("article").classes("sy-chapel sy-devotional-page sy-devotional-scene").props("data-testid=devotional-scene"):
            with ui.element("div").classes("sy-devotional-verse-panel"):
                ui.label(t("daily_verse")).classes("sy-devotional-caption")
                with ui.element("blockquote").classes("sy-devotional-quote"):
                    ui.label(scripture).classes("sy-verse")
                ui.label(reference).classes("sy-devotional-reference")
                ui.label(t("verse_translation_label")).classes("sy-devotional-translation")
                ui.link("閱讀默想與禱告" if locale_is_zh else "Read the reflection and prayer",
                        "#devotional-reflection").classes("sy-devotional-reflection-link").props(
                            "data-sy-toc-target=devotional-reflection tabindex=0")
        with ui.element("section").classes("sy-devotional-details").props("id=devotional-reflection"):
            details_panel = lazy_expansion(t("devotional_more"), icon="menu_book", test_id="devotional-details",
                                          render=render_details)
    navigation.register("devotional-reflection", lambda: details_panel.set_value(True))
    navigation.install()
