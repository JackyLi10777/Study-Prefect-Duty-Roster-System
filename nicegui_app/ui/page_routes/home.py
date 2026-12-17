"""NiceGUI route registrations grouped by operator domain."""

from __future__ import annotations

from datetime import timedelta

from nicegui_app.ui.date_display import date_range_text
from nicegui import run, ui
from nicegui.elements.mixins.text_element import TextElement

from nicegui_app.observability import record_operator_failure
from nicegui_app.ui.components import action
from nicegui_app.ui.dashboard_flow import resolve_dashboard_next_action

from nicegui_app.runtime import get_workflow
from nicegui_app.ui.devotional import (
    dashboard_verse as _dashboard_verse,
    refresh_dashboard_verse as _refresh_dashboard_verse,
    set_devotional_tone as _set_devotional_tone,
)
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import ZH_HK, current_locale, t
from nicegui_app.ui.navigation import navigate_to
from nicegui_app.ui.page_shared import (
    _navigate_with_feedback,
    _next_monday,
    _render_feedback_channel,
    _tone_badge,
)
from nicegui_app.ui.preferences import preference_get
from nicegui_app.ui.lazy_sections import lazy_expansion
from nicegui_app.ui.maintenance_guidance import maintenance_guidance
from nicegui_app.ui.page_access import is_guest_mode as _is_guest_mode
from nicegui_app.ui.reference_navigation import render_reference_pager
from nicegui_app.ui.reading_navigation import ReadingNavigation, reading_toc
from nicegui_app.ui.search_suggestions import attach_loaded_suggestions
from nicegui_app.ui.shell import page_shell


def _weekly_overview():
    workflow = get_workflow()
    week_start = _next_monday()
    summary = workflow.dashboard_summary(week_start)
    has_prefects = summary["hasPrefects"]
    selected_week = summary["selectedWeek"]
    recent_weeks = summary["recentWeeks"]
    latest = recent_weeks[0] if recent_weeks else None
    next_action = resolve_dashboard_next_action(
        has_prefects=has_prefects,
        week_start=week_start,
        selected_week=selected_week,
        latest_week=latest,
    )
    return week_start, latest, next_action


@ui.page("/")
def dashboard_page() -> None:
    week_start, latest, next_action = _weekly_overview()
    with page_shell("/"):
        with ui.row().classes("sy-dashboard-grid w-full items-stretch"):
            with ui.element("section").classes("sy-workbench grow min-w-0").props(
                "aria-labelledby=dashboard-workbench-title data-testid=dashboard-current-week"
            ):
                with ui.column().classes("gap-3 min-w-0"):
                    ui.html(t("workbench_title"), tag="h2").classes("sy-workbench-title").props(
                        "id=dashboard-workbench-title"
                    )
                    TextElement(tag="time", text=date_range_text(week_start, week_start + timedelta(days=4))).classes(
                        "text-sm text-[var(--sy-muted)]"
                    ).props(f"data-testid=dashboard-week-start datetime={week_start.isoformat()}")
                    _tone_badge(t(next_action.status_key), next_action.tone)
                action(
                    t(next_action.action_key),
                    icon=next_action.icon,
                    on_click=lambda: _navigate_with_feedback(next_action.destination),
                    test_id="dashboard-next-action",
                    classes="mt-4 w-full",
                )
            with ui.element("aside").classes("sy-dashboard-history").props(
                "aria-labelledby=dashboard-history-title data-testid=dashboard-history"
            ):
                with ui.element("header").classes("sy-dashboard-history-header"):
                    ui.html(t("dashboard_archive"), tag="h2").classes("sy-dashboard-history-title").props(
                        "id=dashboard-history-title"
                    )
                if latest is None:
                    with ui.element("div").classes("sy-dashboard-history-empty").props("role=status"):
                        ui.icon("event_note").classes("sy-dashboard-history-empty-icon").props("aria-hidden=true")
                        with ui.column().classes("gap-1 min-w-0"):
                            ui.label(t("no_rosters")).classes("sy-dashboard-history-empty-title")
                else:
                    if next_action.destination != f"/rosters/{latest['id']}":
                        with ui.element("ul").classes("sy-dashboard-history-list"):
                            with ui.element("li").classes("sy-dashboard-history-item"):
                                with ui.row().classes("w-full items-start justify-between gap-3 no-wrap"):
                                    with ui.column().classes("gap-1 min-w-0"):
                                        start = latest["weekStart"]
                                        ui.label(date_range_text(start, start + timedelta(days=4))).classes("sy-dashboard-history-week")
                                    status = str(latest["status"])
                                    _tone_badge(
                                        t("published") if status == "published" else t("withdrawn") if status == "withdrawn" else t("draft"),
                                        "stable" if status == "published" else "attention" if status == "withdrawn" else "action",
                                    )
                                action(
                                    t("view"),
                                    icon="arrow_forward",
                                    on_click=lambda item=latest: navigate_to(f"/rosters/{item['id']}"),
                                    variant="quiet",
                                    test_id="dashboard-history-action",
                                    classes="sy-dashboard-history-action",
                                )
                    action(t("dashboard_all_rosters"), icon="history",
                        on_click=lambda: navigate_to("/rosters/history"), variant="quiet",
                        test_id="dashboard-all-history", classes="mt-2")


@ui.page("/dashboard")
def dashboard_alias() -> None:
    navigate_to("/")


@ui.page("/getting-started")
def getting_started_page() -> None:
    week_start, _, next_action = _weekly_overview()
    needs_directory = next_action.action_key == "open_prefects"
    published = next_action.status_key == "published"
    has_draft = next_action.action_key == "flow_open_draft"
    if published:
        steps = (("start_published", "start_export"), ("start_adjust", "start_cover"))
        current_step = 1
    else:
        draft_note = "start_replace" if next_action.status_key == "withdrawn" else "start_leave"
        steps = (
            ("start_people", "start_import" if needs_directory else "start_check_people"),
            ("start_saved", "start_resume") if has_draft else ("start_plan", draft_note),
            ("start_publish", "start_review"),
        )
        current_step = 1 if needs_directory else (3 if has_draft else 2)

    with page_shell("/getting-started"):
        navigation = ReadingNavigation()
        with ui.element("section").classes("sy-start").props("id=start-intro"):
            with ui.element("header").classes("sy-start-week"):
                ui.label(t("workbench_title"))
                TextElement(tag="time", text=date_range_text(week_start, week_start + timedelta(days=4))).props(
                    f"data-testid=start-week datetime={week_start.isoformat()}"
                )
            with ui.element("ol").classes("sy-start-steps").props(
                f'id=start-first-steps aria-label="{attr(t("start_toc_first_steps"))}"'
            ):
                for index, (title, detail) in enumerate(steps, 1):
                    with ui.element("li") as row:
                        ui.label(f"{index:02}").classes("sy-start-number").props("aria-hidden=true")
                        with ui.element("div").classes("sy-start-copy"):
                            ui.html(t(title), tag="h2")
                            ui.label(t(detail))
                        if index == current_step:
                            row.props("aria-current=step")
                            action(t(next_action.action_key), icon=next_action.icon,
                                   on_click=lambda: navigate_to(next_action.destination), test_id="start-next-action")
                        elif published:
                            action(t("start_adjust_guide"), variant="quiet",
                                   on_click=lambda: navigate_to("/guide#guide-after-publish"),
                                   test_id="start-adjust-guide")
                        elif index == 1:
                            action(t("start_view_people"), variant="quiet", on_click=lambda: navigate_to("/prefects"),
                                   test_id="start-view-people")

            def render_reference() -> None:
                with ui.column().classes("w-full gap-1").props("data-testid=reference-index"):
                    for icon, label, route in (
                        ("person_search", "start_help_vacancy", "/guide#guide-issue-vacancy"),
                        ("update", "start_help_stale", "/guide#guide-issue-stale"),
                        ("balance", "start_help_fairness", "/guide#guide-fairness-review"),
                        ("verified_user", "start_help_platform", "/platform"),
                    ):
                        action(t(label), icon=icon, variant="quiet",
                               on_click=lambda destination=route: navigate_to(destination))

            with ui.element("section").props("id=start-reference-map"):
                reference_panel = lazy_expansion(t("start_reference_title"), icon="help_outline",
                                                 test_id="start-reference-details", render=render_reference)
            navigation.register("start-first-steps", lambda: None)
            navigation.register("start-reference-map", lambda: reference_panel.set_value(True))
            navigation.install()
            render_reference_pager(next_=("/guide", "operator_guide"))


@ui.page("/guide")
async def operator_guide_page() -> None:
    overview, guest, guidance_reference = None, None, None
    try:
        guest = _is_guest_mode()
        overview = await run.io_bound(get_workflow().backup_overview)
    except Exception as error:
        # Guidance remains available when current recovery capability is unknown.
        guidance_reference = record_operator_failure(error, action='guide_backup_guidance_read')
    guidance = maintenance_guidance(overview, guest=guest)

    def guide_text(key):
        return guidance[key] if key in guidance else t(key)

    groups = (
        (
            "guide-week-start",
            "guide_group_week_start_title",
            (("guide_week_start_title", "guide_week_start_body"),),
        ),
        (
            "guide-before-publish",
            "guide_group_before_publish_title",
            (("guide_before_publish_title", "guide_before_publish_body"),),
        ),
        (
            "guide-after-publish",
            "guide_group_after_publish_title",
            (("guide_after_publish_title", "guide_after_publish_body"),),
        ),
        (
            "guide-fairness-review",
            "guide_group_fairness_review_title",
            (("guide_fairness_review_title", "guide_fairness_review_body"),),
        ),
        (
            "guide-annual-handover",
            "guide_group_annual_handover_title",
            (("guide_annual_handover_title", "guide_annual_handover_body"),),
        ),
    )
    issues = (
        ("guide_issue_vacancy_seen", "guide_issue_vacancy_meaning", "guide_issue_vacancy_next"),
        ("guide_issue_stale_seen", "guide_issue_stale_meaning", "guide_issue_stale_next"),
        ("guide_issue_publish_seen", "guide_issue_publish_meaning", "guide_issue_publish_next"),
        ("guide_issue_backup_seen", "guide_issue_backup_meaning", "guide_issue_backup_next"),
        ("guide_issue_restore_seen", "guide_issue_restore_meaning", "guide_issue_restore_next"),
        ("guide_issue_session_seen", "guide_issue_session_meaning", "guide_issue_session_next"),
        ("guide_issue_pdf_seen", "guide_issue_pdf_meaning", "guide_issue_pdf_next"),
        ("guide_issue_upload_seen", "guide_issue_upload_meaning", "guide_issue_upload_next"),
        ("guide_issue_network_seen", "guide_issue_network_meaning", "guide_issue_network_next"),
        ("guide_issue_withdraw_seen", "guide_issue_withdraw_meaning", "guide_issue_withdraw_next"),
        ("guide_issue_support_seen", "guide_issue_support_meaning", "guide_issue_support_next"),
    )
    with page_shell("/guide"):
        navigation = ReadingNavigation()
        with ui.element("section").classes("w-full max-w-4xl").props(
            f'aria-label="{attr(t("operator_guide"))}"'
        ):
            with ui.column().classes("gap-2 max-w-3xl"):
                ui.label(t("guide_intro")).classes("text-[var(--sy-muted)] leading-7")
                if guidance_reference is not None:
                    ui.label(guidance_reference).props('role=status data-testid=guide-capability-reference')
        # Search includes unmounted answers; only this small translated index is
        # eager, not hidden answer controls or a second full table.
        entries = [
            (anchor, anchor, t(title_key), guide_text(body_key).splitlines())
            for anchor, _group_key, sections in groups for title_key, body_key in sections
        ]
        entries.extend(
            (f"guide-issue-{seen.removeprefix('guide_issue_').removesuffix('_seen')}",
             "guide-troubleshooting", t(seen), (t(meaning), guide_text(next_step)))
            for seen, meaning, next_step in issues
        )
        with ui.column().classes("w-full max-w-4xl gap-2"):
            search = ui.input(label=t("guide_search"), placeholder=t("guide_search_hint")).props(
                "clearable maxlength=400 debounce=150 data-testid=guide-search"
            ).classes("w-full")
            suggest_titles, clear_titles = attach_loaded_suggestions(search)
            category = ui.select(
                {"all": t("guide_all_categories"), **{anchor: t(key) for anchor, key, _ in groups},
                 "guide-troubleshooting": t("guide_troubleshooting_title")},
                value="all", label=t("guide_category"),
            ).props("data-testid=guide-category").classes("w-full")
            reading_toc(tuple((anchor, key) for anchor, key, _ in groups) +
                        (("guide-troubleshooting", "guide_troubleshooting_title"),))
            no_results = ui.label(t("guide_no_results")).props(
                "role=status aria-live=polite data-testid=guide-no-results"
            ).classes("text-sm text-[var(--sy-muted)]")
            no_results.set_visibility(False)
            task_links = {
                'guide-week-start': ('guide_open_draft', '/rosters'),
                'guide-before-publish': ('guide_open_history', '/rosters/history'),
                'guide-after-publish': ('guide_open_history', '/rosters/history'),
                'guide-fairness-review': ('guide_open_fairness', '/prefects?task=fairness'),
            }
            panels = {}
            for anchor, group, title, paragraphs in entries:
                if anchor == "guide-issue-vacancy":
                    ui.element("div").props("id=guide-troubleshooting data-testid=guide-troubleshooting")

                def render_answer(values=paragraphs, answer_anchor=anchor) -> None:
                    target = task_links.get(answer_anchor)
                    for paragraph in values:
                        ui.label(paragraph).classes("text-sm leading-6 whitespace-pre-line text-[var(--sy-muted)]")
                    if target:
                        label, path = target
                        key = 'task'
                    elif answer_anchor in {'guide-annual-handover', 'guide-issue-backup', 'guide-issue-restore'}:
                        label, path = 'open_backup_settings', '/settings?task=maintenance'
                        key = 'maintenance'
                    else:
                        return
                    ui.link(t(label), path).classes('min-h-11 inline-flex items-center sy-fg-action font-semibold').style(
                        'text-underline-offset: .25em').props(f'data-testid=guide-{key}-{answer_anchor}')

                with ui.element("section").classes("w-full").props(f"id={anchor}"):
                    panels[anchor] = lazy_expansion(title, icon="help_outline",
                        test_id=f"guide-answer-{anchor}", render=render_answer)

            def filter_answers() -> None:
                query = str(search.value or "").strip().casefold()[:400]
                visible_count = 0
                titles = []
                for anchor, group, title, paragraphs in entries:
                    visible = (category.value == "all" or category.value == group) and (
                        not query or query in " ".join((title, *paragraphs)).casefold()
                    )
                    panels[anchor].set_visibility(visible)
                    visible_count += int(visible)
                    if visible and query:
                        titles.append(title)
                no_results.set_visibility(visible_count == 0)
                if query:
                    suggest_titles(search.value, titles)
                else:
                    clear_titles()

            search.on_value_change(lambda _: filter_answers())
            category.on_value_change(lambda _: filter_answers())

            def reveal_answer(anchor: str) -> None:
                # A linked answer can be revealed without destroying a search.
                # The next deliberate filter change restores ordinary results.
                panels[anchor].set_visibility(True)
                panels[anchor].set_value(True)
                no_results.set_visibility(False)

            for anchor in panels:
                navigation.register(anchor, lambda target=anchor: reveal_answer(target))
            navigation.register("guide-troubleshooting", lambda: reveal_answer("guide-issue-vacancy"))
            navigation.install()
        _render_feedback_channel(source="/guide")
        ui.button(t("open_system_architecture"), icon="account_tree", on_click=lambda: navigate_to("/system-architecture")).props("flat").classes("self-start")
        render_reference_pager(previous=("/getting-started", "getting_started"), next_=("/handover", "handover"))



@ui.page("/devotional")
def devotional_page() -> None:
    from nicegui_app.ui.devotional import render_devotional_reading
    with page_shell("/devotional"):
        render_devotional_reading()
