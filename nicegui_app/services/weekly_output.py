"""Versioned weekly output, from the same validated dated document as all exports.

No scheduling, workbook imports, database writes or private review projections.
Old snapshots with no output_style retain their previous rendering contracts.
"""
from copy import deepcopy
from io import BytesIO
from datetime import timedelta
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from nicegui_app.services.roster_excel_reference import date_range, location_label, official_cell_text

from nicegui_app.services.roster_presentation import RosterCellState
from nicegui_app.services.weekly_format import ASSIGNED_NAME_STYLE_CELL, PRESET, ROOT, template_bytes, template_xml

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def official_weekly(presentation):
    return presentation.mode == "weekly" and presentation.output_style == PRESET


def weekly_matrix(presentation, *, language="zh", require_six=True):
    """Do not conceal effective assignments behind presentation-only closures."""
    if (presentation.mode != "weekly" or language not in ("zh", "en")
            or presentation.status not in ('draft','published','withdrawn')
            or type(presentation.version) is not int or presentation.version < 1):
        raise ValueError("The school output matrix is for ordinary weekly rosters only.")
    if (len(presentation.days) != 5 or [d.duty_date.weekday() for d in presentation.days] != list(range(5))
            or any(d.duty_date != presentation.week_start + timedelta(days=i)
                   for i,d in enumerate(presentation.days))):
        raise ValueError("A weekly output requires five consecutive Monday–Friday dates.")
    expected = [("assist_in_charge",1),("study_room",1),("homework_completion",1),
                ("homework_completion",2),("form_1_study_group",1),("form_1_study_group",2)]
    if require_six and [(r.spec.post.value,r.spec.slot_index) for r in presentation.rows] != expected:
        raise ValueError("This configured roster needs a different-capacity output; no positions may be hidden.")
    return workbook_matrix(presentation, language=language)


def workbook_matrix(presentation, *, language='en'):
    if (presentation.mode not in ('weekly', 'cp', 'custom') or not presentation.days or not presentation.rows
            or presentation.status not in ('draft', 'published', 'withdrawn')
            or type(presentation.version) is not int or presentation.version < 1 or language not in ('zh', 'en')):
        raise ValueError('Choose a saved dated roster for Excel.')
    result=[]
    for row in presentation.rows:
        if len(row.cells)!=len(presentation.days):
            raise ValueError("Every row must retain all actual-date slots.")
        values=[]
        for day,cell in zip(presentation.days,row.cells,strict=True):
            if cell.duty_date != day.duty_date or (day.state=='day_closed' and cell.state not in {
                    RosterCellState.DAY_CLOSED, RosterCellState.NOT_APPLICABLE}):
                raise ValueError("Calendar and assignment state disagree.")
            values.append(official_cell_text(cell,language))
        result.append((location_label(row.spec),tuple(values)))
    return tuple(result)


def _column(index):
    label = ''
    while index:
        index, remainder = divmod(index - 1, 26)
        label = chr(65 + remainder) + label
    return label


def render_weekly_xlsx(document, *, profile=None, internal=False, previous=None):
    """Presentation-only workbook; retired review options never add private data."""
    from nicegui_app.services.roster_export_rendering import render_xlsx
    return render_xlsx(document, profile)


from nicegui_app.services.roster_export_rendering import (
    normalize_roster, preview_roster_svg, render_profile_file, profile_date_limit,
)


def preview_svg(presentation):
    """On-demand exact raster preview, without browser font fallback or new fonts.

    This is display-only; draft PNG/JPG download authorization remains unchanged.
    Reuse the bounded image renderer rather than a second font/layout engine.
    """
    from nicegui_app.services.roster_image_export import _render_schedule_png, _layouts_for_rows, _claim_png_render_slot
    weekly_matrix(presentation,require_six=False)
    _,layout=_layouts_for_rows(len(presentation.rows))
    with _claim_png_render_slot(practice=False):
        png=_render_schedule_png(presentation,language='en',practice=False,layout=layout,
            appearance=None,show_crest=False,show_footer_note=False)
    return preview_image_svg(presentation, png)


def preview_image_svg(presentation, png, *, min_width=720):
    from html import escape
    from base64 import b64encode
    from struct import unpack

    width,height=unpack('>II',png[16:24])
    image=b64encode(png).decode('ascii')
    label=escape(f'{presentation.export_title} · {date_range(presentation.days)} · v{presentation.version}')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{label}" '
        f'viewBox="0 0 {width} {height}" style="width:100%;min-width:{min_width}px;height:auto;background:white">'
        f'<image width="{width}" height="{height}" href="data:image/png;base64,{image}"/></svg>')
