"""Deterministic in-memory PNG exports for roster distribution.

The renderer consumes the same atomic workflow snapshot and canonical
presentation model as the local PDF export.  It never writes a temporary file
or embeds roster data as PNG metadata.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from datetime import date
from functools import lru_cache
from io import BytesIO
from math import ceil, hypot
from pathlib import Path
from threading import BoundedSemaphore
from typing import TYPE_CHECKING, Literal

from PIL import Image, ImageDraw, ImageFont, ImageOps

from nicegui_app.config import DISPLAY_PRINT_CREST_PATH, PROJECT_ROOT
from nicegui_app.services.roster_document import RenderableRoster
from nicegui_app.services.dated_document import capture_current_dated_document
from roster_core.publication import PublicationId
from nicegui_app.services.export_appearance import ExportAppearance
from roster_policy.configurable import BusinessId, TimeWindow
from nicegui_app.services.roster_presentation import (
    RosterCellState,
    RosterScheduleCell,
    RosterSchedulePresentation,
)
from roster_policy import DutyPost

if TYPE_CHECKING:
    from nicegui_app.services.roster_workflow import RosterWorkflow


ExportLanguage = Literal["zh", "en"]
RosterPngKind = Literal["avatar", "whatsapp", "cp_detail", "custom_detail"]

PNG_MEDIA_TYPE = "image/png"
MAX_PNG_BYTES = 5 * 1024 * 1024
SERVICE_TIME_TEXT = "15:40–17:00"

_PNG_RENDER_SLOTS = BoundedSemaphore(2)
_PRACTICE_RENDER_SLOTS = BoundedSemaphore(1)

_TEAL = "#147E76"
_TEAL_DEEP = "#0C625C"
_GOLD = "#D3A930"
_GRID = "#B7C9CF"
_INK = "#17333A"
_MUTED = "#5E7377"
_CLOSED = "#EEF3F4"
_DAY_CLOSED = "#E4E8EC"
_DAY_CLOSED_HEADER = "#596674"
_CANVAS = "#FBFDFC"
_VACANT = "#8F1D14"

_ROW_BACKGROUNDS = {
    BusinessId.ASSIST_IN_CHARGE: "#FFF9E7",
    BusinessId.STUDY_ROOM: "#EEF9F2",
    BusinessId.HOMEWORK_COMPLETION: "#FFF3F3",
    BusinessId.FORM_1_STUDY_GROUP: "#FFF8ED",
    DutyPost.ASSIST_IN_CHARGE: "#FFF9E7",
    DutyPost.ROOM_302: "#EEF9F2",
    DutyPost.ROOM_303: "#FFF3F3",
    DutyPost.ROOM_202: "#FFF8ED",
}

_MONTHS = (
    "JAN",
    "FEB",
    "MAR",
    "APR",
    "MAY",
    "JUN",
    "JUL",
    "AUG",
    "SEP",
    "OCT",
    "NOV",
    "DEC",
)


@dataclass(frozen=True, slots=True)
class RosterPngFile:
    """One bounded PNG payload ready for the existing download bridge."""

    filename: str
    media_type: str
    content: bytes
    width: int
    height: int
    kind: RosterPngKind


@dataclass(frozen=True, slots=True)
class RosterPngBundle:
    """Avatar and message-friendly exports from one roster snapshot."""

    avatar: RosterPngFile
    whatsapp: RosterPngFile
    roster_status: str
    roster_version: int


@dataclass(frozen=True, slots=True)
class RosterJpegFile:
    filename: str
    media_type: str
    content: bytes
    width: int
    height: int
    kind: RosterPngKind


def roster_jpeg(png: RosterPngFile) -> RosterJpegFile:
    """Encode the existing bounded layout as a metadata-free, opaque JPEG."""
    if (type(png) is not RosterPngFile or png.media_type!='image/png'
            or not png.filename.endswith('.png') or not 0<len(png.content)<=MAX_PNG_BYTES):
        raise ValueError('A bounded rendered roster PNG is required.')
    with _claim_png_render_slot(practice=False):
        with Image.open(BytesIO(png.content)) as image:
            if image.format!='PNG' or image.size!=(png.width,png.height) or max(image.size)>8192 or image.width*image.height>16_000_000:
                raise ValueError('The rendered image dimensions are invalid.')
            rgba=image.convert('RGBA')
            matte=Image.new('RGB',image.size,'white');matte.paste(rgba,mask=rgba.getchannel('A'))
            output=BytesIO();matte.save(output,format='JPEG',quality=92,subsampling=0,optimize=True)
    content=output.getvalue()
    if len(content)>MAX_PNG_BYTES:raise ValueError('Roster JPEG exceeds the image capacity.')
    return RosterJpegFile(png.filename[:-4]+'.jpg','image/jpeg',content,png.width,png.height,png.kind)


class RosterPngCapacityError(RuntimeError):
    """Raised immediately when the bounded in-memory renderer is occupied."""


@dataclass(frozen=True, slots=True)
class _Layout:
    width: int
    height: int
    kind: RosterPngKind
    crest_box: tuple[int, int, int, int]
    title_box: tuple[int, int, int, int]
    week_box: tuple[int, int, int, int]
    status_box: tuple[int, int, int, int]
    grid_box: tuple[int, int, int, int]
    first_column_width: int
    header_height: int
    footer_box: tuple[int, int, int, int] | None
    title_size: int
    day_size: int
    post_size: int
    time_size: int
    name_size: int
    state_size: int
    line_width: int


_AVATAR_LAYOUT = _Layout(
    width=1024,
    height=1024,
    kind="avatar",
    crest_box=(474, 58, 550, 134),
    title_box=(162, 142, 862, 194),
    week_box=(185, 199, 839, 232),
    status_box=(185, 237, 839, 271),
    # Every grid corner remains inside the circular crop used by WhatsApp.
    grid_box=(160, 290, 864, 842),
    first_column_width=200,
    header_height=64,
    footer_box=(220, 875, 804, 905),
    title_size=28,
    day_size=16,
    post_size=13,
    time_size=12,
    name_size=17,
    state_size=14,
    line_width=2,
)

_WHATSAPP_LAYOUT = _Layout(
    width=1600,
    height=2000,
    kind="whatsapp",
    crest_box=(720, 65, 880, 225),
    title_box=(100, 235, 1500, 315),
    week_box=(160, 325, 1440, 375),
    status_box=(160, 382, 1440, 435),
    grid_box=(70, 470, 1530, 1680),
    first_column_width=380,
    header_height=150,
    footer_box=(100, 1780, 1500, 1855),
    title_size=50,
    day_size=28,
    post_size=24,
    time_size=22,
    name_size=34,
    state_size=28,
    line_width=3,
)


def build_roster_png_bundle(
    workflow: "RosterWorkflow",
    roster_week_id: str | PublicationId,
    *,
    language: ExportLanguage = "zh",
    practice: bool = False,
    appearance: ExportAppearance | None = None,
    show_crest: bool | None = None,
    show_footer_note: bool | None = None,
) -> RosterPngBundle:
    """Convenience entrypoint: capture once, then render the immutable document."""

    return render_roster_png_bundle(
        capture_current_dated_document(workflow, roster_week_id), language=language, practice=practice, appearance=appearance,
        show_crest=show_crest, show_footer_note=show_footer_note,
    )


def _validate_weekly_png(document, language, appearance):
    if document.presentation.mode != "weekly":
        raise ValueError("CP Test Revision and Custom require explicit paginated detail images.")
    if language not in {"zh", "en"}:
        raise ValueError("Roster image language must be 'zh' or 'en'.")
    if appearance is not None and not isinstance(appearance, ExportAppearance):
        raise ValueError("Use a validated shared export appearance.")


def _render_weekly_png_file(presentation, *, layout, language, practice, appearance,
                            show_crest, show_footer_note):
    # The caller owns the single render claim. Lower renderer priority is unchanged.
    language = "en"
    content = _render_schedule_png(presentation, language=language, practice=practice,
        layout=layout, appearance=appearance, show_crest=show_crest, show_footer_note=show_footer_note)
    width, height = _png_dimensions(content)
    prefix = "PRACTICE_" if practice else ""
    language_code = "ZH" if language == "zh" else "EN"
    stem = f"{prefix}SYSS_Roster_{presentation.week_start:%Y%m%d}_v{presentation.version}"
    label = "Avatar" if layout.kind == "avatar" else "WhatsApp"
    return RosterPngFile(filename=f"{stem}_{label}_{language_code}.png", media_type=PNG_MEDIA_TYPE,
        content=content, width=width, height=height, kind=layout.kind)


def render_roster_png_file(
    document: RenderableRoster, *, variant: Literal["avatar", "whatsapp"],
    language: ExportLanguage = "zh", practice: bool = False,
    appearance: ExportAppearance | None = None, show_crest: bool | None = None,
    show_footer_note: bool | None = None,
) -> RosterPngFile:
    """Render only the selected weekly layout with one bounded resource claim."""
    _validate_weekly_png(document, language, appearance)
    if variant not in {"avatar", "whatsapp"}:
        raise ValueError("Choose avatar or whatsapp.")
    from nicegui_app.services.dated_document import DatedRosterDocument
    if isinstance(document, DatedRosterDocument) and appearance is None and not practice:
        return _profile_weekly_png(document, variant, show_crest=show_crest is True, show_footer_note=show_footer_note is True)
    from nicegui_app.services.roster_export_rendering import requires_shared_projection
    if requires_shared_projection(document.presentation, appearance=appearance,
            show_crest=show_crest, show_footer_note=show_footer_note):
        return _context_weekly_png(document, variant, appearance=appearance, practice=practice,
            show_crest=show_crest is True, show_footer_note=show_footer_note is True)
    with _claim_png_render_slot(practice=practice):
        layouts = _layouts_for_rows(len(document.presentation.rows))
        return _render_weekly_png_file(document.presentation,
            layout=layouts[0 if variant == "avatar" else 1], language=language,
            practice=practice, appearance=appearance, show_crest=True if show_crest is None else show_crest,
            show_footer_note=True if show_footer_note is None else show_footer_note)


def render_roster_png_bundle(
    document: RenderableRoster, *, language: ExportLanguage = "zh", practice: bool = False,
    appearance: ExportAppearance | None = None, show_crest: bool | None = None,
    show_footer_note: bool | None = None,
) -> RosterPngBundle:
    """Build avatar, then WhatsApp, under one claim from the same document."""
    _validate_weekly_png(document, language, appearance)
    from nicegui_app.services.dated_document import DatedRosterDocument
    if isinstance(document, DatedRosterDocument) and appearance is None and not practice:
        return RosterPngBundle(_profile_weekly_png(document, 'avatar', show_crest=show_crest is True, show_footer_note=show_footer_note is True),
            _profile_weekly_png(document, 'whatsapp', show_crest=show_crest is True, show_footer_note=show_footer_note is True),
            document.presentation.status, document.presentation.version)
    from nicegui_app.services.roster_export_rendering import requires_shared_projection
    if requires_shared_projection(document.presentation, appearance=appearance,
            show_crest=show_crest, show_footer_note=show_footer_note):
        return RosterPngBundle(
            _context_weekly_png(document, 'avatar', appearance=appearance, practice=practice,
                show_crest=show_crest is True, show_footer_note=show_footer_note is True),
            _context_weekly_png(document, 'whatsapp', appearance=appearance, practice=practice,
                show_crest=show_crest is True, show_footer_note=show_footer_note is True),
            document.presentation.status, document.presentation.version)
    with _claim_png_render_slot(practice=practice):
        avatar_layout, message_layout = _layouts_for_rows(len(document.presentation.rows))
        options = dict(language=language, practice=practice, appearance=appearance,
            show_crest=True if show_crest is None else show_crest,
            show_footer_note=True if show_footer_note is None else show_footer_note)
        avatar = _render_weekly_png_file(document.presentation, layout=avatar_layout, **options)
        whatsapp = _render_weekly_png_file(document.presentation, layout=message_layout, **options)
    return RosterPngBundle(avatar=avatar, whatsapp=whatsapp,
        roster_status=document.presentation.status, roster_version=document.presentation.version)


def _context_weekly_png(document, variant, *, appearance, practice, show_crest=False, show_footer_note=False):
    from nicegui_app.services.roster_export_rendering import render_context_file
    name, _, content = render_context_file(document, format='png', variant=variant,
        appearance=appearance, practice=practice, show_crest=show_crest, show_footer_note=show_footer_note)
    width, height = _png_dimensions(content)
    if len(content) > MAX_PNG_BYTES:
        raise ValueError('Roster image exceeds the 5 MiB delivery limit.')
    return RosterPngFile(name, PNG_MEDIA_TYPE, content, width, height, variant)


def _profile_weekly_png(document, variant, *, show_crest=False, show_footer_note=False):
    from nicegui_app.services.weekly_output import render_profile_file
    _, _, content = render_profile_file(document, format='png', variant=variant,
        show_crest=show_crest, show_footer_note=show_footer_note)
    presentation = document.presentation
    label = 'Avatar' if variant == 'avatar' else 'WhatsApp'
    name = f'SYSS_Roster_{presentation.week_start:%Y%m%d}_v{presentation.version}_{label}_EN.png'
    width, height = _png_dimensions(content)
    return RosterPngFile(name, PNG_MEDIA_TYPE, content, width, height, variant)


def render_cp_png_page(
    document: RenderableRoster, *, page: int = 1, language: ExportLanguage = "zh",
    practice: bool = False, appearance: ExportAppearance | None = None,
    show_crest: bool | None = None, show_footer_note: bool = False,
) -> RosterPngFile:
    """Compatibility entry point restricted to CP documents."""
    if document.presentation.mode != "cp":
        raise ValueError("Choose a CP document.")
    return render_calendar_png_page(document, page=page, language=language, practice=practice,
        appearance=appearance, show_crest=show_crest, show_footer_note=show_footer_note)


def render_calendar_png_page(
    document: RenderableRoster, *, page: int = 1, limit: int = 10, language: ExportLanguage = "zh",
    practice: bool = False, appearance: ExportAppearance | None = None,
    show_crest: bool | None = None, show_footer_note: bool = False,
) -> RosterPngFile:
    """One CP/custom date page, without retaining every bitmap in memory."""
    if document.presentation.mode not in {"cp", "custom"} or language not in {"zh", "en"}:
        raise ValueError("Choose a CP/custom document and a supported output language.")
    language = "en"
    sections = document.presentation.date_pages(limit)
    if type(page) is not int or not 1 <= page <= len(sections):
        raise ValueError("Select an existing image page.")
    from nicegui_app.services.dated_document import DatedRosterDocument
    if isinstance(document, DatedRosterDocument) and appearance is None and not practice:
        from nicegui_app.services.roster_export_profile import built_in_profile
        from nicegui_app.services.weekly_output import render_profile_file
        # This compatibility entrypoint's caller already paginates by limit.
        profile = replace(built_in_profile(), dates_per_page=limit)
        _, _, content = render_profile_file(document, profile=profile, format='png', page=page, limit=limit,
            show_crest=show_crest is True, show_footer_note=show_footer_note)
        presentation = document.presentation
        suffix = f'_d{limit:02d}' if limit != 10 else ''
        name = f'SYSS_{presentation.mode.upper()}_{presentation.week_start:%Y%m%d}_v{presentation.version}_p{page:02d}{suffix}_EN.png'
        width, height = _png_dimensions(content)
        return RosterPngFile(name, PNG_MEDIA_TYPE, content, width, height, 'custom_detail' if presentation.mode == 'custom' else 'cp_detail')
    from nicegui_app.services.roster_export_rendering import requires_shared_projection, render_context_file
    if requires_shared_projection(document.presentation, appearance=appearance,
            show_crest=show_crest, show_footer_note=show_footer_note):
        name, _, content = render_context_file(document, format='png', appearance=appearance,
            practice=practice, page=page, limit=limit, show_crest=show_crest is True, show_footer_note=show_footer_note)
        width, height = _png_dimensions(content)
        if len(content) > MAX_PNG_BYTES:
            raise ValueError('Roster image exceeds the 5 MiB delivery limit.')
        return RosterPngFile(name, PNG_MEDIA_TYPE, content, width, height,
            'custom_detail' if document.presentation.mode == 'custom' else 'cp_detail')
    appearance = ExportAppearance() if appearance is None else appearance
    if not isinstance(appearance, ExportAppearance):
        raise ValueError("Use a validated shared export appearance.")
    section = sections[page - 1]
    _, base = _layouts_for_rows(len(section.rows))
    extra = max(0, len(section.days) - 5) * 230
    def centered(box):
        return (box[0] + extra // 2, box[1], box[2] + extra // 2, box[3]) if box else None
    kind = "custom_detail" if section.mode == "custom" else "cp_detail"
    layout = replace(base, kind=kind, width=base.width + extra,
        crest_box=centered(base.crest_box), title_box=centered(base.title_box),
        week_box=centered(base.week_box), status_box=centered(base.status_box),
        footer_box=centered(base.footer_box), grid_box=(base.grid_box[0], base.grid_box[1], base.grid_box[2] + extra, base.grid_box[3]))
    with _claim_png_render_slot(practice=practice):
        content = _render_schedule_png(section, language=language, practice=practice, layout=layout,
            appearance=appearance, show_crest=True if show_crest is None else show_crest, show_footer_note=show_footer_note,
            page_label=f"{page}/{len(sections)}")
    prefix = "PRACTICE_" if practice else ""
    page_suffix = f"_d{limit:02d}" if limit != 10 else ""
    name = f"{prefix}SYSS_{section.mode.upper()}_{section.week_start:%Y%m%d}_v{section.version}_p{page:02d}{page_suffix}_{language.upper()}.png"
    width, height = _png_dimensions(content)
    return RosterPngFile(name, PNG_MEDIA_TYPE, content, width, height, kind)


def _png_dimensions(content: bytes) -> tuple[int, int]:
    # Read the encoded header, without decoding or retaining a second bitmap.
    with Image.open(BytesIO(content)) as image:
        return image.size


def _layouts_for_rows(count: int) -> tuple[_Layout, _Layout]:
    if not 1 <= count <= 20:
        raise ValueError("A roster image requires between one and twenty display seats.")
    scale = max(1, (count + 7) // 8)
    dimensions = {}
    for field in fields(_AVATAR_LAYOUT):
        value = getattr(_AVATAR_LAYOUT, field.name)
        dimensions[field.name] = (value * scale if type(value) is int else
                                  tuple(coordinate * scale for coordinate in value) if isinstance(value, tuple) else value)
    avatar = _Layout(**dimensions)
    base = _WHATSAPP_LAYOUT
    extra = max(0, count * 140 - (base.grid_box[3] - base.grid_box[1] - base.header_height))
    detail = replace(base, height=base.height + extra,
        grid_box=(*base.grid_box[:3], base.grid_box[3] + extra),
        footer_box=(base.footer_box[0], base.footer_box[1] + extra, base.footer_box[2], base.footer_box[3] + extra))
    return avatar, detail


@contextmanager
def _claim_png_render_slot(*, practice: bool) -> Iterator[None]:
    """Bound peak image memory and reject excess work without queueing the UI."""

    if not _PNG_RENDER_SLOTS.acquire(blocking=False):
        raise RosterPngCapacityError("Roster image renderer is currently at capacity.")
    practice_claimed = False
    try:
        if practice:
            practice_claimed = _PRACTICE_RENDER_SLOTS.acquire(blocking=False)
            if not practice_claimed:
                raise RosterPngCapacityError(
                    "Practice roster image renderer is currently at capacity."
                )
        yield
    finally:
        if practice_claimed:
            _PRACTICE_RENDER_SLOTS.release()
        _PNG_RENDER_SLOTS.release()


def _render_schedule_png(
    presentation: RosterSchedulePresentation,
    *,
    language: ExportLanguage,
    practice: bool,
    layout: _Layout,
    appearance: ExportAppearance | None = None,
    show_crest: bool = True,
    show_footer_note: bool = True,
    page_label: str = "",
) -> bytes:
    from nicegui_app.services.roster_excel_reference import date_range
    from nicegui_app.services.weekly_output import official_weekly
    language = "en"
    if official_weekly(presentation):
        return _render_reference_png(presentation, language=language, practice=practice, layout=layout, page_label=page_label, official=True)
    if appearance is not None and appearance.layout == "excel_v5":
        return _render_reference_png(presentation, language=language, practice=practice, layout=layout, page_label=page_label)
    image = Image.new("RGB", (layout.width, layout.height), appearance.background if appearance else _CANVAS)
    draw = ImageDraw.Draw(image)
    fonts = _font_paths()

    if show_crest:
        _draw_crest(image, layout.crest_box)
    _draw_fitted_text(
        draw,
        presentation.export_title,
        layout.title_box,
        fonts["semibold"],
        max_size=layout.title_size,
        min_size=max(16, layout.title_size - 12),
        fill=appearance.text if appearance else _TEAL_DEEP,
        max_lines=2,
    )
    _draw_fitted_text(
        draw,
        date_range(presentation.days) + (f" · {page_label}" if page_label and presentation.status == "published" else ""),
        layout.week_box,
        fonts["medium"],
        max_size=max(15, int(layout.title_size * 0.48)),
        min_size=11,
        fill=appearance.text if appearance else _MUTED,
        max_lines=1,
    )
    if presentation.status != "published":
        _draw_fitted_text(
            draw,
            _status_line(presentation.status, presentation.version, language) + (f" · {page_label}" if page_label else ""),
            layout.status_box,
            fonts["semibold"],
            max_size=max(15, int(layout.title_size * 0.48)),
            min_size=11,
            fill=appearance.text if appearance else _status_colour(presentation.status),
            max_lines=1,
        )
    _draw_grid(
        draw,
        presentation,
        language=language,
        layout=layout,
        fonts=fonts,
        appearance=appearance,
    )

    if show_footer_note and presentation.status != "published" and layout.footer_box is not None:
        _draw_fitted_text(
            draw,
            _footer(language),
            layout.footer_box,
            fonts["medium"],
            max_size=18 if layout.kind == "whatsapp" else 11,
            min_size=9,
            fill=appearance.text if appearance else _MUTED,
            max_lines=2,
        )
    if practice:
        image = _apply_practice_mark(image, fonts["semibold"], layout)
    return _encode_png(image)


def _draw_grid(
    draw: ImageDraw.ImageDraw,
    presentation: RosterSchedulePresentation,
    *,
    language: ExportLanguage,
    layout: _Layout,
    fonts: dict[str, Path],
    appearance: ExportAppearance | None = None,
) -> None:
    from nicegui_app.services.roster_excel_reference import location_label
    from nicegui_app.services.roster_presentation import DUTY_LOCATION_HEADING
    heading_color = appearance.heading_background if appearance else _TEAL
    post_color = appearance.heading_background if appearance else _TEAL_DEEP
    closed_heading = appearance.heading_background if appearance else _DAY_CLOSED_HEADER
    heading_text = appearance.heading_text if appearance else "white"
    grid_color = appearance.primary if appearance else _GRID
    accent_color = appearance.primary if appearance else _GOLD
    left, top, right, bottom = layout.grid_box
    first_right = left + layout.first_column_width
    day_width = (right - first_right) / len(presentation.days)
    row_height = (bottom - top - layout.header_height) / len(presentation.rows)
    x_edges = [left, first_right] + [
        round(first_right + index * day_width)
        for index in range(1, len(presentation.days) + 1)
    ]
    y_edges = [top, top + layout.header_height] + [
        round(top + layout.header_height + index * row_height)
        for index in range(1, len(presentation.rows) + 1)
    ]

    _fill_cell(draw, (x_edges[0], y_edges[0], x_edges[1], y_edges[1]), heading_color)
    _draw_fitted_text(
        draw,
        DUTY_LOCATION_HEADING,
        _inset((x_edges[0], y_edges[0], x_edges[1], y_edges[1]), 6),
        fonts["semibold"],
        max_size=layout.day_size,
        min_size=10,
        fill=heading_text,
        max_lines=2,
    )
    for column, day in enumerate(presentation.days, start=1):
        header_colour = closed_heading if day.state == "day_closed" else heading_color
        box = (x_edges[column], y_edges[0], x_edges[column + 1], y_edges[1])
        _fill_cell(draw, box, header_colour)
        _draw_fitted_text(
            draw,
            _day_heading(day.duty_date, day.label_zh, day.label_en, language),
            _inset(box, 5),
            fonts["semibold"],
            max_size=layout.day_size,
            min_size=9,
            fill=heading_text,
            max_lines=2,
        )

    for row_index, schedule_row in enumerate(presentation.rows, start=1):
        row_box = (x_edges[0], y_edges[row_index], x_edges[1], y_edges[row_index + 1])
        _fill_cell(draw, row_box, post_color)
        label_bottom = row_box[1] + round((row_box[3] - row_box[1]) * 0.70)
        _draw_fitted_text(
            draw,
            location_label(schedule_row.spec),
            _inset((row_box[0], row_box[1] + 3, row_box[2], label_bottom), 5),
            fonts["medium"],
            max_size=layout.post_size,
            min_size=8,
            fill=heading_text,
            max_lines=3,
        )
        _draw_fitted_text(
            draw,
            _service_time_text(schedule_row.spec.service_time),
            _inset((row_box[0], label_bottom - 2, row_box[2], row_box[3] - 2), 4),
            fonts["medium"],
            max_size=layout.time_size,
            min_size=8,
            fill=heading_text,
            max_lines=1,
        )

        for column, cell in enumerate(schedule_row.cells, start=1):
            box = (
                x_edges[column],
                y_edges[row_index],
                x_edges[column + 1],
                y_edges[row_index + 1],
            )
            background, foreground = _cell_colours(cell, schedule_row.spec.post)
            if appearance is not None:
                background = (appearance.row_color(schedule_row.spec.post) if cell.state in
                              (RosterCellState.ASSIGNED, RosterCellState.VACANT) else appearance.background)
                foreground = appearance.text
            _fill_cell(draw, box, background)
            if cell.state is RosterCellState.DAY_CLOSED:
                continue
            label = _cell_text(cell, language)
            content_box = _inset(box, 6 if layout.kind == "avatar" else 10)
            if cell.occupancy_exception or cell.assignment_exception:
                # A long English marker must not shrink the authoritative name.
                name, marker = label.split("\n", 1)
                split = round(content_box[1] + (content_box[3]-content_box[1]) * .65)
                _draw_fitted_text(draw, name, (*content_box[:3], split), fonts["regular"],
                    max_size=layout.name_size, min_size=8 if layout.kind == "avatar" else 13,
                    fill=foreground, max_lines=2)
                _draw_fitted_text(draw, marker, (content_box[0], split, content_box[2], content_box[3]), fonts["regular"],
                    max_size=max(8, round(layout.state_size*.7)), min_size=8,
                    fill=foreground, max_lines=2)
                continue
            weight = "semibold" if cell.state is RosterCellState.VACANT else "medium"
            if cell.state is RosterCellState.ASSIGNED:
                weight = "regular"
            _draw_fitted_text(
                draw,
                label,
                content_box,
                fonts[weight],
                max_size=(layout.name_size if cell.state is RosterCellState.ASSIGNED else layout.state_size),
                min_size=8 if layout.kind == "avatar" else 13,
                fill=foreground,
                max_lines=2,
            )

    for x in x_edges:
        draw.line((x, top, x, bottom), fill=grid_color, width=layout.line_width)
    for y in y_edges:
        draw.line((left, y, right, y), fill=grid_color, width=layout.line_width)
    draw.line(
        (left, y_edges[1], right, y_edges[1]),
        fill=accent_color,
        width=layout.line_width + 1,
    )
    draw.line(
        (x_edges[1], top, x_edges[1], bottom),
        fill=accent_color,
        width=layout.line_width + 1,
    )


def _render_reference_png(presentation, *, language, practice, layout, page_label, official=False):
    from nicegui_app.services.roster_excel_reference import reference_plan, BORDER, HEADER
    fonts = _font_paths()
    plan = reference_plan(presentation, language=language, practice=practice, fonts=fonts, page_label=page_label, official=official)
    if layout.kind == "avatar":
        # Keep the entire plan (including title/status) inside the circle. The
        # diagonal bound includes every rectangle and text run, not just the grid.
        # Retain the classic avatar's conservative horizontal safe width.
        scale = min((layout.grid_box[2] - layout.grid_box[0]) / plan.width,
                    layout.width * .94 / hypot(plan.width, plan.height))
        width, height = layout.width, layout.height
        left, top = (width - plan.width * scale) / 2, (height - plan.height * scale) / 2
    elif layout.kind == "whatsapp":
        # The group-share output is a full A4 landscape print canvas, not a
        # tight crop of the spreadsheet table. Reuse its exact drawing plan.
        width, height = layout.width, ceil(layout.width * 210 / 297)
        scale = min(width * .86 / plan.width, height * .84 / plan.height)
        left, top = (width - plan.width * scale) / 2, height * .09
    else:
        margin = layout.width * .035
        scale = min((layout.width - 2 * margin) / plan.width, (layout.height - 2 * margin) / plan.height)
        width = layout.width
        height = min(layout.height, ceil(plan.height * scale + 2 * margin))
        left, top = (width - plan.width * scale) / 2, margin
    with Image.new("RGB", (width, height), "white") as image:
        draw = ImageDraw.Draw(image)
        for box in plan.rectangles:
            coordinates = (left + box.x * scale, top + box.y * scale,
                left + (box.x + box.width) * scale, top + (box.y + box.height) * scale)
            draw.rectangle(coordinates, fill=box.color,
                outline=BORDER if box.bordered else None, width=max(1, round(.5 * scale)))
        for run in plan.text:
            draw.text((left + run.x * scale, top + run.baseline * scale), run.text,
                font=_font(fonts[run.weight], max(1, round(run.size * scale))), fill=run.color, anchor="ls")
        output = BytesIO()
        for line in plan.lines:
            draw.line((left+line.x1*scale,top+line.y1*scale,left+line.x2*scale,top+line.y2*scale),
                fill=line.color,width=max(1,round(.5*scale)))
        if layout.kind == "whatsapp":
            # Keep every duty/day cell distinct in the shared print image,
            # including blank closed days. Title and date remain merged bands.
            table_top = min(box.y for box in plan.rectangles if box.color == HEADER)
            for box in plan.rectangles:
                if box.y >= table_top:
                    draw.rectangle((left+box.x*scale,top+box.y*scale,
                        left+(box.x+box.width)*scale,top+(box.y+box.height)*scale),
                        outline=BORDER,width=max(1,round(.5*scale)))
        image.save(output, format="PNG", optimize=True)
    content = output.getvalue()
    if len(content) > MAX_PNG_BYTES:
        raise ValueError("Reference image exceeds the download size limit.")
    return content


def _draw_crest(image: Image.Image, box: tuple[int, int, int, int]) -> None:
    if not DISPLAY_PRINT_CREST_PATH.is_file():
        raise ValueError("Bundled display-print school crest is missing.")
    width = box[2] - box[0]
    height = box[3] - box[1]
    with Image.open(DISPLAY_PRINT_CREST_PATH) as source:
        crest = ImageOps.contain(source.convert("RGBA"), (width, height), Image.Resampling.LANCZOS)
    x = box[0] + (width - crest.width) // 2
    y = box[1] + (height - crest.height) // 2
    image.paste(crest, (x, y), crest)


def _draw_fitted_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    box: tuple[int, int, int, int],
    font_path: Path,
    *,
    max_size: int,
    min_size: int,
    fill: str,
    max_lines: int,
) -> None:
    value = str(text).strip()
    if not value:
        return
    available_width = max(1, box[2] - box[0])
    available_height = max(1, box[3] - box[1])
    for size in range(max_size, min_size - 1, -1):
        font = _font(font_path, size)
        lines = _wrap_text(draw, value, font, available_width, max_lines)
        if lines is None:
            continue
        rendered = "\n".join(lines)
        spacing = max(1, round(size * 0.18))
        bounds = draw.multiline_textbbox(
            (0, 0),
            rendered,
            font=font,
            spacing=spacing,
            align="center",
        )
        text_width = bounds[2] - bounds[0]
        text_height = bounds[3] - bounds[1]
        if text_width > available_width or text_height > available_height:
            continue
        x = box[0] + (available_width - text_width) / 2 - bounds[0]
        y = box[1] + (available_height - text_height) / 2 - bounds[1]
        draw.multiline_text(
            (round(x), round(y)),
            rendered,
            font=font,
            fill=fill,
            spacing=spacing,
            align="center",
        )
        return
    raise ValueError("Roster image text does not fit inside its assigned cell.")


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int,
) -> list[str] | None:
    lines: list[str] = []
    for paragraph in text.splitlines() or [text]:
        paragraph = paragraph.strip()
        if not paragraph:
            lines.append("")
            continue
        if _text_width(draw, paragraph, font) <= max_width:
            lines.append(paragraph)
            continue
        words = paragraph.split()
        if len(words) > 1:
            paragraph_lines = _wrap_words(draw, words, font, max_width)
        else:
            paragraph_lines = _wrap_characters(draw, paragraph, font, max_width)
        if paragraph_lines is None:
            return None
        lines.extend(paragraph_lines)
        if len(lines) > max_lines:
            return None
    return lines if len(lines) <= max_lines else None


def _wrap_words(
    draw: ImageDraw.ImageDraw,
    words: list[str],
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> list[str] | None:
    lines: list[str] = []
    current = ""
    for word in words:
        if _text_width(draw, word, font) > max_width:
            chunks = _wrap_characters(draw, word, font, max_width)
            if chunks is None:
                return None
            if current:
                lines.append(current)
                current = ""
            lines.extend(chunks[:-1])
            current = chunks[-1]
            continue
        candidate = f"{current} {word}".strip()
        if not current or _text_width(draw, candidate, font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _wrap_characters(
    draw: ImageDraw.ImageDraw,
    value: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> list[str] | None:
    lines: list[str] = []
    current = ""
    for character in value:
        candidate = f"{current}{character}"
        if _text_width(draw, candidate, font) <= max_width:
            current = candidate
            continue
        if not current:
            return None
        lines.append(current)
        current = character
    if current:
        lines.append(current)
    return lines


def _text_width(
    draw: ImageDraw.ImageDraw,
    value: str,
    font: ImageFont.FreeTypeFont,
) -> int:
    bounds = draw.textbbox((0, 0), value, font=font)
    return bounds[2] - bounds[0]


def _cell_text(cell: RosterScheduleCell, language: ExportLanguage) -> str:
    if cell.state is RosterCellState.ASSIGNED:
        prefect_name = str(cell.prefect_name or "").strip()
        if not prefect_name:
            raise ValueError("Assigned roster image cells require an authoritative name.")
        return prefect_name + (("\n行政例外" if language == "zh" else "\nAdmin exception") if cell.occupancy_exception or cell.assignment_exception else "")
    if cell.state is RosterCellState.VACANT:
        return "空缺" if language == "zh" else "Vacant"
    if cell.state is RosterCellState.ROOM_CLOSED:
        return "不開放" if language == "zh" else "Closed"
    if cell.state is RosterCellState.DAY_CLOSED:
        return "全天不開放" if language == "zh" else "Closed all day"
    return "本次不開放" if language == "zh" else "Unavailable"


def _cell_colours(cell: RosterScheduleCell, post: DutyPost) -> tuple[str, str]:
    if cell.state is RosterCellState.DAY_CLOSED:
        return _DAY_CLOSED, _MUTED
    if cell.state in {RosterCellState.ROOM_CLOSED, RosterCellState.UNAVAILABLE}:
        return _CLOSED, _MUTED
    if cell.state is RosterCellState.VACANT:
        return _ROW_BACKGROUNDS.get(post, _CANVAS), _VACANT
    return _ROW_BACKGROUNDS.get(post, _CANVAS), _INK


def _fill_cell(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    colour: str,
) -> None:
    draw.rectangle(box, fill=colour)


def _inset(
    box: tuple[int, int, int, int],
    amount: int,
) -> tuple[int, int, int, int]:
    return (
        box[0] + amount,
        box[1] + amount,
        box[2] - amount,
        box[3] - amount,
    )


def _title(language: ExportLanguage) -> str:
    return (
        "聖言中學導學風紀當值表"
        if language == "zh"
        else "Sing Yin Secondary School Study Prefect Duty Roster"
    )


def _week_range(week_start: date, language: ExportLanguage) -> str:
    week_end = week_start.fromordinal(week_start.toordinal() + 4)
    if language == "zh":
        end_year = f"{week_end.year}年" if week_end.year != week_start.year else ""
        return (
            f"{week_start.year}年{week_start.month}月{week_start.day}日"
            f"—{end_year}{week_end.month}月{week_end.day}日"
        )
    return (
        f"{week_start.day:02d} {_MONTHS[week_start.month - 1]} {week_start.year}"
        f" — {week_end.day:02d} {_MONTHS[week_end.month - 1]} {week_end.year}"
    )


def _status_line(status: str, version: int, language: ExportLanguage) -> str:
    if language == "zh":
        label = (
            "已發布"
            if status == "published"
            else "已撤回 · 不可派發"
            if status == "withdrawn"
            else "草稿 · 不可派發"
        )
        return f"{label} · v{version}"
    label = (
        "PUBLISHED"
        if status == "published"
        else "WITHDRAWN · DO NOT DISTRIBUTE"
        if status == "withdrawn"
        else "DRAFT · DO NOT DISTRIBUTE"
    )
    return f"{label} · v{version}"


def _status_colour(status: str) -> str:
    if status == "published":
        return _TEAL_DEEP
    if status == "withdrawn":
        return _VACANT
    return "#765B20"


def _day_heading(
    duty_date: date | None,
    label_zh: str,
    label_en: str,
    language: ExportLanguage,
) -> str:
    if duty_date is None:
        raise ValueError("Roster image days require calendar dates.")
    if language == "zh":
        return f"{label_zh}\n{duty_date.month}月{duty_date.day}日"
    return f"{label_en}\n{duty_date.day}/{duty_date.month}"


def _footer(language: ExportLanguage) -> str:
    return (
        "僅供獲批准的校內群組"
        if language == "zh"
        else "FOR APPROVED INTERNAL SCHOOL GROUPS ONLY"
    )


def _service_time_text(service_time: tuple[str, str]) -> str:
    # The configured service window is frozen in the publication snapshot.
    # The unified default is not a constraint on an explicitly changed policy.
    window = TimeWindow(*service_time)
    return f"{window.start}–{window.end}"


def _apply_practice_mark(
    image: Image.Image,
    font_path: Path,
    layout: _Layout,
) -> Image.Image:
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font_size = 76 if layout.kind == "avatar" else 132
    font = _font(font_path, font_size)
    text = "PRACTICE"
    bounds = draw.textbbox((0, 0), text, font=font, stroke_width=2)
    width = bounds[2] - bounds[0]
    height = bounds[3] - bounds[1]
    x = (layout.width - width) // 2 - bounds[0]
    y = (layout.grid_box[1] + layout.grid_box[3] - height) // 2 - bounds[1]
    draw.text(
        (x, y),
        text,
        font=font,
        fill=(139, 76, 0, 72),
        stroke_width=2,
        stroke_fill=(255, 255, 255, 90),
    )
    return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")


def _encode_png(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG", optimize=False, compress_level=9)
    content = output.getvalue()
    if len(content) > MAX_PNG_BYTES:
        raise ValueError("Roster image exceeds the 5 MiB delivery limit.")
    return content


def _font_paths() -> dict[str, Path]:
    font_dir = PROJECT_ROOT / "nicegui_app" / "assets" / "fonts"
    paths = {
        "regular": font_dir / "NotoSansHK-Regular.ttf",
        "medium": font_dir / "NotoSansHK-Medium.ttf",
        "semibold": font_dir / "NotoSansHK-SemiBold.ttf",
    }
    missing = [path.name for path in paths.values() if not path.is_file()]
    if missing:
        raise ValueError(f"Bundled Traditional Chinese image font is missing: {', '.join(missing)}.")
    return paths


@lru_cache(maxsize=128)
def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(str(path), size=size)
    except OSError as error:
        raise ValueError("Bundled Traditional Chinese image font could not be loaded.") from error


__all__ = [
    "RosterPngBundle",
    "RosterPngCapacityError",
    "RosterPngFile",
    "build_roster_png_bundle",
    "render_roster_png_bundle",
    "render_roster_png_file",
]
