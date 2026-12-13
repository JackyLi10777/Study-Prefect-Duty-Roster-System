"""Shared route hierarchy and workflow navigation components."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from nicegui import ui

from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.trial_navigation import guarded_navigation_link, navigate_with_page_guard


@dataclass(frozen=True, slots=True)
class WorkflowStep:
    """One stable destination in a multi-page operator workflow."""

    label: str
    route: str
    icon: str
    state: str = "available"


def render_task_navigation(
    items: Iterable[tuple[str, str, str]], *, current: str, label: str, test_id: str,
) -> dict[str, ui.button]:
    """Render peer tasks using their existing routes and navigation guard.

    These are destinations, not a wizard: selecting one never completes or
    authorises a business operation. Return controls for caller-owned aliases.
    """
    controls = {}
    with ui.element("nav").classes("sy-task-navigation w-full").props(
        f'aria-label="{attr(label)}" data-testid="{attr(test_id)}"'
    ):
        for key, title, route in items:
            selected = key == current
            button = ui.button(title, on_click=None if selected else
                lambda _event, destination=route: navigate_with_page_guard(destination))
            button.props(
                f'flat no-caps data-task-key="{attr(key)}" '
                f'data-testid="{attr(test_id)}-{attr(key)}" '
                f'aria-pressed={str(selected).lower()}'
            ).classes("sy-task-navigation-button")
            if selected:
                button.props("aria-current=page").classes("is-current")
            controls[key] = button
    return controls


class ChoicePager:
    """Keep the user's place and hide the page controls when all choices fit."""

    def __init__(self, navigate, has_next):
        from nicegui_app.ui.member_surface import L
        with ui.row().classes("items-center gap-2").props("data-testid=choice-pages") as self.row:
            self.previous = ui.button(L("上一頁", "Previous"), on_click=lambda: navigate(self.page - 1)).props(
                "flat no-caps data-testid=choice-previous")
            self.position = ui.label().props("role=status")
            self.following = ui.button(L("下一頁", "Next"), on_click=lambda: navigate(self.page + 1)).props(
                "flat no-caps data-testid=choice-next")
        self.buttons = (self.previous, self.following)
        self.show(1, has_next)

    def show(self, page, has_next):
        from nicegui_app.ui.member_surface import L
        self.page, self.has_next = page, has_next
        self.position.set_text(L(f"第 {page} 頁", f"Page {page}"))
        self.row.set_visibility(page > 1 or has_next)
        self.set_enabled(True)

    def set_enabled(self, enabled):
        self.previous.set_enabled(enabled and self.page > 1)
        self.following.set_enabled(enabled and self.has_next)


def page_shortcuts(label: str):
    return ui.element("nav").classes("sy-page-shortcuts").props(f'aria-label="{attr(label)}"')


def render_page_shortcuts(items: Iterable[tuple[str, str]], *, label: str) -> None:
    with page_shortcuts(label):
        for title, route in items:
            guarded_navigation_link(ui.link(title, route))


def render_route_trail(items: Iterable[tuple[str, str | None]], *, label: str) -> None:
    """Render an accessible, explicit route trail without relying on browser history."""

    trail = list(items)
    with ui.element("nav").classes("sy-route-trail w-full").props(f'aria-label="{attr(label)}"'):
        for index, (label, route) in enumerate(trail):
            if index:
                ui.icon("chevron_right").classes("sy-route-trail-separator").props("aria-hidden=true")
            if route:
                guarded_navigation_link(ui.link(label, route).classes("sy-route-trail-link"))
            else:
                ui.label(label).classes("sy-route-trail-current").props("aria-current=page")


def render_back_action(label: str, route: str, *, test_id: str) -> None:
    """Render a predictable return action to the owning page."""

    ui.button(label, icon="arrow_back", on_click=lambda: navigate_with_page_guard(route)).props(
        f"flat no-caps data-testid={test_id}"
    ).classes("sy-back-action")


def render_workflow_navigation(
    steps: Iterable[WorkflowStep],
    *,
    current_index: int,
    label: str,
) -> None:
    """Show the operator's current location and safe next destinations."""

    workflow_steps = tuple(steps)
    if not workflow_steps:
        raise ValueError("Workflow navigation requires at least one step.")
    if current_index < 1 or current_index > len(workflow_steps):
        raise ValueError("Workflow navigation current_index is outside the available steps.")
    invalid_states = {step.state for step in workflow_steps} - {"available", "locked"}
    if invalid_states:
        raise ValueError("Workflow navigation contains an unsupported step state.")

    position = current_index / len(workflow_steps) * 100
    with (
        ui.element("nav")
        .classes("sy-workflow-navigation sy-workflow-navigation--operational-rhythm w-full")
        .props(f'aria-label="{attr(label)}" data-design-direction="B-A-C"')
        .style(f"--sy-workflow-position: {position:.2f}%")
    ):
        for index, step in enumerate(workflow_steps, start=1):
            is_current = index == current_index
            semantic_state = "current" if is_current else step.state
            classes = "sy-workflow-navigation-step"
            if is_current:
                classes += " is-current"
            if step.state == "locked":
                classes += " is-locked"
            if is_current:
                classes += " sy-workflow-navigation-content"
                control = ui.element("div").props("aria-current=step")
            else:
                state_props = "disable aria-disabled=true" if step.state == "locked" else ""
                control = ui.button(on_click=lambda route=step.route: navigate_with_page_guard(route)).props(
                    f"flat no-caps {state_props}"
                )
            with control.classes(classes).props(f"data-state={semantic_state}"):
                ui.label(f"{index:02d}").classes("sy-workflow-navigation-index")
                ui.icon(step.icon).classes("sy-workflow-navigation-icon").props("aria-hidden=true")
                ui.label(step.label).classes("sy-workflow-navigation-label")
