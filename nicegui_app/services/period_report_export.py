"""Preview/PDF/JSON share one captured period-report DTO, never another read."""
from dataclasses import asdict
from datetime import date, datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from nicegui_app.services.period_report import PeriodSummaryReport
from nicegui_app.services.roster_export import _register_cjk_fonts
from nicegui_app.services.service_report_export import ServiceReportDownload, report_dates_label, report_duty_label


def period_domain_label(domain, *, language):
    if domain == "dated":
        return "Published rosters" if language == "en" else "已發布更表"
    return "Legacy week records" if language == "en" else "舊制週表帳本"


def period_source_table(report, *, language):
    """A weekly version can be present in both the period and the cumulative series."""
    en = language == "en"
    headings = ("Dates", "Roster", "Version", "Status", "Scope") if en else (
        "日期", "更表", "版本", "狀態", "統計範圍")
    names = {"weekly": ("常規週表", "Regular"), "custom": ("自訂更表", "Custom"),
             "legacy": ("舊制週表", "Legacy")}
    states = {"published": ("已發布", "Published"), "withdrawn": ("已撤回", "Withdrawn"),
              "draft": ("草稿", "Draft")}
    kind = "legacy" if report.source_domain == "legacy" else "weekly"
    period = {(s.dates, kind, s.version, s.status, s.identity) for s in report.sources}
    trend = {(s.actual_dates, s.kind, s.version, s.status, s.identity) for s in report.fairness_sources}
    rows = []
    for key in sorted(period | trend):
        dates, roster, version, status, _ = key
        if status != "published":
            scope = "Excluded" if en else "不計入"
        elif key in period and key in trend:
            scope = "Period and trend" if en else "本期及累積負擔"
        elif key in period:
            scope = "Period" if en else "本期"
        else:
            scope = "Trend" if en else "累積負擔"
        # The report heading gives the year. Trend sources can predate that year.
        include_year = (report.period_start is None or report.period_end is None
                        or not (dates[0].year == dates[-1].year == report.period_start.year
                                == (report.period_end + timedelta(days=4)).year))
        bounds = (dates[0], dates[-1]) if dates[0] != dates[-1] else (dates[0],)
        span = " – ".join(f"{day.day}/{day.month}" + (f"/{day.year}" if include_year else "") for day in bounds)
        if (dates[-1] - dates[0]).days + 1 != len(dates):
            span += f" ({len(dates)} dates)" if en else f"（共 {len(dates)} 天）"
        rows.append((span, names[roster][en], f"v{version}", states[status][en], scope))
    return headings, rows


def period_allocation_version(entry, *, language):
    return f"v{entry.source_version}"


def period_allocation_headings(*, language):
    return ("Name", "Date", "Duty / Location", "Time", "Minutes", "Version") if language == "en" else (
        "姓名", "日期", "崗位／地點", "時段", "分鐘", "版本")


def period_allocation_row(entry, *, language):
    place = entry.published_location or report_duty_label(entry.business, entry.room)
    return (entry.published_name, entry.duty_date, place, f"{entry.start}–{entry.end}",
            entry.minutes, period_allocation_version(entry, language=language))


def _period_dates(report, *, english):
    if report.period_end is None:
        if report.period_start is None:
            return "All available weeks" if english else "全部可用週次"
        return f"From {report.period_start}" if english else f"由 {report.period_start} 起"
    friday = report.period_end + timedelta(days=4)
    if report.period_start is None:
        return f"Through {friday}" if english else f"截至 {friday}"
    return report_dates_label(report.period_start, friday)


def period_report_payload(report: PeriodSummaryReport, *, demo=False):
    def value(item):
        if isinstance(item, (datetime, date)):
            return item.isoformat()
        if isinstance(item, dict):
            return {key: value(entry) for key, entry in item.items()}
        if isinstance(item, (tuple, list)):
            return [value(entry) for entry in item]
        return item
    return {"schemaVersion": "whole-week-period-summary/1", "demo": bool(demo),
            "report": value(asdict(report))}


def _filename(report, demo, extension):
    weeks = f"{report.period_start or 'first'}_{report.period_end or 'last'}"
    return f"ServiceWeave_{'DEMO_' if demo else ''}Period_{report.source_domain}_{weeks}.{extension}"


def build_period_report_json(report, *, demo=False):
    payload = period_report_payload(report, demo=demo)
    digest = sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    content = json.dumps({"payloadSha256": digest, "payload": payload}, ensure_ascii=False,
                         sort_keys=True, indent=2).encode()
    return ServiceReportDownload(_filename(report, demo, "json"), content, "application/json")


def period_exclusions(report, *, language):
    """Keep seat counts distinct from dates and from legacy leave records."""
    if report.source_domain == "dated":
        day, duty, unavailable = report.day_closed_count, report.business_closed_count, report.unavailable_count
        if language == "en":
            return f"Excluded seats · Closed days {day} · Closed duties {duty} · Approved unavailable {unavailable}"
        return f"不計入所需人次 · 整日停開 {day} 席 · 崗位停開 {duty} 席 · 已批准不安排 {unavailable} 席"
    if report.leave_adjustment_count is None:
        return "Leave adjustments and replacements unavailable" if language == "en" else "未有請假調整及替補資料"
    if language == "en":
        return f"Leave adjustments {report.leave_adjustment_count} · Replacements {report.replacement_count}"
    return f"請假調整 {report.leave_adjustment_count} 次 · 替補 {report.replacement_count} 次"


def supervisor_count_label(report, *, language):
    # One period can include more than one saved name for the same post.
    if report.source_domain == "legacy":
        return "Assist. in charge"
    return "Supervisor duties" if language == "en" else "主管當值"


def period_summary_metrics(report, *, language):
    en = language == "en"
    supervisor = supervisor_count_label(report, language=language)
    coverage = ("N/A" if en else "不適用") if report.coverage_rate is None else f"{report.coverage_rate:.2f}%"
    coverage_label = (
        f"Staffing {coverage} · {report.active_assignment_count} of {report.recorded_slot_count} required duties assigned"
        if en else f"人手安排率 {coverage} · 已安排 {report.active_assignment_count}/{report.recorded_slot_count} 人次"
    )
    return (
        coverage_label,
        f"Scheduled minutes {report.scheduled_minutes}" if en else f"已安排當值 {report.scheduled_minutes} 分鐘",
        f"Scheduled workload {report.workload_points:g} points" if en else f"已安排負擔 {report.workload_points:g} 分",
        (f"{supervisor} · {report.assist_filled_count} of {report.assist_required_count} required duties assigned"
         if en else f"{supervisor} · 已安排 {report.assist_filled_count}/{report.assist_required_count} 人次"),
        f"Published weeks {report.published_week_count}" if en else f"已發布週次 {report.published_week_count} 週",
    )


def _period_table(headings, data, widths, *, caption, fonts, right):
    text = ParagraphStyle("cell", fontName=fonts["regular"], fontSize=9, leading=12,
                          textColor=colors.HexColor("#17333A"))
    header = ParagraphStyle("heading", parent=text, fontName=fonts["semibold"])
    number = ParagraphStyle("value", parent=text, alignment=TA_RIGHT)
    column = ParagraphStyle("numeric-heading", parent=header, alignment=TA_RIGHT)

    def row(values, default, aligned):
        return [Paragraph(escape(str(v)), aligned if i in right else default) for i, v in enumerate(values)]
    # Let a long table start in the remaining space without stranding its title.
    title = Paragraph(escape(caption), ParagraphStyle("caption", parent=header, fontSize=11, leading=16))
    rows = [[title] + [""] * (len(headings) - 1), row(headings, header, column)]
    rows.extend(row(values, text, number) for values in data)
    return LongTable(rows, colWidths=[n * mm for n in widths], repeatRows=2, hAlign="LEFT",
                     spaceBefore=10, style=TableStyle([
        ("SPAN", (0, 0), (-1, 0)), ("LEFTPADDING", (0, 0), (-1, 0), 0),
        ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#E4F0ED")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 1), (-1, -1), 4), ("RIGHTPADDING", (0, 1), (-1, -1), 4),
        ("LINEBELOW", (0, 1), (-1, -1), .35, colors.HexColor("#CAD8DB")),
    ]))


def _period_pdf(story, title, dates, *, demo, fonts):
    stream = BytesIO()

    def footer(canvas, document):
        canvas.saveState()
        canvas.setFillColor(colors.HexColor("#445F67"))
        canvas.setFont(fonts["regular"], 8)
        x = document.leftMargin + 6  # SimpleDocTemplate's text frame inset
        canvas.drawString(x, 10 * mm, ("DEMO · " if demo else "") + title + "   /   " + dates)
        canvas.drawRightString(A4[0] - x, 10 * mm, str(document.page))
        canvas.restoreState()

    SimpleDocTemplate(stream, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=15 * mm, bottomMargin=18 * mm, title=title).build(story, onFirstPage=footer, onLaterPages=footer)
    return stream.getvalue()


def build_period_report_pdf(report, *, demo=False, language="zh", person_id=None):
    if language not in {"zh", "en"}:
        raise ValueError("Select Chinese or English.")
    if person_id is not None:
        return _build_allocation_statement(report, person_id, demo=demo, language=language)
    en = language == "en"
    fonts = _register_cjk_fonts()
    style = ParagraphStyle("period-report", fontName=fonts["regular"], fontSize=9, leading=14,
                           textColor=colors.HexColor("#17333A"))
    emphasis = ParagraphStyle("summary", parent=style, fontName=fonts["semibold"], fontSize=10, leading=15)
    heading = ParagraphStyle("section", parent=emphasis, fontSize=11, leading=16, spaceBefore=12,
                             spaceAfter=5, keepWithNext=True)
    title_style = ParagraphStyle("title", parent=emphasis, fontSize=18, leading=25, spaceAfter=4)
    note = ParagraphStyle("note", parent=style, textColor=colors.HexColor("#445F67"), spaceAfter=2)

    def p(text, selected=style):
        return Paragraph(escape(str(text)), selected)

    title = "Regular roster summary" if en else "常規週表總結"
    dates = _period_dates(report, english=en)
    coverage, minutes, points, supervisor_total, weeks = period_summary_metrics(report, language=language)
    story = [p(title, title_style), p("   ·   ".join((period_domain_label(report.source_domain, language=language),
                                                    dates, weeks)), note)]
    if demo:
        story.append(p("DEMO — Fictional data / 虛構示範資料", emphasis))
    if not report.published_week_count:
        story.append(p("No regular rosters were published for these weeks." if en else
                       "這段期間沒有已發布的常規週表。", emphasis))
    if report.fairness_ledger_balanced is False:
        story.append(p("Check the legacy records against the current team." if en else "舊制週表與現有名冊不符，請覆核。", emphasis))
    story.append(Table([
        [p(coverage, emphasis), p(minutes, ParagraphStyle("minutes", parent=emphasis, alignment=TA_RIGHT))],
        [p(supervisor_total), p(points, ParagraphStyle("points", parent=style, alignment=TA_RIGHT))],
    ], colWidths=[108 * mm, 67 * mm], hAlign="LEFT", spaceBefore=7, spaceAfter=4, style=TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEABOVE", (0, 0), (-1, 0), 1, colors.HexColor("#24726D")),
    ])))
    story.append(p(period_exclusions(report, language=language), note))
    story.append(p("Figures show scheduled duties, not attendance." if en else "以下為當值安排，並非出席紀錄。", note))
    if report.contributions:
        supervisor = supervisor_count_label(report, language=language)
        headings = ("Name", "Duties", "Points", "Minutes", supervisor) if en else ("姓名", "次數", "負擔分", "分鐘", supervisor)
        story.append(_period_table(headings, (
            (person.name, person.duty_count, person.workload_points, person.scheduled_minutes, person.assist_count)
            for person in report.contributions), (62, 23, 25, 26, 39),
            caption="Duties by person" if en else "各人當值安排", fonts=fonts, right=(1, 2, 3, 4)))
    if report.trend:
        headings = ("Week of", "Version", "People", "Min", "Median", "Max", "Spread", "Std. dev.") if en else (
            "週一日期", "版本", "人數", "最低", "中位數", "最高", "差距", "標準差")
        story.append(_period_table(headings, (
            (v.week_start, f"v{v.source_version}", len(v.cohort_ids), f"{v.minimum:g}", f"{v.median:g}",
             f"{v.maximum:g}", f"{v.spread:g}", f"{v.population_stddev:g}") for v in report.trend),
            (27, 18, 17, 20, 22, 20, 21, 30),
            caption="Cumulative workload (points)" if en else "累積當值負擔（分）", fonts=fonts, right=range(1, 8)))
    if any(person.allocations for person in report.contributions):
        story.append(_period_table(period_allocation_headings(language=language), (
            period_allocation_row(entry, language=language)
            for person in report.contributions for entry in person.allocations),
            (23, 24, 67, 24, 19, 18), caption="Scheduled duties" if en else "當值明細", fonts=fonts, right=(4, 5)))
    source_headings, sources = period_source_table(report, language=language)
    if sources:
        story.append(_period_table(source_headings, sources, (62, 29, 18, 27, 39),
            caption="Roster versions" if en else "更表版本", fonts=fonts, right=(2,)))
    story.append(p("How figures are calculated" if en else "統計方式", heading))
    story.extend(p(item, note) for item in period_scope_notes(report, language=language))
    content = _period_pdf(story, title, dates, demo=demo, fonts=fonts)
    return ServiceReportDownload(_filename(report, demo, "pdf"), content, "application/pdf")


def _build_allocation_statement(report, person_id, *, demo, language):
    """One reviewed person's scheduled allocations; signatures remain blank."""
    if type(person_id) is not str or not person_id:
        raise ValueError("Select a person from this reviewed period report.")
    person = next((item for item in report.contributions if item.person_id == person_id), None)
    if person is None:
        raise ValueError("The selected person is not part of this reviewed period report.")
    en = language == "en"
    fonts = _register_cjk_fonts()
    style = ParagraphStyle("allocation-statement", fontName=fonts["regular"], fontSize=9,
                           leading=14, textColor=colors.HexColor("#17333A"), wordWrap="CJK")
    title_style = ParagraphStyle("allocation-title", parent=style, fontName=fonts["semibold"], fontSize=16, leading=22, spaceAfter=10)
    def p(text, selected_style=style):
        return Paragraph(escape(str(text)), selected_style)
    title = "Scheduled Duty Hours Statement" if en else "當值安排時數紀錄"
    story = [p("Service Weave · 服事經緯"), p(title, title_style)]
    if demo:
        story.append(p("DEMO — Fictional data / 虛構示範資料"))
    dates = _period_dates(report, english=en)
    story.extend((p(period_domain_label(report.source_domain, language=language) + " · " + dates),
        p(("Chinese name: " if en else "中文姓名：") + person.name),
        p(("Scheduled duties: " if en else "已安排當值次數：") + str(person.duty_count))))
    hours, minutes = divmod(person.scheduled_minutes, 60)
    total = (f"{hours} h {minutes} min ({person.scheduled_minutes / 60:.2f} hours; {person.scheduled_minutes} minutes)"
             if en else f"{hours} 小時 {minutes} 分（{person.scheduled_minutes / 60:.2f} 小時；{person.scheduled_minutes} 分鐘）")
    story.append(p(("Scheduled allocation total: " if en else "按最終有效發布安排計算的編配時數：") + total))
    story.append(p("This is a schedule, not an attendance record. It certifies completed service only after attendance has been checked and both the Head Study Prefect and teacher have signed."
        if en else "本表列出當值安排，不是出席紀錄。核實出席並由首席及老師簽署後，方可作已完成服務的證明。"))
    story.append(p(("Minutes use the current time rules for legacy rosters." if en else "時數按舊制週表現行時段計算。")
        if report.source_domain == "legacy" else
        ("Times and locations follow the published roster." if en else "時段和地點以更表發布時的紀錄為準。")))
    names = tuple(dict.fromkeys(entry.published_name for entry in person.allocations))
    if names and names != (person.name,):
        story.append(p(("Names recorded in these publications: " if en else "這些發布版本記錄的姓名：") + " / ".join(names)))
    if person.allocations:
        story.append(_period_table(period_allocation_headings(language=language)[1:], (
            period_allocation_row(entry, language=language)[1:] for entry in person.allocations),
            (29, 76, 30, 20, 20), caption="Scheduled duties" if en else "當值明細", fonts=fonts, right=(3, 4)))
    else:
        story.append(p("No effective scheduled duty in this period." if en else "這段期間沒有當值安排。"))
    story.append(Spacer(1, 8 * mm))
    label = "Signature / date: ____________________" if en else "簽署／日期：____________________"
    signoff = Table([[p("Head Study Prefect check" if en else "首席導學風紀員核對"),
        p("Teacher-advisor verification" if en else "顧問老師核實")], [p(label), p(label)]],
        colWidths=[87.5 * mm, 87.5 * mm], rowHeights=[9 * mm, 16 * mm])
    signoff.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), .5, colors.HexColor("#B7C9CF")),
        ("INNERGRID", (0, 0), (-1, -1), .3, colors.HexColor("#B7C9CF")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story.append(signoff)
    content = _period_pdf(story, title, dates, demo=demo, fonts=fonts)
    suffix = sha256(person_id.encode("utf8")).hexdigest()[:12]
    filename = _filename(report, demo, "pdf").replace(".pdf", f"_Allocation_{language.upper()}_{suffix}.pdf")
    return ServiceReportDownload(filename, content, "application/pdf")


def period_scope_notes(report, *, language="zh"):
    en = language == "en"
    notes = [
        "Each week runs from Monday to Friday. Current and legacy rosters are counted separately." if en else
        "每週由星期一至五，現行及舊制週表分開統計。",
        "These figures describe scheduled duties. They do not measure attendance or performance." if en else
        "本表按當值安排統計，並非出席或表現紀錄。",
        "Weekly totals for fairness are recalculated from the records in effect today." if en else
        "各週的累積負擔按目前生效的紀錄重新計算。",
    ]
    if report.source_domain == "dated":
        notes.extend((
            "Staffing and minutes use the published roster. Closed days, closed duties and approved exemptions are listed separately and excluded from required duties." if en else
            "人手及時數以發布時的更表為準。整日停開、崗位停開及已批准不安排的席位另列，不計入所需人次。",
            "Cumulative points include the starting balance and regular duties up to each Friday, including custom rosters that follow regular rules. Duties recorded as missed are deducted." if en else
            "累積負擔包括起始分數和截至各星期五的常規當值。採用常規規則的自訂更表按實際日期計入，已記錄未當值的安排會扣除。",
            "The starting balance includes manual adjustments and legacy records, including later corrections." if en else
            "起始分數包括手動調整及舊制紀錄，亦會反映其後的更正。",
        ))
    else:
        notes.append("Points include the original starting balance and net changes on legacy rosters still in effect. Minutes follow the current time rules for legacy rosters." if en else
                     "分數包括原有起始分數及仍然生效的舊制週表的淨變動。時數按舊制週表現行時段計算。")
    notes.append(("Practice figures use the current sample team." if en else "演示資料按目前的模擬名單統計。")
        if "practice_current_directory_not_historical_cohort" in report.note_codes else
        ("Past team size is estimated from the dates of entry and updates in the directory and current membership status." if en else
         "各週人數按名冊的建立日期、在隊狀態及更新時間估算。"))
    if report.fairness_ledger_balanced is not None:
        if en:
            notes.append("Legacy records (current team) · " + ("Balanced" if report.fairness_ledger_balanced else "Review required"))
        else:
            notes.append("舊制週表與現有名冊核對 · " + ("相符" if report.fairness_ledger_balanced else "需要覆核"))
    return tuple(notes)
