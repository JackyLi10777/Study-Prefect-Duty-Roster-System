"""Local-only, print-ready exports of captured dated roster documents.

Private service-minute reports use the independent service_report_export module.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from io import BytesIO
import os
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Literal, Mapping
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from nicegui_app.services.pdf_fonts import UnicodeTTFont as TTFont
from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from nicegui_app.config import DISPLAY_PRINT_CREST_PATH, PROJECT_ROOT
from nicegui_app.services.roster_document import RenderableRoster
from nicegui_app.services.dated_document import capture_current_dated_document
from roster_core.publication import PublicationId
from nicegui_app.services.export_appearance import ExportAppearance
from roster_policy.configurable import BusinessId
from nicegui_app.services.roster_presentation import (
    DAY_TEXT,
    RosterCellState,
    RosterSchedulePresentation,
    build_roster_presentation,
)
from roster_policy import DutyPost, SchoolDay

if TYPE_CHECKING:
    from nicegui_app.services.roster_workflow import RosterWorkflow


ExportLanguage = Literal["zh", "en"]


ENGLISH_MONTH_ABBREVIATIONS = (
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

ROW_BACKGROUNDS = {
    BusinessId.ASSIST_IN_CHARGE: colors.HexColor("#FFF9E7"),
    BusinessId.STUDY_ROOM: colors.HexColor("#EEF9F2"),
    BusinessId.HOMEWORK_COMPLETION: colors.HexColor("#FFF3F3"),
    BusinessId.FORM_1_STUDY_GROUP: colors.HexColor("#FFF8ED"),
    DutyPost.ASSIST_IN_CHARGE: colors.HexColor("#FFF9E7"),
    DutyPost.ROOM_302: colors.HexColor("#EEF9F2"),
    DutyPost.ROOM_303: colors.HexColor("#FFF3F3"),
    DutyPost.ROOM_202: colors.HexColor("#FFF8ED"),
}
TEAL = colors.HexColor("#147E76")
TEAL_DEEP = colors.HexColor("#0C625C")
GOLD = colors.HexColor("#D3A930")
GRID = colors.HexColor("#B7C9CF")
INK = colors.HexColor("#17333A")
MUTED = colors.HexColor("#5E7377")
CLOSED = colors.HexColor("#EEF3F4")
DAY_CLOSED = colors.HexColor("#E4E8EC")
DAY_CLOSED_HEADER = colors.HexColor("#596674")


@dataclass(frozen=True)
class RosterPdfExport:
    """A local PDF with mandatory rendered-snapshot provenance."""

    filename: str
    content: bytes
    roster_status: str
    roster_version: int


def build_roster_pdf(
    workflow: "RosterWorkflow",
    roster_week_id: str | PublicationId,
    *,
    language: ExportLanguage = "zh",
    practice: bool = False,
    show_crest: bool | None = None,
    show_footer_note: bool = False,
    appearance: ExportAppearance | None = None,
) -> RosterPdfExport:
    """Capture the current dated source and render its mode-appropriate PDF.

    Roster labels use English. Prefect names intentionally
    remain the stored Traditional-Chinese names in both modes. Larger schedules
    and calendar modes use their existing paginated layouts.
    """
    return render_roster_pdf(
        capture_current_dated_document(workflow, roster_week_id),
        language=language, practice=practice, show_crest=show_crest,
        show_footer_note=show_footer_note, appearance=appearance,
    )


def render_roster_pdf(
    document_input: RenderableRoster,
    *,
    language: ExportLanguage = "zh",
    practice: bool = False,
    show_crest: bool | None = None,
    show_footer_note: bool = False,
    appearance: ExportAppearance | None = None,
) -> RosterPdfExport:
    """Render one immutable document without performing workflow reads."""
    if language not in {"zh", "en"}:
        raise ValueError("Roster PDF language must be zh or en.")
    if appearance is not None and not isinstance(appearance, ExportAppearance):
        raise ValueError("Use a validated shared export appearance.")
    presentation = document_input.presentation
    from nicegui_app.services.dated_document import DatedRosterDocument
    if isinstance(document_input, DatedRosterDocument) and appearance is None and not practice:
        from nicegui_app.services.weekly_output import render_profile_file
        _, _, content = render_profile_file(document_input, format='pdf',
            show_crest=show_crest is True, show_footer_note=show_footer_note)
        name = ({'cp': 'CP_', 'custom': 'CUSTOM_'}.get(presentation.mode, '')) + _schedule_filename(
            presentation.week_start, 'en', presentation.version, False)
        return RosterPdfExport(name, content, presentation.status, presentation.version)
    from nicegui_app.services.roster_export_rendering import requires_shared_projection, render_context_file
    if requires_shared_projection(presentation, appearance=appearance,
            show_crest=show_crest, show_footer_note=show_footer_note):
        _, _, content = render_context_file(document_input, format='pdf', appearance=appearance, practice=practice,
            show_crest=show_crest is True, show_footer_note=show_footer_note)
        name = ({'cp': 'CP_', 'custom': 'CUSTOM_'}.get(presentation.mode, '')) + _schedule_filename(
            presentation.week_start, 'en', presentation.version, practice)
        return RosterPdfExport(name, content, presentation.status, presentation.version)
    show_crest = True if show_crest is None else show_crest
    language = "en"
    published = presentation.status == "published"
    show_footer_note = show_footer_note and not published
    from nicegui_app.services.roster_excel_reference import date_range
    from nicegui_app.services.weekly_output import official_weekly
    if official_weekly(presentation):
        return _render_reference_pdf(presentation, language=language, practice=practice, official=True)
    if appearance is not None and appearance.layout == "excel_v5":
        return _render_reference_pdf(presentation, language=language, practice=practice)
    if presentation.mode != "weekly" and appearance is None:
        appearance = ExportAppearance()
    week = {"weekStart": presentation.week_start, "version": presentation.version, "status": presentation.status}
    fonts = _register_cjk_fonts()
    styles = _styles(fonts)
    if appearance is not None:
        if not isinstance(appearance, ExportAppearance):
            raise ValueError("Use a validated shared export appearance.")
        for style in styles.values():
            style.textColor = colors.HexColor(appearance.text)
        for name in ("grid_heading", "post_cell"):
            styles[name].textColor = colors.HexColor(appearance.heading_text)
        for name in ("practice_marker", "internal_marker"):
            styles[name].backColor = colors.HexColor(appearance.background)
            styles[name].borderColor = colors.HexColor(appearance.primary)
    output = BytesIO()
    document = _document(output, week_start=week["weekStart"], title=presentation.export_title, orientation="landscape")

    story = []
    pages = 0
    for section in presentation.date_pages():
        offset = 0
        while offset < len(section.rows):
            header = _schedule_header(presentation.week_start, presentation.status, language, styles,
                show_crest=show_crest, version=presentation.version,
                activity_dates=section.days if presentation.mode != "weekly" else (),
                title=presentation.export_title, mode=presentation.mode,
                published_dates=date_range(section.days) if published else None)
            if practice:
                header.extend([Spacer(1, 2 * mm), Paragraph(_practice_marker(language), styles["practice_marker"])])
            header.append(Spacer(1, 4 * mm))
            footer = ([Spacer(1, 5 * mm), Paragraph(_schedule_footer(language), styles["footer"])] if show_footer_note else [])
            available = document.height - 12 - sum(item.wrap(document.width, document.height)[1] for item in header + footer)
            count = min(8, len(section.rows) - offset)
            while count:
                grid = _schedule_grid((), week=week, language=language, styles=styles, landscape_mode=True,
                    presentation=replace(section, rows=section.rows[offset:offset + count]), appearance=appearance)
                if grid.wrap(document.width, available)[1] <= available:
                    break
                count -= 1
            if not count:
                raise ValueError("A roster row cannot fit on an A4 page without clipping.")
            if pages:
                story.append(PageBreak())
            story.extend([*header, grid, *footer])
            offset += count
            pages += 1
    render_page_footer = show_footer_note or practice or (pages > 1 and not published)
    def decorate_page(canvas, doc):
        if appearance is not None:
            canvas.saveState()
            canvas.setFillColor(colors.HexColor(appearance.background))
            canvas.rect(0, 0, doc.pagesize[0], doc.pagesize[1], stroke=0, fill=1)
            canvas.restoreState()
        _draw_footer(canvas, doc, fonts["medium"], language, practice, visible=render_page_footer,
                     text_color=appearance.text if appearance is not None else "#4D6065")
    document.build(story, onFirstPage=decorate_page, onLaterPages=decorate_page)
    return RosterPdfExport(
        filename=({"cp": "CP_", "custom": "CUSTOM_"}.get(presentation.mode, "")) + _schedule_filename(week["weekStart"], language, int(week["version"]), practice),
        content=output.getvalue(),
        roster_status=str(week["status"]),
        roster_version=int(week["version"]),
    )



def _render_reference_pdf(presentation, *, language, practice, official=False):
    from reportlab.platypus import Flowable
    from nicegui_app.services.roster_excel_reference import reference_plan, BORDER
    from nicegui_app.services.roster_image_export import _font_paths

    fonts = _register_cjk_fonts()
    paths = _font_paths()
    output = BytesIO()
    document = _document(output, week_start=presentation.week_start, title=presentation.export_title, orientation="landscape")
    scale = document.width / 720

    class ReferenceTable(Flowable):
        def __init__(self, plan):
            super().__init__()
            self.plan, self.width, self.height = plan, plan.width * scale, plan.height * scale

        def draw(self):
            canvas = self.canv
            for box in self.plan.rectangles:
                canvas.setFillColor(colors.HexColor(box.color))
                canvas.setStrokeColor(colors.HexColor(BORDER))
                canvas.setLineWidth(.5 * scale)
                canvas.rect(box.x * scale, self.height - (box.y + box.height) * scale,
                    box.width * scale, box.height * scale, fill=1, stroke=int(box.bordered))
            for run in self.plan.text:
                canvas.setFillColor(colors.HexColor(run.color))
                canvas.setFont(fonts[run.weight], run.size * scale)
                canvas.drawString(run.x * scale, self.height - run.baseline * scale, run.text)
            for line in self.plan.lines:
                canvas.setStrokeColor(colors.HexColor(line.color))
                canvas.setLineWidth(.5*scale)
                canvas.line(line.x1*scale,self.height-line.y1*scale,line.x2*scale,self.height-line.y2*scale)

    story = []
    for section in presentation.date_pages():
        offset = 0
        while offset < len(section.rows):
            count = len(section.rows) - offset
            while count:
                plan = reference_plan(replace(section, rows=section.rows[offset:offset + count]),
                    language=language, practice=practice, fonts=paths, official=official)
                if plan.height * scale <= document.height - 12:
                    break
                count -= 1
            if not count:
                raise ValueError("A reference roster row cannot fit without clipping; shorten the location label.")
            if story:
                story.append(PageBreak())
            story.append(ReferenceTable(plan))
            offset += count
    document.build(story)
    name = _schedule_filename(presentation.week_start, language, presentation.version, practice)
    return RosterPdfExport(("SY_Weekly_v1_" if official else "V5_") + name, output.getvalue(), presentation.status, presentation.version)


def _document(
    output: BytesIO, *, week_start: object, title: str, orientation: Literal["landscape", "portrait"]
) -> SimpleDocTemplate:
    page_size = landscape(A4) if orientation == "landscape" else A4
    horizontal_margin = 10 * mm if orientation == "landscape" else 7 * mm
    return SimpleDocTemplate(
        output,
        pagesize=page_size,
        leftMargin=horizontal_margin,
        rightMargin=horizontal_margin,
        topMargin=9 * mm,
        bottomMargin=15 * mm,
        title=f"{title} {week_start}",
        author="Sing Yin Study Prefect Duty Roster System",
    )


def _schedule_header(
    week_start: object,
    status: str,
    language: ExportLanguage,
    styles: dict[str, ParagraphStyle],
    *,
    version: int | None = None,
    show_crest: bool,
    activity_dates: tuple = (),
    title: str,
    mode: str,
    published_dates: str | None = None,
) -> list[object]:
    story: list[object] = []
    badge = _school_badge()
    if show_crest and badge is not None:
        story.extend([badge, Spacer(1, 2 * mm)])
    story.append(Paragraph(xml_escape(title), styles["title"]))
    if published_dates is not None:
        story.append(Paragraph(published_dates, styles["subtitle"]))
        return story
    story.extend([
        Paragraph(("活動實際日期" if language == "zh" else "Selected activity dates") if activity_dates else _schedule_subtitle(language), styles["gold_subtitle"]),
        Paragraph(_week_line(week_start, status, language, version=version).replace("Week commencing:", "Activity starting:") if activity_dates else _week_line(week_start, status, language, version=version), styles["subtitle"]),
        Spacer(1, 4 * mm),
        Paragraph((f"{'Custom' if mode == 'custom' else 'CP'} · {activity_dates[0].duty_date} / {activity_dates[-1].duty_date}" if activity_dates else _weekly_label(language)), styles["section"]),
    ])
    return story


def _schedule_grid(
    assignments: Iterable[Mapping[str, object]],
    week: Mapping[str, object],
    language: ExportLanguage,
    styles: dict[str, ParagraphStyle],
    *,
    landscape_mode: bool,
    presentation: RosterSchedulePresentation | None = None,
    appearance: ExportAppearance | None = None,
) -> Table:
    presentation = presentation or build_roster_presentation(week, assignments, strict=True)
    from nicegui_app.services.roster_excel_reference import location_label
    from nicegui_app.services.roster_presentation import DUTY_LOCATION_HEADING
    heading = DUTY_LOCATION_HEADING
    rows: list[list[Paragraph]] = [[Paragraph(heading, styles["grid_heading"])] + [
        Paragraph(
            _dated_day_heading(
                presentation.week_start,
                day.day,
                language,
                duty_date=day.duty_date,
            ),
            styles["grid_heading"],
        )
        for day in presentation.days
    ]]
    cell_backgrounds: list[tuple[int, int, colors.Color]] = []
    closed_columns = [
        index
        for index, day in enumerate(presentation.days, start=1)
        if day.state == "day_closed"
    ]
    for row_index, schedule_row in enumerate(presentation.rows, start=1):
        spec = schedule_row.spec
        post = spec.post
        start_time, end_time = spec.service_time
        post_label = xml_escape(location_label(spec))
        row = [
            Paragraph(
                f'{post_label}<br/><font size="8.1">{start_time}–{end_time}</font>',
                styles["post_cell"],
            )
        ]
        for column_index, cell in enumerate(schedule_row.cells, start=1):
            if cell.state is RosterCellState.DAY_CLOSED:
                row.append(Paragraph("", styles["closed_cell"]))
                continue
            if cell.state is RosterCellState.ROOM_CLOSED:
                row.append(Paragraph("不開放" if language == "zh" else "Closed", styles["closed_cell"]))
                cell_backgrounds.append((column_index, row_index, CLOSED))
                continue
            if cell.state is RosterCellState.UNAVAILABLE:
                row.append(
                    Paragraph(
                        "本次不開放" if language == "zh" else "Unavailable",
                        styles["closed_cell"],
                    )
                )
                cell_backgrounds.append((column_index, row_index, CLOSED))
                continue
            if cell.state is RosterCellState.VACANT:
                row.append(Paragraph("空缺" if language == "zh" else "Vacant", styles["vacant_cell"]))
                cell_backgrounds.append((column_index, row_index, ROW_BACKGROUNDS.get(post, CLOSED)))
                continue
            marker = ("<br/><font size='6'>" + ("行政例外" if language == "zh" else "Admin exception") + "</font>") if cell.occupancy_exception or cell.assignment_exception else ""
            row.append(Paragraph(xml_escape(cell.prefect_name or "") + marker, styles["name_cell"]))
            cell_backgrounds.append((column_index, row_index, ROW_BACKGROUNDS.get(post, CLOSED)))
        rows.append(row)
    if landscape_mode:
        first = 60 if presentation.mode != "weekly" else 84
        column_widths = [first * mm] + [(277 - first) * mm / len(presentation.days)] * len(presentation.days)
        row_heights = [14 * mm] * len(rows)
    else:  # pragma: no cover - retained for any future compact export
        column_widths = [66.7 * mm] + [25.86 * mm] * 5
        row_heights = [12 * mm] + [11.5 * mm] * (len(rows) - 1)
    table = Table(rows, colWidths=column_widths, minRowHeights=row_heights)
    commands: list[tuple[object, ...]] = [
        ("BACKGROUND", (0, 0), (-1, 0), TEAL),
        ("BACKGROUND", (0, 1), (0, -1), TEAL_DEEP),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("TEXTCOLOR", (0, 1), (0, -1), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.38, GRID),
        ("LINEBELOW", (0, 0), (-1, 0), 0.9, GOLD),
        ("LINEAFTER", (0, 0), (0, -1), 0.9, GOLD),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    commands.extend(("BACKGROUND", (column, row), (column, row), background) for column, row, background in cell_backgrounds)
    for column in closed_columns:
        commands.extend(
            [
                ("BACKGROUND", (column, 0), (column, 0), DAY_CLOSED_HEADER),
                ("SPAN", (column, 1), (column, -1)),
                ("BACKGROUND", (column, 1), (column, -1), DAY_CLOSED),
                ("BOX", (column, 1), (column, -1), 0.38, GRID),
                ("LINEBEFORE", (column, 0), (column, -1), 1.0, DAY_CLOSED_HEADER),
                ("LINEAFTER", (column, 0), (column, -1), 1.0, DAY_CLOSED_HEADER),
            ]
        )
    if appearance is not None:
        commands.extend([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(appearance.heading_background)),
            ("BACKGROUND", (0, 1), (0, -1), colors.HexColor(appearance.heading_background)),
            ("GRID", (0, 0), (-1, -1), 0.38, colors.HexColor(appearance.primary)),
            ("LINEBELOW", (0, 0), (-1, 0), 0.9, colors.HexColor(appearance.primary)),
            ("LINEAFTER", (0, 0), (0, -1), 0.9, colors.HexColor(appearance.primary)),
        ])
        for row_index, schedule_row in enumerate(presentation.rows, start=1):
            for column, cell in enumerate(schedule_row.cells, start=1):
                color = (appearance.row_color(schedule_row.spec.post) if cell.state in
                         (RosterCellState.ASSIGNED, RosterCellState.VACANT) else appearance.background)
                commands.append(("BACKGROUND", (column, row_index), (column, row_index), colors.HexColor(color)))
    table.setStyle(TableStyle(commands))
    return table


def _dated_day_heading(
    week_start: object,
    day: SchoolDay,
    language: ExportLanguage,
    *, duty_date: date | None = None,
) -> str:
    """Return a locale-stable weekday and calendar date for a PDF column."""

    start = _coerce_week_start(week_start)
    duty_date = duty_date or start + timedelta(days=int(day))
    weekday = DAY_TEXT[day][0 if language == "zh" else 1]
    if language == "zh":
        date_text = f"{duty_date.month}月{duty_date.day}日"
    else:
        weekday = weekday.title()
        date_text = f"{duty_date.day}/{duty_date.month}"
    return f'{weekday}<br/><font size="7.8">{date_text}</font>'


def _coerce_week_start(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as error:
            raise ValueError("Roster week start must be an ISO calendar date.") from error
    raise TypeError("Roster week start must be a date or ISO date string.")



def _school_badge() -> Image | None:
    badge_path = DISPLAY_PRINT_CREST_PATH
    if not badge_path.is_file():
        return None
    return Image(str(badge_path), width=15 * mm, height=15 * mm, hAlign="CENTER")


def _schedule_title(language: ExportLanguage) -> str:
    return "聖言中學導學風紀當值表" if language == "zh" else "Sing Yin Secondary School Study Prefect Duty Roster"


def _schedule_subtitle(language: ExportLanguage) -> str:
    return "導學風紀當值表與工作審核" if language == "zh" else "Study Prefect Duty Roster &amp; Workload Audit"


def _week_line(week_start: object, status: str, language: ExportLanguage, *, version: int | None = None) -> str:
    revision = f" v{version}" if version is not None else ""
    if language == "zh":
        state = (
            "已發布"
            if status == "published"
            else "已撤回－只供審計，不可派發"
            if status == "withdrawn"
            else "草稿－只供核對，不可派發"
        )
        return f"報告日期：{week_start} ｜ {state}{revision}"
    state = (
        "Published"
        if status == "published"
        else "Withdrawn — audit only; do not distribute"
        if status == "withdrawn"
        else "Draft — check only; do not distribute"
    )
    return f"Week commencing: {week_start} | {state}{revision}"


def _weekly_label(language: ExportLanguage) -> str:
    return "每週當值表" if language == "zh" else "Weekly Duty Roster"


def _schedule_footer(language: ExportLanguage) -> str:
    if language == "zh":
        return "服務精神：非以役人，乃役於人｜發送前請核對中文姓名；此頁可供校內受控分享。"
    return "Service principle: Not to be served, but to serve | Chinese names are authoritative; share only through approved school channels."





def _practice_marker(language: ExportLanguage) -> str:
    return (
        "練習版本｜只含虛構資料｜不可作正式發布"
        if language == "zh"
        else "PRACTICE VERSION | FICTIONAL DATA | NOT FOR OFFICIAL DISTRIBUTION"
    )





def _schedule_filename(
    week_start: object, language: ExportLanguage, version: int, practice: bool = False
) -> str:
    suffix = "中文" if language == "zh" else "EN"
    prefix = "PRACTICE_" if practice else ""
    return f"{prefix}SYSS_Roster_{week_start:%Y%m%d}_v{version}_{suffix}.pdf"



def _register_cjk_fonts() -> dict[str, str]:
    """Register deterministic static HK fonts so ReportLab never selects Thin."""

    bundled = PROJECT_ROOT / "nicegui_app" / "assets" / "fonts"
    legacy_override = os.getenv("SING_YIN_PDF_FONT", "")
    paths = {
        "regular": Path(os.getenv("SING_YIN_PDF_FONT_REGULAR", legacy_override or bundled / "NotoSansHK-Regular.ttf")),
        "medium": Path(os.getenv("SING_YIN_PDF_FONT_MEDIUM", bundled / "NotoSansHK-Medium.ttf")),
        "semibold": Path(os.getenv("SING_YIN_PDF_FONT_SEMIBOLD", bundled / "NotoSansHK-SemiBold.ttf")),
    }
    names = {
        "regular": "SingYinNotoSansHK-Regular",
        "medium": "SingYinNotoSansHK-Medium",
        "semibold": "SingYinNotoSansHK-SemiBold",
    }
    for weight, path in paths.items():
        if not path.is_file():
            raise ValueError(f"Bundled Traditional Chinese PDF font is missing: {path.name}.")
        if names[weight] not in pdfmetrics.getRegisteredFontNames():
            try:
                pdfmetrics.registerFont(TTFont(names[weight], str(path)))
            except Exception as error:  # pragma: no cover - depends on local font implementation
                raise ValueError(f"Traditional Chinese PDF font could not be loaded: {path.name}.") from error
    return names


def _styles(fonts: dict[str, str]) -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("title", parent=base["Title"], fontName=fonts["semibold"], fontSize=18, leading=24, alignment=TA_CENTER, textColor=TEAL_DEEP, spaceBefore=0, spaceAfter=0),
        "gold_subtitle": ParagraphStyle("gold_subtitle", parent=base["Normal"], fontName=fonts["medium"], fontSize=10, leading=14, alignment=TA_CENTER, textColor=colors.HexColor("#765B20"), spaceBefore=0, spaceAfter=0),
        "subtitle": ParagraphStyle("subtitle", parent=base["Normal"], fontName=fonts["medium"], fontSize=9, leading=13, alignment=TA_CENTER, textColor=colors.HexColor("#465C61"), spaceBefore=0, spaceAfter=0),
        "section": ParagraphStyle("section", parent=base["Heading2"], fontName=fonts["semibold"], fontSize=10.5, leading=14, textColor=TEAL_DEEP, spaceBefore=0, spaceAfter=0),
        "grid_heading": ParagraphStyle("grid_heading", parent=base["Normal"], fontName=fonts["semibold"], fontSize=8.8, leading=10.5, alignment=TA_CENTER, textColor=colors.white, spaceBefore=0, spaceAfter=0),
        "post_cell": ParagraphStyle("post_cell", parent=base["Normal"], fontName=fonts["medium"], fontSize=8.8, leading=10.8, alignment=TA_CENTER, textColor=colors.white, spaceBefore=0, spaceAfter=0),
        "name_cell": ParagraphStyle("name_cell", parent=base["Normal"], fontName=fonts["regular"], fontSize=9.4, leading=11.4, alignment=TA_CENTER, textColor=colors.HexColor("#1E3035"), spaceBefore=0, spaceAfter=0),
        "vacant_cell": ParagraphStyle("vacant_cell", parent=base["Normal"], fontName=fonts["semibold"], fontSize=8.8, leading=10.5, alignment=TA_CENTER, textColor=colors.HexColor("#8F1D14"), spaceBefore=0, spaceAfter=0),
        "closed_cell": ParagraphStyle("closed_cell", parent=base["Normal"], fontName=fonts["regular"], fontSize=8.2, leading=10.2, alignment=TA_CENTER, textColor=colors.HexColor("#52666B"), spaceBefore=0, spaceAfter=0),
        "audit_heading": ParagraphStyle("audit_heading", parent=base["Normal"], fontName=fonts["semibold"], fontSize=8.5, leading=10.5, alignment=TA_CENTER, textColor=colors.white, spaceBefore=0, spaceAfter=0),
        "audit_cell": ParagraphStyle("audit_cell", parent=base["Normal"], fontName=fonts["regular"], fontSize=8.8, leading=11.2, alignment=TA_LEFT, textColor=INK, spaceBefore=0, spaceAfter=0),
        "audit_cell_right": ParagraphStyle("audit_cell_right", parent=base["Normal"], fontName=fonts["medium"], fontSize=8.8, leading=11.2, alignment=TA_CENTER, textColor=INK, spaceBefore=0, spaceAfter=0),
        "note": ParagraphStyle("note", parent=base["Normal"], fontName=fonts["regular"], fontSize=8.8, leading=14, textColor=INK, spaceBefore=0, spaceAfter=0),
        "internal_marker": ParagraphStyle("internal_marker", parent=base["Normal"], fontName=fonts["medium"], fontSize=8.8, leading=13, textColor=colors.HexColor("#6D4700"), backColor=colors.HexColor("#FFF6D8"), borderColor=colors.HexColor("#E6C36A"), borderWidth=0.45, borderPadding=7, spaceBefore=0, spaceAfter=0),
        "practice_marker": ParagraphStyle("practice_marker", parent=base["Normal"], fontName=fonts["semibold"], fontSize=8.8, leading=13, alignment=TA_CENTER, textColor=colors.HexColor("#6D3C00"), backColor=colors.HexColor("#FFF0C2"), borderColor=colors.HexColor("#D6A447"), borderWidth=0.6, borderPadding=5, spaceBefore=0, spaceAfter=0),
        "footer": ParagraphStyle("footer", parent=base["Normal"], fontName=fonts["medium"], fontSize=7.6, leading=10.5, alignment=TA_CENTER, textColor=colors.HexColor("#4D6065"), spaceBefore=0, spaceAfter=0),
    }


def _draw_footer(
    canvas,
    document,
    font_name: str,
    language: ExportLanguage,
    practice: bool = False,
    *,
    visible: bool = True,
    text_color: str = "#4D6065",
) -> None:  # type: ignore[no-untyped-def]
    if not visible:
        return
    canvas.saveState()
    canvas.setFont(font_name, 7.5)
    canvas.setFillColor(colors.HexColor(text_color))
    if practice:
        text = (
            f"練習版本・不可正式發布 ｜ 第 {document.page} 頁"
            if language == "zh"
            else f"PRACTICE · NOT OFFICIAL | Page {document.page}"
        )
    else:
        text = f"校內文件 ｜ 第 {document.page} 頁" if language == "zh" else f"Internal school document | Page {document.page}"
    canvas.drawCentredString(canvas._pagesize[0] / 2, 7 * mm, text)
    canvas.restoreState()
