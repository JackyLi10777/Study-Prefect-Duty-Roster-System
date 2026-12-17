"""Daily-verse selection and browser-local devotional preferences."""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from nicegui import ui

from nicegui_app.ui.html_safety import attr, text as html_text
from nicegui_app.ui.preferences import preference_delete, preference_get, preference_set
from nicegui_app.ui.theme import current_theme
from roster_core import load_devotional_seed, select_daily_verse

PASSAGE_ART = {
    "Acts 24:16": "devotional-path-v1.webp",
    "Galatians 6:2": "devotional-bridge-v1.webp",
}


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


def _open_new_reading() -> None:
    # A different passage starts at the verse, even after a link to a prayer.
    ui.run_javascript("""history.replaceState(history.state, '', location.pathname + location.search);
        history.scrollRestoration = 'manual';
        window.location.reload();""")


def set_devotional_tone(value: str) -> None:
    if value not in {"auto", "guidance", "comfort"}:
        return
    preference_set("devotional_tone", value)
    preference_delete("devotional_day_theme")
    preference_set("dashboard_verse_offset", 0)
    _open_new_reading()


def dashboard_verse() -> object:
    today = date.today()
    offset = int(preference_get("dashboard_verse_offset", 0))
    tone = devotional_tone()
    if preference_get("devotional_tone", "auto") == "auto":
        # Keep today's reading order when a language change reloads the page.
        day, _, selected = str(preference_get("devotional_day_theme", "")).partition("/")
        if day == today.isoformat() and selected in {"guidance", "comfort"}:
            tone = selected
        else:
            preference_set("devotional_day_theme", f"{today}/{tone}")
    themes = _DEVOTIONAL_COMFORT_THEMES if tone == "comfort" else _DEVOTIONAL_GUIDANCE_THEMES
    return select_daily_verse(today + timedelta(days=offset), themes_any=themes)


def refresh_dashboard_verse() -> None:
    preference_set("dashboard_verse_offset", int(preference_get("dashboard_verse_offset", 0)) + 1)
    _open_new_reading()


__all__ = ("dashboard_verse", "devotional_tone", "refresh_dashboard_verse", "set_devotional_tone")


def _verse_phrases(scripture: str) -> str:
    """Group short clauses for reading while retaining the source spaces and closing quotes."""
    parts = re.split(r"(\s+)|(?<=[，。；：？！])(?=\w|[「『])", scripture)
    return "".join(
        part if part.isspace() else f"<span>{html_text(part)}</span>"
        for part in parts if part
    )


def render_daily_summary() -> None:
    """Keep reading optional. Opening the workbench does not select a verse."""
    from nicegui_app.ui.i18n import current_locale, ZH_HK

    with ui.element("aside").classes("sy-daily-reading").props("data-testid=daily-reading-summary"):
        ui.icon("menu_book").props("aria-hidden=true")
        ui.link("經文與默想" if current_locale() == ZH_HK else "Scripture and reflection",
                "/members/devotional").props("data-testid=daily-reading-open tabindex=0")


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
    back = return_label or t("devotional_return_work")
    title = "經文與默想" if locale_is_zh else "Scripture and reflection"
    larger = "放大經文和默想" if locale_is_zh else "Larger reading text"
    tools = "網站選單" if locale_is_zh else "Site navigation"

    def render_details() -> None:
        with ui.element("div").classes("sy-devotional-details-grid"):
            with ui.element("article").classes("sy-devotional-reflection"):
                ui.label(t("devotional_reflection_title")).classes("sy-devotional-caption").props(
                    "role=heading aria-level=2")
                ui.label(reflection.get("body", "")).classes("sy-devotional-prose")
            with ui.element("article").classes("sy-devotional-prayer"):
                ui.label(t("devotional_prayer_title")).classes("sy-devotional-caption").props(
                    "role=heading aria-level=2")
                ui.label(reflection.get("prayer", t("why_we_serve"))).classes("sy-devotional-prose")
                ui.label(t("devotional_prepare_body")).classes("sy-devotional-note")
            with ui.link(target="#devotional-source").classes("sy-devotional-top").props("tabindex=0"):
                ui.icon("north").props("aria-hidden=true")
                ui.label("回到經文" if locale_is_zh else "Back to the verse")
        # Only offer a reading direction when it selects a different group of passages.
        readings = load_devotional_seed()
        guidance = {e.id for e in readings if set(e.themes).intersection(_DEVOTIONAL_GUIDANCE_THEMES)}
        comfort = {e.id for e in readings if set(e.themes).intersection(_DEVOTIONAL_COMFORT_THEMES)}
        if not guidance or not comfort or guidance == comfort:
            return
        tone = str(preference_get("devotional_tone", "auto"))
        if tone not in {"auto", "guidance", "comfort"}:
            tone = "auto"
        with ui.column().classes("sy-devotional-direction"):
            ui.label(t("devotional_tone_label")).classes("font-semibold").props("id=devotional-tone-label")
            tone_select = ui.radio({
                "auto": t("devotional_tone_auto"), "guidance": t("devotional_tone_guidance"),
                "comfort": t("devotional_tone_comfort"),
            }, value=tone).props("inline data-testid=devotional-tone aria-labelledby=devotional-tone-label")
            tone_select.on_value_change(lambda event: set_devotional_tone(str(event.value)))

    reader = ui.element("section").classes("sy-devotional-reader").props(
        'aria-labelledby=devotional-heading data-testid=devotional-reader'
    )
    artwork = PASSAGE_ART.get(verse.reference_en)
    if artwork:
        reader.classes("sy-illustrated").style(f"--reading-illustration: url('/assets/atmosphere/{artwork}')")
    with reader:
        with ui.element("header").classes("sy-devotional-header"):
            with ui.button(on_click=lambda: _navigate_with_feedback(return_to)).props(
                f'flat no-caps data-testid=devotional-return-work aria-label="{attr(back)}" title="{attr(back)}"'
            ).classes("sy-devotional-back"):
                ui.icon("arrow_back").props("aria-hidden=true")
                ui.label(back).classes("sy-devotional-back-label")
            ui.label(title).props(
                'id=devotional-heading role=heading aria-level=1 tabindex=-1'
            ).classes("sy-devotional-heading")
            with ui.element("div").classes("sy-devotional-tools"):
                with ui.element("button").props(
                    f'type=button data-testid=devotional-size aria-label="{attr(larger)}" title="{attr(larger)}" aria-pressed=false'
                ).on("click", js_handler="""e => {
                    const button = e.currentTarget;
                    const enlarged = String(button.getAttribute('aria-pressed') !== 'true');
                    button.setAttribute('aria-pressed', enlarged);
                    try { sessionStorage.setItem('sy:reading-size', enlarged); } catch {}
                }"""):
                    ui.icon("format_size").props("aria-hidden=true")
                with ui.element("button").classes("sy-devotional-menu").props(
                    f'type=button data-testid=devotional-menu aria-label="{attr(tools)}" title="{attr(tools)}" aria-expanded=false'
                ).on("click", js_handler="""e => {
                    const button = e.currentTarget;
                    const reveal = button.getAttribute('aria-expanded') !== 'true';
                    button.setAttribute('aria-expanded', String(reveal));
                    if (reveal) {
                        const bar = button.closest('.trial-navigation-enabled')?.querySelector('.trial-global-bar');
                        if (!bar) return;
                        const controls = bar.querySelectorAll('button:not(:disabled)');
                        Array.from(controls).find(control => control.getClientRects().length)?.focus({preventScroll: true});
                        bar.scrollIntoView({block: 'start'});
                    } else {
                        button.focus({preventScroll: true});
                        button.scrollIntoView({block: 'nearest'});
                    }
                }"""):
                    ui.icon("menu").props("aria-hidden=true")
                    ui.icon("close").props("aria-hidden=true")
        with ui.element("article").classes("sy-chapel sy-devotional-page sy-devotional-scene").props(
            "data-testid=devotional-scene aria-labelledby=devotional-source"
        ):
            with ui.element("div").classes("sy-devotional-verse-panel"):
                with ui.element("div").classes("sy-devotional-source").props(
                    "id=devotional-source role=heading aria-level=2 tabindex=-1"
                ):
                    ui.label(t("daily_verse")).classes("sy-devotional-caption")
                    ui.label(reference).classes("sy-devotional-reference")
                with ui.element("blockquote").classes("sy-devotional-quote"):
                    long_verse = len(scripture) > (62 if locale_is_zh else 210)
                    if locale_is_zh and not long_verse and any(mark in scripture for mark in "；，。？！"):
                        ui.html(_verse_phrases(scripture)).classes("sy-verse sy-verse-phrases")
                    else:
                        ui.label(scripture).classes("sy-verse sy-verse-long" if long_verse else "sy-verse")
                ui.label(t("verse_translation_label")).classes("sy-devotional-translation")
                with ui.element("div").classes("sy-devotional-actions"):
                    with ui.link(target="#devotional-reflection").classes("sy-devotional-reflection-link").props(
                        "data-sy-toc-target=devotional-reflection tabindex=0"
                    ):
                        ui.label("默想與禱告" if locale_is_zh else "Reflection and prayer")
                        ui.icon("south").props("aria-hidden=true")
                    ui.button(t("refresh_verse"), icon="refresh", on_click=refresh_dashboard_verse).props(
                        "flat no-caps data-testid=devotional-next-verse")
        with ui.element("section").classes("sy-devotional-details").props("id=devotional-reflection"):
            details_panel = lazy_expansion(reflection.get("title") or t("devotional_more"), icon="menu_book",
                                           test_id="devotional-details", render=render_details).props(":duration=0")
    navigation.register("devotional-reflection", lambda: details_panel.set_value(True))
    ui.run_javascript("""try {
        if (sessionStorage.getItem('sy:reading-size') === 'true')
            document.querySelector('[data-testid="devotional-size"]')?.setAttribute('aria-pressed', 'true');
    } catch {}""")
    navigation.install()
