"""Read-only exports of a captured scheduled-minute report, never a new DB query."""
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from roster_core.service_minutes import PersonServiceMinutes, ServiceMinutesReport
from roster_policy.configurable import BusinessId, ScheduleMode
from nicegui_app.services.roster_export import _register_cjk_fonts
from nicegui_app.services.roster_presentation import display_business_name, roster_location_label, standard_weekly_label
from nicegui_app.services.export_appearance import ExportAppearance, contrast_ratio


@dataclass(frozen=True)
class ServiceReportDownload:
    """Detached report bytes; exporting never reopens a workflow or database."""

    filename: str
    content: bytes
    media_type: str
    cache_control: str = "no-store, max-age=0"


def report_date_range(start: str, end: str) -> tuple[date, date]:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat() != start or last.isoformat() != end or first > last:
        raise ValueError("Select an inclusive start/end date range in chronological order.")
    return first, last


def duration_text(minutes: int) -> str:
    hours, remainder = divmod(minutes, 60)
    return f"{hours}h {remainder:02d}m"


def published_names(person) -> str:
    return " / ".join(dict.fromkeys(entry.published_name for entry in person.entries))


def report_duty_label(business, room=None) -> str:
    legacy = {
        "ASSIST_IN_CHARGE": (BusinessId.ASSIST_IN_CHARGE, None),
        "ROOM_302": (BusinessId.STUDY_ROOM, "302"),
        "ROOM_303": (BusinessId.HOMEWORK_COMPLETION, "303"),
        "ROOM_202": (BusinessId.FORM_1_STUDY_GROUP, "202"),
    }
    business, legacy_room = legacy.get(business, (business, None))
    return roster_location_label(business, "Duty", room or legacy_room)


def report_dates_label(first, last) -> str:
    return str(first) if first == last else f"{first} – {last}"


def _published_service_label(entry):
    business = entry.source.seat.business
    label = display_business_name(business, entry.business_name, custom_display=entry.custom_display)
    if entry.source.mode is ScheduleMode.WEEKLY:
        return standard_weekly_label(business, label, custom_display=entry.custom_display)
    return label


def service_options(report):
    """Use the latest counted duty label for each stable service identity."""
    latest = {}
    for person in report.people:
        for entry in person.entries:
            key = entry.source.seat.business.value
            source = entry.source
            order = (source.duty_date, source.start_minute, source.schedule_id.value, source.seat.seat_index)
            if key not in latest or order > latest[key][0]:
                latest[key] = (order, _published_service_label(entry))
    return {key: label for key, (_, label) in sorted(latest.items(), key=lambda item: (item[1][1].casefold(), item[0]))}


def _assignment_label(entry, *, english):
    source = entry.source
    start, end = (f"{minute // 60:02d}:{minute % 60:02d}"
                  for minute in (source.start_minute, source.end_minute))
    return f"{source.duty_date} · {_published_service_label(entry)} · {start}–{end} · v{source.version}"


def report_scope_label(mode: str, *, language: str = "zh") -> str:
    labels = {
        "all": ("合計（常規 + CP Test Revision）", "Combined (Regular + CP Test Revision)"),
        "weekly": ("常規週表", "Regular duty rosters"),
        "cp": ("CP Test Revision 更表", "CP Test Revision duty rosters"),
    }
    if mode not in labels or language not in ("zh", "en"):
        raise ValueError("Unsupported report scope or language.")
    return labels[mode][language == "en"]


def service_source_version_labels(report: ServiceMinutesReport, *, language: str,
                                  individual: PersonServiceMinutes | None = None):
    assignments_by_version = {}
    for person in (report.people if individual is None else (individual,)):
        for entry in person.entries:
            source = entry.source
            assignments_by_version.setdefault((source.schedule_id, source.version), []).append(source)
    # The snapshot is keyed by internal ID. Display dated rows first in reading order.
    def first_duty(key):
        return min((source.duty_date for source in assignments_by_version.get(key, ())), default=date.max)

    for identity, version in sorted(report.publication_versions, key=first_duty):
        assignments = assignments_by_version.get((identity, version))
        if assignments:
            dates = [source.duty_date for source in assignments]
            scope = report_scope_label(assignments[0].mode.value, language=language)
            label = f"{scope} · {report_dates_label(min(dates), max(dates))}"
        elif individual is not None:
            continue
        else:
            label = "No counted duties in this range" if language == "en" else "本期沒有計入當值"
        yield f"{label} · v{version}"


def service_report_payload(report: ServiceMinutesReport, *, demo: bool) -> dict:
    # Names and source versions come from the reviewed report, not today's directory.
    return {
        "schemaVersion": "scheduled-service-minutes/2",
        "semantics": "scheduled-not-attendance",
        "demo": demo,
        "supportedModes": ["weekly", "cp"],
        "selectedMode": report.mode,
        **({"selectedService": {"id": report.service, "name": service_options(report).get(report.service)}} if report.service is not None else {}),
        "period": {"start": report.start.isoformat(), "end": report.end.isoformat(), "inclusive": True},
        "totalMinutes": report.total_minutes,
        "publicationVersions": [{"id": identity.value, "version": version} for identity, version in report.publication_versions],
        "people": [{
            "id": person.person_id, "publishedNames": published_names(person),
            "weeklyMinutes": person.weekly_minutes, "cpMinutes": person.cp_minutes, "totalMinutes": person.total_minutes,
            "entries": [{
                "date": entry.source.duty_date.isoformat(), "mode": entry.source.mode.value,
                "publicationId": entry.source.schedule_id.value, "publicationVersion": entry.source.version,
                "seat": entry.source.seat.value, "publishedName": entry.published_name, "minutes": entry.minutes,
                **({"occupancyException": True} if entry.occupancy_exception else {}),
                **({"assignmentException": True} if entry.assignment_exception else {}),
            } for entry in person.entries],
        } for person in report.people],
    }


def build_service_report_json(report: ServiceMinutesReport, *, demo: bool) -> ServiceReportDownload:
    payload = service_report_payload(report, demo=demo)
    digest = sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    content = json.dumps({"payloadSha256": digest, "payload": payload}, ensure_ascii=False, sort_keys=True, indent=2).encode()
    return ServiceReportDownload(_filename(report, demo, "json"), content, "application/json")


def _filename(report, demo, extension):
    return f"SYSS_{'DEMO_' if demo else ''}Scheduled_Minutes_{report.mode}_{report.start}_{report.end}.{extension}"


def build_service_report_pdf(report: ServiceMinutesReport, *, demo: bool, language="zh", person_id=None,
                             appearance: ExportAppearance | None = None) -> ServiceReportDownload:
    if language not in ("zh", "en"):
        raise ValueError("Unsupported report language.")
    appearance = ExportAppearance() if appearance is None else appearance
    if not isinstance(appearance, ExportAppearance):
        raise ValueError("Use a validated export appearance.")
    people = tuple(person for person in report.people if person_id is None or person.person_id == person_id)
    if person_id is not None and not people:
        raise ValueError("Select a person from the reviewed report.")
    en = language == "en"
    fonts = _register_cjk_fonts()
    style = ParagraphStyle("scheduled-report", fontName=fonts["regular"], fontSize=9, leading=14, wordWrap="CJK",
                           textColor=colors.HexColor(appearance.text))
    title_style = ParagraphStyle("scheduled-title", parent=style, fontName=fonts["semibold"], fontSize=17, leading=23)
    header_style = ParagraphStyle("scheduled-header", parent=style, fontName=fonts["semibold"],
                                 textColor=colors.HexColor(appearance.heading_text))
    numeric_header = ParagraphStyle("minutes-heading", parent=header_style, alignment=TA_RIGHT)
    numeric = ParagraphStyle("minutes", parent=style, alignment=TA_RIGHT)
    section = ParagraphStyle("section", parent=style, fontName=fonts["semibold"], fontSize=11,
                             spaceBefore=12, spaceAfter=5, keepWithNext=True)
    def p(value, selected=style):
        return Paragraph(escape(str(value)), selected)
    title = "Scheduled service hours" if en else "已編排服務時數"
    stream = BytesIO()
    document = SimpleDocTemplate(stream, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                                topMargin=15 * mm, bottomMargin=18 * mm, title=title)
    story = [Paragraph(title, title_style), Spacer(1, 4 * mm), p(report_dates_label(report.start, report.end))]
    story.append(p(report_scope_label(report.mode, language=language)))
    if report.service is not None:
        label = service_options(report).get(report.service)
        if label:
            story.append(p(("Service: " if en else "服務：") + label))
    if demo:
        story.append(p("DEMO — Fictional data / 虛構示範資料"))
    story.append(p("Effective published assignments within the selected scope, not attendance or completed service."
                   if en else "只計所選範圍的有效發布安排，不代表已出席或已完成服務。"))
    story.append(p(("Total: " if en else "合計：") + duration_text(sum(person.total_minutes for person in people))))
    exceptional = [entry for person in people for entry in person.entries
                   if entry.occupancy_exception or entry.assignment_exception]
    if exceptional:
        story.append(p("Administrative exceptions are recorded for these scheduled assignments, not attendance."
                       if en else "以下已編排安排帶有行政例外，不代表出席。"))
        for entry in exceptional:
            story.append(p(f"{entry.published_name} · {_assignment_label(entry, english=en)}"))
    headings = ("Published name", "Regular min", "CP min", "Total min") if en else ("發布姓名", "常規分鐘", "CP 分鐘", "合計分鐘")
    rows = [[p(headings[0], header_style)] + [p(h, numeric_header) for h in headings[1:]]]
    rows.extend([p(published_names(person)), p(person.weekly_minutes, numeric), p(person.cp_minutes, numeric),
                 p(person.total_minutes, numeric)] for person in people)
    if people:
        table = Table(rows, colWidths=[85 * mm, 30 * mm, 30 * mm, 30 * mm], repeatRows=1, hAlign="LEFT")
        stripe = "#" + "".join(f"{round(int(appearance.background[i:i+2], 16) * .92 + int(appearance.primary[i:i+2], 16) * .08):02X}"
                                for i in (1, 3, 5))
        # A tint must not reduce a valid text/page pair below the shared contrast floor.
        if contrast_ratio(appearance.text, stripe) < 4.5:
            stripe = appearance.background
        surface = colors.HexColor(appearance.background)
        table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(appearance.heading_background)),
                                   ("ROWBACKGROUNDS", (0, 1), (-1, -1), [surface, colors.HexColor(stripe)] if appearance.layout == "banded" else [surface]),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                   ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor(appearance.primary)),
                                   ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
        if appearance.layout == "classic":
            table.setStyle(TableStyle([("LINEBELOW", (0, 1), (-1, -1), .3, colors.HexColor(appearance.primary))]))
        story.extend([Spacer(1, 4 * mm), table])
    else:
        story.append(p("No effective assignments in this range." if en else "此範圍沒有有效發布安排。"))
    if person_id is not None:
        story.append(p("Assignment details" if en else "安排明細", section))
        for entry in people[0].entries:
            duration = f"{entry.minutes} min" if en else f"{entry.minutes} 分鐘"
            story.append(p(f"{entry.published_name} · {_assignment_label(entry, english=en)} · {duration}"))
    story.append(p("Source publication versions" if en else "來源發布版本", section))
    sources = service_source_version_labels(report, language=language,
                                            individual=people[0] if person_id is not None else None)
    story.extend(p(label) for label in sources)
    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(colors.HexColor(appearance.background))
        canvas.rect(0, 0, A4[0], A4[1], fill=1, stroke=0)
        canvas.setStrokeColor(colors.HexColor(appearance.primary))
        canvas.setLineWidth(2)
        canvas.line(15 * mm, A4[1] - 10 * mm, 195 * mm, A4[1] - 10 * mm)
        canvas.setFillColor(colors.HexColor(appearance.text))
        canvas.setFont(fonts["regular"], 8)
        x = doc.leftMargin + 6
        canvas.drawString(x, 10 * mm, ("DEMO · " if demo else "") + title + "   /   " + report_dates_label(report.start, report.end))
        canvas.drawRightString(A4[0] - x, 10 * mm, str(doc.page))
        canvas.restoreState()
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    filename = _filename(report, demo, "pdf")
    if person_id is not None:
        filename = filename.replace(".pdf", "_Person.pdf")
    return ServiceReportDownload(filename, stream.getvalue(), "application/pdf")
