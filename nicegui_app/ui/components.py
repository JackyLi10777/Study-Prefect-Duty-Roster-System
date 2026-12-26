"""Public, semantic NiceGUI components shared by every access mode.

The application deliberately keeps NiceGUI and Quasar as its only frontend
runtime.  This module translates mature component-library principles into a
small Python API: every control exposes a complete state, semantic colour is
chosen by purpose, and Admin/Guest pages render the same DOM skeleton.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import contextmanager
from itertools import count
import json
from typing import Iterator, Literal, TypeVar

from nicegui import ui

from nicegui_app.ui.html_safety import attr, text
from nicegui_app.ui.i18n import t
from nicegui_app.ui.reference_navigation import (
    ReferenceDestination,
    ReferenceItem,
    render_page_toc,
    render_reference_pager,
)


ActionVariant = Literal["primary", "secondary", "quiet", "attention", "danger"]
IconStoryCategory = Literal["preview", "persistent", "lifecycle", "role", "static"]
StatusTone = Literal["action", "stable", "attention", "danger", "neutral"]
WorkflowState = Literal["active", "done", "pending"]
DialogPresentation = Literal["modal", "sheet", "alert", "status"]
MotionPatternName = Literal[
    "platform-continuity",
    "workflow-current",
    "operation-stage",
]
_Control = TypeVar("_Control")
_FIELD_SEQUENCE = count(1)


@contextmanager
def motion_pattern(
    name: MotionPatternName,
    *,
    tag: str = "div",
    classes: str = "",
    test_id: str | None = None,
    labelled_by: str | None = None,
    props: str = "",
) -> Iterator[object]:
    """Expose a semantic motion request without creating a page-owned timeline."""

    prop_tokens = [f"data-sy-motion-pattern={name}"]
    if test_id:
        prop_tokens.append(f"data-testid={test_id}")
    if labelled_by:
        prop_tokens.append(f"aria-labelledby={labelled_by}")
    if props:
        prop_tokens.extend(props.split())
    with ui.element(tag).classes(f"sy-motion-pattern {classes}".strip()).props(
        " ".join(prop_tokens)
    ) as element:
        yield element


def action(
    text: str,
    *,
    icon: str | None = None,
    on_click: Callable[..., object] | None = None,
    variant: ActionVariant = "primary",
    busy: bool = False,
    disabled: bool = False,
    test_id: str | None = None,
    classes: str = "",
    motion_role: str | None = None,
    icon_story_to: str | None = None,
    icon_story_category: IconStoryCategory | None = None,
):
    """Render one action with complete state and optional semantic icon metadata."""

    props = {
        "primary": "color=primary",
        "secondary": "outline color=primary",
        "quiet": "flat",
        "attention": "outline",
        "danger": "color=negative",
    }[variant]
    if busy:
        props += " loading aria-busy=true"
    elif disabled:
        props += " aria-disabled=true"
    if test_id:
        props += f" data-testid={test_id}"
    if motion_role:
        props += f" data-sy-icon-motion-role={motion_role}"
    if icon_story_to:
        props += f" data-sy-icon-story-to={icon_story_to}"
    if icon_story_category:
        props += f" data-sy-icon-story-category={icon_story_category}"
    button = ui.button(text, icon=icon, on_click=on_click).props(props).classes(
        f"sy-action sy-action--{variant} {classes}".strip()
    )
    if busy or disabled:
        # Keep NiceGUI's server-side event gate in sync with Quasar's visual
        # state. A literal ``disable`` prop alone leaves ``button.enabled``
        # true, so a later ``enable()`` cannot transition the control.
        button.disable()
    return button


def field(
    *,
    label: str,
    control_factory: Callable[[], _Control],
    description: str | None = None,
    optional: bool = False,
    error: str | None = None,
    read_only: bool = False,
    test_id: str | None = None,
) -> _Control:
    """Render a labelled field with persistent help/error and focus metadata."""

    sequence = next(_FIELD_SEQUENCE)
    label_id = f"sy-field-label-{sequence}"
    description_id = f"sy-field-description-{sequence}"
    error_id = f"sy-field-error-{sequence}"
    wrapper_props = ["role=group", f"aria-labelledby={label_id}"]
    if error:
        wrapper_props.append("data-invalid=true")
    if read_only:
        wrapper_props.append("data-readonly=true")
    if test_id:
        wrapper_props.append(f"data-testid={test_id}")

    with ui.element("div").classes("sy-field w-full").props(" ".join(wrapper_props)):
        with ui.row().classes("sy-field-heading w-full items-baseline gap-2"):
            ui.label(label).classes("sy-field-label").props(f"id={label_id}")
            if optional:
                ui.label(t("optional")).classes("sy-field-optional")
        control = control_factory()
        described_by: list[str] = []
        if description:
            ui.label(description).classes("sy-field-description").props(f"id={description_id}")
            described_by.append(description_id)
        if error:
            ui.label(error).classes("sy-field-error").props(f"id={error_id} role=alert aria-live=polite")
            described_by.append(error_id)
        control_props = [f"aria-labelledby={label_id}"]
        if described_by:
            control_props.append(f"aria-describedby={' '.join(described_by)}")
        if error:
            control_props.append("aria-invalid=true")
        if read_only:
            control_props.append("readonly aria-readonly=true")
        control.props(" ".join(control_props))
    return control


def status(text: str, tone: StatusTone = "neutral", *, props: str = ""):
    """Render a status whose text/icon remain meaningful without colour."""

    icon = {
        "action": "arrow_forward",
        "stable": "check_circle",
        "attention": "error_outline",
        "danger": "report",
        "neutral": "info",
    }[tone]
    badge = ui.badge(color=None).classes(f"sy-status-badge sy-tone-{tone}")
    badge.props(f'role=status aria-label="{attr(text)}" {props}'.strip())
    with badge:
        ui.icon(icon).classes("sy-status-badge-icon").props("aria-hidden=true")
        ui.label(text).classes("sy-status-badge-label")
    return badge


def bind_dialog_keyboard(modal, can_close=lambda: True):
    # Quasar 2.18.5's shared Escape/focus guards only register on desktop.
    # A component-owned DOM event also serves hardware keyboards on touch UAs.
    def escape():
        if not modal.is_deleted and can_close():
            modal.close()
    modal.on("keydown", escape, js_handler=f"""event => {{
        if (event.isComposing || event.defaultPrevented) return;
        if (event.key === 'Escape') {{ event.preventDefault(); event.stopPropagation(); emit(); return; }}
        if (event.key !== 'Tab') return;
        const node = document.getElementById('c{modal.id}');
        if (!node) return;
        const items = Array.from(node.querySelectorAll('button,input,select,textarea,a[href],[tabindex]'))
          .filter(e => !e.matches(':disabled') && e.getAttribute('aria-disabled') !== 'true'
            && e.tabIndex >= 0 && e.getClientRects().length);
        const first = items[0], last = items.at(-1);
        if (!first) {{event.preventDefault(); return;}}
        if (event.shiftKey && (document.activeElement === first || !items.includes(document.activeElement))) {{event.preventDefault(); last.focus();}}
        else if (!event.shiftKey && (document.activeElement === last || !items.includes(document.activeElement))) {{event.preventDefault(); first.focus();}}
    }}""")


@contextmanager
def dialog(
    *,
    title: str,
    description: str,
    consequence: str | None = None,
    persistent: bool = False,
    test_id: str | None = None,
    presentation: DialogPresentation = "modal",
) -> Iterator[object]:
    """Create an accessible, explicitly presented dialog shell.

    Mobile placement follows the presentation instead of globally converting
    every dialog into a bottom sheet.  Lightweight choices may opt into
    ``sheet``; destructive confirmations use ``alert``; non-interactive work
    in progress uses the persistent ``status`` presentation.
    """

    if presentation not in {"modal", "sheet", "alert", "status"}:
        raise ValueError(f"Unknown dialog presentation: {presentation}")
    if presentation == "status":
        persistent = True
    identifier = next(_FIELD_SEQUENCE)
    title_id = f"sy-dialog-title-{identifier}"
    description_id = f"sy-dialog-description-{identifier}"
    role = "alertdialog" if presentation == "alert" else "dialog"
    props = (
        f'role={role} aria-modal=true aria-labelledby="{attr(title_id)}" '
        f'aria-describedby="{attr(description_id)}"'
    )
    if persistent:
        props += " persistent"
    if presentation == "sheet":
        props += " position=bottom"
    if test_id:
        props += f" data-testid={test_id}"
    with ui.dialog().props(props.strip()) as element, ui.card().classes(
        f"sy-dialog sy-dialog--{presentation} w-full max-w-lg p-6"
    ):
        element._sy_dialog_title = ui.label(title).classes("sy-dialog-title").props(
            f'id="{attr(title_id)}" role=heading aria-level=2'
        )
        element._sy_dialog_description = ui.label(description).classes("sy-dialog-description").props(
            f'id="{attr(description_id)}"'
        )
        if consequence:
            with ui.element("aside").classes("sy-dialog-consequence").props("role=note"):
                ui.icon("info").props("aria-hidden=true")
                ui.label(consequence)
        with ui.element("div").classes("sy-dialog-content w-full"):
            yield element


@contextmanager
def native_dialog(
    *,
    title: str,
    description: str,
    test_id: str | None = None,
    presentation: DialogPresentation = "modal",
) -> Iterator[object]:
    """Create a browser-native modal whose subtree never enters a portal.

    Native ``<dialog>`` supplies modal focus containment, Escape handling and
    inert background semantics. It is used for large runtime-created sheets
    whose binary previews would otherwise be remounted through Quasar's portal
    on every open/close cycle.
    """

    if presentation not in {"modal", "sheet", "alert"}:
        raise ValueError(f"Unknown native dialog presentation: {presentation}")
    title_id = f"sy-native-dialog-title-{next(_FIELD_SEQUENCE)}"
    props = f'role=dialog aria-modal=true aria-labelledby="{attr(title_id)}"'
    if presentation == "alert":
        props = props.replace("role=dialog", "role=alertdialog")
    if test_id:
        props += f" data-testid={test_id}"
    with ui.element("dialog").classes(
        f"sy-native-dialog sy-native-dialog--{presentation}"
    ).props(props) as element:
        with ui.card().classes(
            f"sy-dialog sy-dialog--{presentation} w-full max-w-lg p-6"
        ):
            ui.label(title).classes("sy-dialog-title").props(
                f'id="{attr(title_id)}" role=heading aria-level=2'
            )
            if description:
                ui.label(description).classes("sy-dialog-description")
            with ui.element("div").classes("sy-dialog-content w-full"):
                yield element


def empty_state(
    *,
    title: str,
    body: str,
    icon: str,
    action_text: str | None = None,
    on_action: Callable[..., object] | None = None,
    action_variant: ActionVariant = "secondary",
    action_test_id: str | None = None,
    illustrated: bool = False,
    test_id: str | None = None,
) -> None:
    """Render an empty result with one clear, safe next step."""

    variant = " sy-empty-state--illustrated" if illustrated else ""
    props = f'role=status aria-live=polite aria-label="{attr(title)}"'
    if test_id:
        props += f" data-testid={test_id}"
    with ui.element("section").classes(f"sy-empty-state{variant} w-full").props(props):
        ui.icon(icon).classes("sy-empty-state-icon").props("aria-hidden=true")
        with ui.column().classes("items-center gap-1 max-w-lg"):
            ui.label(title).classes("sy-empty-state-title")
            ui.label(body).classes("sy-empty-state-copy")
        if action_text and on_action:
            action(
                action_text,
                icon="arrow_forward",
                on_click=on_action,
                variant=action_variant,
                test_id=action_test_id,
                classes="mt-2",
            )


def restricted_state(
    *,
    title: str,
    body: str,
    action_text: str | None = None,
    on_action: Callable[..., object] | None = None,
    test_id: str | None = None,
) -> None:
    """Explain an unavailable capability without pretending it is broken."""

    with ui.element("section").classes("sy-restricted-state w-full").props(
        f'role=status aria-live=polite aria-label="{attr(title)}"'
        + (f" data-testid={test_id}" if test_id else "")
    ):
        status(t("restricted"), "attention")
        ui.label(title).classes("sy-restricted-state-title")
        ui.label(body).classes("sy-restricted-state-copy")
        if action_text and on_action:
            action(action_text, icon="arrow_forward", on_click=on_action, variant="secondary")


def progress_state(
    *,
    title: str,
    status_text: str,
    value: float | None = None,
    test_id: str | None = None,
) -> None:
    """Render honest progress; indeterminate work never invents a percentage."""

    props = "role=status aria-live=polite aria-busy=true"
    if test_id:
        props += f" data-testid={test_id}"
    with ui.element("section").classes("sy-progress-state w-full").props(props):
        with ui.row().classes("items-center gap-3 no-wrap"):
            ui.spinner(size="sm", color="primary")
            with ui.column().classes("gap-0 min-w-0"):
                ui.label(title).classes("sy-progress-state-title")
                ui.label(status_text).classes("sy-progress-state-copy")
        if value is None:
            ui.linear_progress(show_value=False).props(
                f'indeterminate color=primary aria-label="{attr(status_text)}"'
            ).classes("w-full")
        else:
            bounded_value = max(0.0, min(1.0, value))
            ui.linear_progress(value=bounded_value, show_value=False, color="primary").props(
                f'aria-label="{attr(status_text)}" aria-valuemin=0 aria-valuemax=100 '
                f"aria-valuenow={round(bounded_value * 100)}"
            ).classes("w-full")


_FOCUS_TABLE_SORT = """event => {
    const button = event.target;
    const surface = event.currentTarget;
    if (!button.matches('button[data-sy-table-sort]:focus-visible') || surface.scrollWidth <= surface.clientWidth) return;
    const fixed = button.closest('tr').cells[0];
    if (fixed.contains(button)) return;
    const rect = button.getBoundingClientRect();
    const left = fixed.getBoundingClientRect().right;
    const right = surface.getBoundingClientRect().left + surface.clientLeft + surface.clientWidth;
    if (rect.left < left) surface.scrollLeft += Math.floor(rect.left - left);
    else if (rect.right > right) surface.scrollLeft += Math.ceil(rect.right - right);
}"""


_SORT_TABLE = """event => {
    const reset = event.type === 'sy-reset-table-sort';
    const button = event.target.closest('button[data-sy-table-sort]');
    if (!reset && !button) return;
    const table = event.currentTarget.querySelector('table');
    const header = button?.closest('th');
    const state = header?.getAttribute('aria-sort');
    const direction = reset || state === 'descending' ? null : state === 'ascending' ? 'descending' : 'ascending';
    table.querySelector('[aria-sort]')?.removeAttribute('aria-sort');
    if (direction) header.setAttribute('aria-sort', direction);

    const body = table.tBodies[0];
    const column = header?.cellIndex;
    const collator = new Intl.Collator(header?.dataset.syTableLocale || document.documentElement.lang || undefined,
        {numeric: true, sensitivity: 'base'});
    const rows = Array.from(body.rows);
    rows.sort((a, b) => {
        const original = Number(a.dataset.syTableOrder) - Number(b.dataset.syTableOrder);
        if (!direction) return original;
        const left = a.cells[column].dataset.syTableValue;
        const right = b.cells[column].dataset.syTableValue;
        if (!left || !right) return left === right ? original : left ? -1 : 1;
        const compared = header.hasAttribute('data-sy-table-numeric') ? Number(left) - Number(right) : collator.compare(left, right);
        return (direction === 'ascending' ? compared : -compared) || original;
    });
    body.append(...rows);
}"""


def responsive_table(
    *,
    rows: list[dict[str, object]],
    columns: list[dict[str, str]],
    label: str,
    classes: str = "",
    test_id: str | None = None,
) -> None:
    """Render one table with a focusable scroll area for narrow layouts."""

    def column_class(column):
        return ' class="sy-table-number"' if column.get("align") == "right" else ""

    sortable = any("sort_by" in column for column in columns)

    def render_header(column):
        label = text(column["label"])
        attrs = column_class(column)
        if "sort_by" in column:
            hint = attr(column.get("sort_hint") or t("directory_preview_sort_order"))
            label = (f'<button type="button" class="sy-table-sort" data-sy-table-sort title="{hint}">'
                     f'{label}<span class="sy-table-sort-icon" aria-hidden="true"></span></button>')
            attrs += f' data-sy-table-field="{attr(column["field"])}"'
            if column.get("sort_type") == "number":
                attrs += " data-sy-table-numeric"
            if locale := column.get("sort_locale"):
                attrs += f' data-sy-table-locale="{attr(locale)}"'
        return f'<th scope="col"{attrs}>{label}</th>'

    def render_row(row, order):
        cells = []
        for index, column in enumerate(columns):
            value = text(row.get(column["field"], ""))
            sort_key = column.get("sort_by")
            sort_attr = f' data-sy-table-value="{attr(row.get(sort_key, ""))}"' if sort_key else ""
            if index == 0:
                cells.append(f'<th scope="row"{sort_attr}>{value}</th>')
            else:
                cells.append(f'<td{column_class(column)}{sort_attr}>{value}</td>')
        order_attr = f' data-sy-table-order="{order}"' if sortable else ""
        return f"<tr{order_attr}>" + "".join(cells) + "</tr>"

    headers = "".join(render_header(column) for column in columns)
    body = "".join(render_row(row, index) for index, row in enumerate(rows))
    props = f'role="region" aria-label="{attr(label)}" tabindex="0"'
    if test_id:
        props += f' data-testid="{attr(test_id)}"'
    surface = ui.html(f'<table><thead><tr>{headers}</tr></thead><tbody>{body}</tbody></table>').classes(
        f"sy-table sy-responsive-table w-full {classes}".strip()
    ).props(props)
    if sortable:
        surface.on("focusin", js_handler=_FOCUS_TABLE_SORT)
        surface.on("click", js_handler=_SORT_TABLE)
        surface.on("sy-reset-table-sort", js_handler=_SORT_TABLE)


def workflow_step(
    *,
    number: int,
    title: str,
    detail: str,
    state: WorkflowState,
    state_text: str,
    icon: str,
    action_text: str | None = None,
    on_action: Callable[..., object] | None = None,
) -> None:
    """Render one ordered stage with explicit state and optional action."""

    with ui.element("li").classes(f"sy-flow-step sy-flow-step--{state}").props(
        f"data-sy-motion-item data-sy-motion-state={state}"
    ):
        with ui.row().classes("w-full items-start justify-between gap-3"):
            ui.label(f"{number:02d}").classes("sy-flow-index")
            ui.icon(icon).classes("sy-flow-symbol").props("aria-hidden=true")
            status(state_text, {"active": "action", "done": "stable"}.get(state, "neutral"))
        ui.label(title).classes("sy-flow-title mt-5")
        ui.label(detail).classes("sy-flow-copy mt-2")
        if action_text and on_action:
            action(
                action_text,
                icon="arrow_forward",
                on_click=on_action,
                variant="primary" if state == "active" else "secondary",
                classes="sy-flow-action mt-5",
            )
        elif state == "pending":
            ui.label(t("flow_unavailable")).classes("sy-flow-disabled mt-5")


def editorial_heading(
    *,
    title: str,
    copy: str,
    kicker: str | None = None,
    anchor_id: str | None = None,
) -> None:
    """Render the shared editorial heading used by story and evidence pages."""

    with ui.column().classes("sy-architecture-section-heading gap-1"):
        if kicker:
            ui.label(kicker).classes("sy-architecture-section-kicker")
        title_element = ui.html(text(title), tag="h2").classes("sy-architecture-section-title")
        if anchor_id:
            title_element.props(f'id="{attr(anchor_id)}"')
        ui.label(copy).classes("sy-architecture-section-copy")


def page_toc(items: Sequence[ReferenceItem]) -> None:
    """Public alias for the shared page-local contents navigation."""

    render_page_toc(items)


def reference_pager(
    *,
    previous: ReferenceDestination | None = None,
    next_: ReferenceDestination | None = None,
) -> None:
    """Public alias for explicit reference-page reading continuity."""

    render_reference_pager(previous=previous, next_=next_)


def list_upload_button(uploader, *, choose: str, cancel: str, test_id: str) -> None:
    """Keep one upload target on both the registration and duty directory pages."""
    uploader.classes("sy-list-picker")
    uploader.add_slot('header', f'''
        <q-btn v-if="props.canAddFiles" flat no-caps class="w-full" icon="upload_file"
               label="{attr(choose)}" data-testid="{attr(test_id)}" @click="props.pickFiles" />
        <q-btn v-else flat no-caps class="w-full" icon="close" :loading="!props.isUploading"
               label="{attr(cancel)}" @click="props.abort" />
        <q-uploader-add-trigger v-if="props.canAddFiles" hidden />
    ''')


def code_sample(
    *,
    code: str,
    label: str,
    language: str = "text",
    test_id: str | None = None,
) -> None:
    """Render a read-only command/code sample with accessible copy feedback."""

    props = f'aria-label="{attr(label)}"'
    if test_id:
        props += f" data-testid={test_id}"
    payload = json.dumps(code)
    with ui.element("figure").classes("sy-code-sample w-full").props(props):
        with ui.row().classes("sy-code-sample-header w-full items-center justify-between gap-3"):
            ui.label(label).classes("sy-code-sample-label")
            copy_button = action(
                t("copy"),
                icon="content_copy",
                variant="quiet",
                test_id=f"{test_id}-copy" if test_id else None,
            )
        ui.html(
            f'<pre><code class="language-{attr(language)}">{text(code)}</code></pre>'
        ).classes("sy-code-sample-body")

        async def copy_to_clipboard() -> None:
            script = f"""
                (async () => {{
                    const value = {payload};
                    try {{
                        if (!navigator.clipboard?.writeText) throw new Error('clipboard-unavailable');
                        await navigator.clipboard.writeText(value);
                        return 'copied';
                    }} catch (_error) {{
                        window.prompt({json.dumps(t('copy_failed_manual'))}, value);
                        return 'manual';
                    }}
                }})()
            """
            try:
                result = await ui.run_javascript(script, timeout=5.0)
            except Exception:
                ui.notify(t("copy_failed_manual"), type="warning", timeout=5_000)
                return
            if result == "copied":
                copy_button.props("data-sy-feedback=success")
                ui.notify(t("copied"), type="positive", timeout=2_000)
            else:
                copy_button.props("data-sy-feedback=manual")
                ui.notify(t("copy_manual_prompt"), type="warning", timeout=5_000)

        copy_button.on("click", copy_to_clipboard)


__all__ = (
    "ActionVariant",
    "MotionPatternName",
    "StatusTone",
    "WorkflowState",
    "action",
    "code_sample",
    "dialog",
    "editorial_heading",
    "empty_state",
    "field",
    "motion_pattern",
    "native_dialog",
    "page_toc",
    "progress_state",
    "reference_pager",
    "responsive_table",
    "restricted_state",
    "status",
    "workflow_step",
)
