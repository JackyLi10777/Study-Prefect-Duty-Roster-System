"""O02: one read-only v5 drawing plan shared by PDF and PNG renderers.

The private workbook supplies proportions/wording only. Every date, seat, room,
name and status comes from the captured document, never a second roster writer.
Coordinates are top-down points on a 720-point reference width. Both renderers
consume identical wrapped text and geometry, with no truncation or row merging.
"""
from dataclasses import dataclass
from functools import lru_cache

from PIL import ImageFont
from roster_policy.configurable import CustomBusinessId

from nicegui_app.services.roster_presentation import (
    DUTY_LOCATION_HEADING, ROSTER_TITLE, RosterCellState, roster_location_label,
)

NAVY = "#173B57"
HEADER = "#245B86"
PALE = "#EAF2F8"
BODY = "#F7FAFC"
BORDER = "#C8D6E2"
TITLE = ROSTER_TITLE
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


@dataclass(frozen=True)
class TextRun:
    x: float
    baseline: float
    text: str
    size: float
    weight: str
    color: str


@dataclass(frozen=True)
class Rectangle:
    x: float
    y: float
    width: float
    height: float
    color: str
    bordered: bool = False


@dataclass(frozen=True)
class Line:
    x1: float
    y1: float
    x2: float
    y2: float
    color: str


@dataclass(frozen=True)
class ReferencePlan:
    width: float
    height: float
    rectangles: tuple[Rectangle, ...]
    text: tuple[TextRun, ...]
    seat_keys: tuple[tuple[str, int], ...]
    lines: tuple[Line, ...] = ()


def location_label(spec, *, weekly=False):
    if spec.business_name is None:
        return spec.display_label  # Legacy projections have no explicit location.
    return roster_location_label(spec.post, spec.business_name, spec.room, custom_display=spec.custom_display, weekly=weekly)


def date_range(days):
    start, end = days[0].duty_date, days[-1].duty_date
    if start is None or end is None:
        raise ValueError("The reference variant requires actual roster dates.")
    if start == end:
        return f"{start.day} {MONTHS[start.month - 1]} {start.year}"
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day}–{end.day} {MONTHS[end.month - 1]} {end.year}"
    if start.year == end.year:
        return f"{start.day} {MONTHS[start.month - 1]} – {end.day} {MONTHS[end.month - 1]} {end.year}"
    return f"{start.day} {MONTHS[start.month - 1]} {start.year} – {end.day} {MONTHS[end.month - 1]} {end.year}"


def cell_text(cell, language):
    if cell.state is RosterCellState.NOT_APPLICABLE:
        return ""
    if cell.state is RosterCellState.ASSIGNED:
        if not cell.prefect_name:
            raise ValueError("An assigned reference cell requires its snapshot name.")
        marker = ("\n行政例外" if language == "zh" else "\nAdmin exception") if cell.occupancy_exception or cell.assignment_exception else ""
        return cell.prefect_name + marker
    states = {
        RosterCellState.VACANT: ("空缺", "Vacant"),
        RosterCellState.ROOM_CLOSED: ("不開放", "Closed"),
        RosterCellState.DAY_CLOSED: ("全天不開放", "Closed all day"),
        RosterCellState.UNAVAILABLE: ("本次不開放", "Unavailable"),
    }
    return states[cell.state][0 if language == "zh" else 1]


@lru_cache(maxsize=24)
def _font(path, size):
    return ImageFont.truetype(str(path), round(size * 4))


def _lines(text, width, font):
    result = []
    for paragraph in str(text).split("\n"):
        # Prefer word boundaries while still supporting unspaced Chinese/long words.
        line = ""
        for character in paragraph:
            if font.getlength(line + character) / 4 > width:
                split = line.rfind(" ")
                if split > 0:
                    result.append(line[:split])
                    line = line[split + 1:] + character
                else:
                    result.append(line)
                    line = character
            else:
                line += character
        result.append(line)
    return result


def reference_plan(presentation, *, language, practice, fonts, page_label="", official=False):
    if not presentation.rows or not 1 <= len(presentation.days) <= 10:
        raise ValueError("Reference output requires rows and one to ten actual dates.")
    language = "en"
    rectangles, runs, lines = [], [], []
    if official:
        from nicegui_app.services.weekly_output import weekly_matrix
        from nicegui_app.services.weekly_format import ASSIGNED_NAME_STYLE_CELL, cell_format
        weekly_matrix(presentation,language=language,require_six=False)
        name_style = cell_format(ASSIGNED_NAME_STYLE_CELL)
    width = 720.0
    first = width * 30 / (30 + 18 * len(presentation.days))
    day_width = (width - first) / len(presentation.days)

    def block(text, x, y, w, h, *, size=11, weight="regular", color=NAVY, align="center", background=None, border=False):
        font = _font(fonts[weight], size)
        lines = _lines(text, w - 12, font)
        leading = size * (1.15 if official else 1.35)
        h = max(h, leading * len(lines) + (4 if official else 10))
        if background:
            rectangles.append(Rectangle(x, y, w, h, background, border))
        baseline = y + (h - leading * len(lines)) / 2 + size
        for line in lines:
            left = x + 6 if align == "left" else x + (w - font.getlength(line) / 4) / 2
            runs.append(TextRun(left, baseline, line, size, weight, color))
            baseline += leading
        return h

    y = block(presentation.export_title, 0, 0, width, 30, size=18, weight="semibold", color="#FFFFFF", background=NAVY)
    dates = date_range(presentation.days)
    if page_label and presentation.status == "published":
        dates += f" · {page_label}"
    y += block(dates, 0, y, width, 22, size=12, weight="semibold" if official else "medium", background=PALE)
    y += 15 if official else 8
    headers = [DUTY_LOCATION_HEADING, *[f"{day.label_en} {day.duty_date.day}/{day.duty_date.month}" for day in presentation.days]]
    header_height = max(28, *[len(_lines(label, (first if i == 0 else day_width) - 12, _font(fonts["semibold"], 11))) * (12.65 if official else 14.85) + (4 if official else 10) for i, label in enumerate(headers)])
    for index, label in enumerate(headers):
        block(label, 0 if index == 0 else first + (index - 1) * day_width, y, first if index == 0 else day_width,
              header_height, weight="semibold", color="#FFFFFF", background=HEADER)
    y += header_height
    for row in presentation.rows:
        labels = [location_label(row.spec), *[
            official_cell_text(cell, language) if official or cell.state is RosterCellState.DAY_CLOSED
            else cell_text(cell, language) for cell in row.cells]]
        row_height = max(30, *[len(_lines(label, (first if i == 0 else day_width) - 12,
            _font(fonts["semibold" if i == 0 else "regular"], 11))) * (12.65 if official else 14.85) + (4 if official else 10) for i, label in enumerate(labels)])
        for index, label in enumerate(labels):
            x=0 if index == 0 else first + (index - 1) * day_width
            w=first if index == 0 else day_width
            if official:
                source_row={'assist_in_charge':5,'study_room':6,'homework_completion':7,
                    'form_1_study_group':9}.get(row.spec.post.value)
                if source_row is None and isinstance(row.spec.post, CustomBusinessId):
                    source_row = 6
                if source_row is None:raise ValueError('Unsupported weekly business in school output.')
                if source_row in (7,9) and row.spec.slot_index>1:source_row+=1
                style=cell_format(chr(65+index)+str(source_row))
                font = name_style if index and row.cells[index - 1].state is RosterCellState.ASSIGNED else style
                block(label,x,y,w,row_height,size=font['size'],weight=font['weight'],color=font['color'],
                    align="left" if index==0 else "center",background=style['background'])
                positions={'left':(x,y,x,y+row_height),'right':(x+w,y,x+w,y+row_height),
                    'top':(x,y,x+w,y),'bottom':(x,y+row_height,x+w,y+row_height)}
                for edge,color in style['edges']:lines.append(Line(*positions[edge],color))
            else:
                block(label,x,y,w,row_height,weight="semibold" if index==0 else "regular",
                    align="left" if index==0 else "center",background=PALE if index==0 else BODY,border=True)
        y += row_height
    notes = ["PRACTICE"] if practice else []
    if presentation.status != "published":
        times = dict.fromkeys("–".join(row.spec.service_time) for row in presentation.rows)
        notes.extend((presentation.mode.upper(), presentation.status.upper(), f"v{presentation.version}", " / ".join(times)))
        if page_label:
            notes.append(page_label)
    if notes:
        y += 8 + block(" · ".join(notes), 0, y + 8, width, 16, size=9, weight="medium", align="left")
    return ReferencePlan(width, y, tuple(rectangles), tuple(runs),
        tuple((str(getattr(row.spec.post, "value", row.spec.post)), row.spec.slot_index) for row in presentation.rows),tuple(lines))


def official_cell_text(cell, language):
    """Closed slots are empty; open vacancies remain explicit and actionable."""
    if cell.state in {RosterCellState.ROOM_CLOSED, RosterCellState.DAY_CLOSED, RosterCellState.UNAVAILABLE}:
        if cell.prefect_id is not None or cell.prefect_name is not None:
            raise ValueError("A closed slot must not conceal a stored assignment.")
        return ""
    return cell_text(cell, language)
