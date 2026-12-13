"""Shared product-brand primitives.

The Service Weave mark identifies the software product. The official school
crest keeps its separate role in school attribution and formal documents.
"""

from __future__ import annotations

from nicegui import ui

from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.product_identity import PRODUCT_IDENTITY


_SERVICE_WEAVE_MARKS = (
    (
        "light",
        PRODUCT_IDENTITY.product_asset(
            PRODUCT_IDENTITY.delivery["navigationLightVariant"]
        ).public_url,
    ),
    (
        "dark",
        PRODUCT_IDENTITY.product_asset(
            PRODUCT_IDENTITY.delivery["navigationDarkVariant"]
        ).public_url,
    ),
)


def render_service_weave_mark(*, context: str = "navigation", test_id: str | None = None) -> None:
    """Render one semantic mark whose paired artwork follows the active theme."""

    if context not in {"navigation", "display"}:
        raise ValueError(f"Unsupported Service Weave mark context: {context}")
    test_attribute = f" data-testid={test_id}" if test_id else ""
    accessible_name = PRODUCT_IDENTITY.accessible_name(
        "productMark", current_locale()
    )
    marks = dict(_SERVICE_WEAVE_MARKS)
    if not marks.get("light") or not marks.get("dark"):
        raise RuntimeError("Missing public URL for product mark")
    ui.element("span").classes(f"sy-product-mark sy-product-mark--{context} sy-product-mark-current").props(
        f'role=img aria-label="{attr(accessible_name)}"{test_attribute}'
    ).style(f'--sy-mark-light:url("{marks["light"]}");--sy-mark-dark:url("{marks["dark"]}")')


__all__ = ("PRODUCT_IDENTITY", "render_service_weave_mark")
