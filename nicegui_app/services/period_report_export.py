"""Preview/PDF/JSON share one captured period-report DTO, never another read."""
from dataclasses import asdict
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
import json
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from nicegui_app.services.period_report import PeriodSummaryReport
from nicegui_app.services.roster_export import _register_cjk_fonts
from nicegui_app.services.service_report_export import ServiceReportDownload, report_dates_label, report_duty_label


def period_domain_label(domain, *, language):
    if domain == "dated":
        return "Published rosters" if language == "en" else "已發布更表"
    return "Legacy week records" if language == "en" else "舊制週表帳本"


def period_version_label(dates, version, status, *, language):
    states = {"published": ("已發布", "Published"), "withdrawn": ("已撤回", "Withdrawn"),
              "draft": ("草稿", "Draft")}
    return f"{report_dates_label(dates[0], dates[-1])} · v{version} · {states[status][language == 'en']}"


def period_fairness_source_label(source, *, language):
    kind = {"weekly": ("常規週表", "Regular roster"), "custom": ("自訂更表", "Custom roster"),
            "legacy": ("舊制週表", "Legacy roster")}[source.kind][language == "en"]
    return f"{kind} · {period_version_label(source.actual_dates, source.version, source.status, language=language)}"


def period_allocation_version(entry, *, language):
    return f"v{entry.source_version}"


def period_allocation_label(entry, *, language):
    place = entry.published_location or report_duty_label(entry.business, entry.room)
    duration = f"{entry.minutes} min" if language == "en" else f"{entry.minutes} 分鐘"
    version = period_allocation_version(entry, language=language)
    return f"{entry.published_name} · {entry.duty_date} · {place} · {entry.start}–{entry.end} · {duration} · {version}"


def _period_dates(report, *, english):
    if report.period_start is None or report.period_end is None:
        return "All available weeks" if english else "全部可用週次"
    return report_dates_label(report.period_start, report.period_end)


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
    return f"ServiceWeave_{'DEMO_' if demo else ''}Period_{report.source_domain}_{report.period_start}_{report.period_end}.{extension}"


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
        f"Scheduled ordinary workload {report.workload_points:g} points" if en else f"已安排負擔 {report.workload_points:g} 分",
        (f"{supervisor} · {report.assist_filled_count} of {report.assist_required_count} required duties assigned"
         if en else f"{supervisor} · 已安排 {report.assist_filled_count}/{report.assist_required_count} 人次"),
        f"Published weeks {report.published_week_count}" if en else f"已發布週次 {report.published_week_count} 週",
    )


def build_period_report_pdf(report, *, demo=False, language="zh", person_id=None):
    if language not in {"zh", "en"}:
        raise ValueError("Select Chinese or English.")
    if person_id is not None:
        return _build_allocation_statement(report, person_id, demo=demo, language=language)
    en = language == "en"
    fonts = _register_cjk_fonts()
    style = ParagraphStyle("period-report", fontName=fonts["regular"], fontSize=9, leading=14,
                           textColor=colors.HexColor("#17333A"), wordWrap="CJK")
    def p(text):
        return Paragraph(escape(str(text)), style)
    title = "Regular roster summary" if en else "常規週表總結"
    story = [p(title), Spacer(1, 3 * mm),
             p(period_domain_label(report.source_domain, language=language) + " · " +
               (("Weeks starting " if en else "週一日期 ") if report.period_start is not None and report.period_end is not None else "") +
               _period_dates(report, english=en))]
    if demo:
        story.append(p("DEMO — Fictional data / 虛構示範資料"))
    story.extend(p(metric) for metric in period_summary_metrics(report, language=language))
    story.extend(p(note) for note in period_scope_notes(report, language=language))
    story.append(p(period_exclusions(report, language=language)))
    supervisor = supervisor_count_label(report, language=language)
    headings = ("Name", "Duties", "Points", "Minutes", supervisor) if en else ("姓名", "次數", "負擔分", "分鐘", supervisor)
    rows = [[p(item) for item in headings]] + [[p(person.name), p(person.duty_count), p(person.workload_points),
        p(person.scheduled_minutes), p(person.assist_count)] for person in report.contributions]
    table = Table(rows, colWidths=[76 * mm, 24 * mm, 28 * mm, 25 * mm, 25 * mm], repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E4F0ED")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LINEBELOW", (0, 0), (-1, -1), .3, colors.HexColor("#B7C9CF"))]))
    story.extend((Spacer(1, 3 * mm), table, Spacer(1, 3 * mm), p("Roster sources" if en else "更表來源")))
    for source in report.sources:
        story.append(p(period_version_label(source.dates, source.version, source.status, language=language)))
    story.append(p("Cumulative fairness sources" if en else "累積公平來源"))
    for source in report.fairness_sources:
        story.append(p(period_fairness_source_label(source, language=language)))
    story.append(p("Current-restated fairness trend" if en else "依目前有效來源重算的公平趨勢"))
    for point in report.trend:
        stats = (f"{len(point.cohort_ids)} people · min {point.minimum:g} · median {point.median:g} · max {point.maximum:g} · "
                 f"spread {point.spread:g} · standard deviation {point.population_stddev:g}") if en else (
                 f"{len(point.cohort_ids)} 人 · 最低 {point.minimum:g} · 中位 {point.median:g} · 最高 {point.maximum:g} · "
                 f"差距 {point.spread:g} · 標準差 {point.population_stddev:g}")
        story.append(p(f"{point.week_start} · v{point.source_version} · {stats}"))
    # Allocation rows are the exact same captured facts used in the preview/JSON.
    for person in report.contributions:
        for entry in person.allocations:
            story.append(p(period_allocation_label(entry, language=language)))
    stream = BytesIO()
    SimpleDocTemplate(stream, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=15 * mm, bottomMargin=15 * mm, title=title).build(story)
    return ServiceReportDownload(_filename(report, demo, "pdf"), stream.getvalue(), "application/pdf")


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
    title_style = ParagraphStyle("allocation-title", parent=style, fontSize=16, leading=22, spaceAfter=10)
    def p(text, selected_style=style):
        return Paragraph(escape(str(text)), selected_style)
    title = "Scheduled Duty Hours Statement" if en else "當值安排時數紀錄"
    story = [p("Service Weave · 服事經緯"), p(title, title_style)]
    if demo:
        story.append(p("DEMO — Fictional data / 虛構示範資料"))
    story.extend((p(period_domain_label(report.source_domain, language=language)),
        p(("Inclusive week starts · " if en else "包含起迄週（星期一） · ") + _period_dates(report, english=en)),
        p(("Chinese name: " if en else "中文姓名：") + person.name),
        p(("Scheduled duties: " if en else "已安排當值次數：") + str(person.duty_count))))
    hours, minutes = divmod(person.scheduled_minutes, 60)
    total = (f"{hours} h {minutes} min ({person.scheduled_minutes / 60:.2f} hours; {person.scheduled_minutes} minutes)"
             if en else f"{hours} 小時 {minutes} 分（{person.scheduled_minutes / 60:.2f} 小時；{person.scheduled_minutes} 分鐘）")
    story.append(p(("Scheduled allocation total: " if en else "按最終有效發布安排計算的編配時數：") + total))
    story.append(p("This is a calculation of scheduled allocations, not an attendance record. It becomes evidence of completed service only after actual attendance is checked and the blank Head/Teacher sign-off below is completed."
        if en else "此文件只計算已編排安排，不是出席紀錄。只有在核對實際出席，並完成下方首席及老師的空白核實簽署後，方可作已完成服務證明。"))
    story.append(p(("Minutes use the reviewed legacy report's current-policy times." if en else "分鐘沿用這份舊制報告核對時的時間規則。")
        if report.source_domain == "legacy" else
        ("Minutes, rooms and times use the saved publication details in this reviewed report." if en else "分鐘、房間及時段沿用本次核對版本的發布紀錄。")))
    names = tuple(dict.fromkeys(entry.published_name for entry in person.allocations))
    if names and names != (person.name,):
        story.append(p(("Names recorded in these publications: " if en else "這些發布版本記錄的姓名：") + " / ".join(names)))
    headings = ("Date", "Duty / Location", "Time", "Minutes", "Version") if en else (
        "日期", "崗位／地點", "時段", "分鐘", "版本")
    rows = [[p(label) for label in headings]]
    for entry in person.allocations:
        rows.append([p(entry.duty_date), p(entry.published_location or report_duty_label(entry.business, entry.room)),
            p(f"{entry.start}–{entry.end}"), p(entry.minutes),
            p(period_allocation_version(entry, language=language))])
    if not person.allocations:
        rows.append([p("No effective scheduled duty in this reviewed period." if en else "本次核對期間沒有當值安排。"), "", "", "", ""])
    table = Table(rows, colWidths=[25 * mm, 66 * mm, 31 * mm, 20 * mm, 38 * mm],
                  repeatRows=1, hAlign="LEFT")
    commands = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E4F0ED")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LINEBELOW", (0, 0), (-1, -1), .3, colors.HexColor("#B7C9CF"))]
    if not person.allocations:
        commands.append(("SPAN", (0, 1), (-1, 1)))
    table.setStyle(TableStyle(commands))
    story.extend((Spacer(1, 4 * mm), table))
    story.append(Spacer(1, 8 * mm))
    label = "Signature / date: ____________________" if en else "簽署／日期：____________________"
    signoff = Table([[p("Head Study Prefect check" if en else "首席導學風紀員核對"),
        p("Teacher-advisor verification" if en else "顧問老師核實")], [p(label), p(label)]],
        colWidths=[90 * mm, 90 * mm], rowHeights=[9 * mm, 16 * mm])
    signoff.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), .5, colors.HexColor("#B7C9CF")),
        ("INNERGRID", (0, 0), (-1, -1), .3, colors.HexColor("#B7C9CF")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story.append(signoff)
    stream = BytesIO()
    def footer(canvas, document):
        canvas.saveState()
        canvas.setFont(fonts["regular"], 8)
        canvas.drawString(15 * mm, 8 * mm, ("DEMO · " if demo else "") + title)
        canvas.drawRightString(195 * mm, 8 * mm, str(document.page))
        canvas.restoreState()
    SimpleDocTemplate(stream, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=15 * mm, bottomMargin=18 * mm, title=title).build(story, onFirstPage=footer, onLaterPages=footer)
    suffix = sha256(person_id.encode("utf8")).hexdigest()[:12]
    filename = _filename(report, demo, "pdf").replace(".pdf", f"_Allocation_{language.upper()}_{suffix}.pdf")
    return ServiceReportDownload(filename, stream.getvalue(), "application/pdf")


def period_scope_notes(report, *, language="zh"):
    en = language == "en"
    notes = [
        "Inclusive Monday week selection; whole regular weeks only. Not attendance or performance." if en else
        "起迄均選星期一，包含所選完整常規週；不代表出席或績效。",
        "Dated and legacy source records are separate; their totals are not added." if en else
        "日期制與舊制來源分開核對，不將兩份總數相加。",
        "Fairness is restated from current effective records, not a historical as-of register." if en else
        "公平趨勢按目前有效來源重算，不是當時名冊或當時畫面的歷史快照。",
    ]
    if report.source_domain == "dated":
        notes.append("The trend adds ordinary assignments through each Friday to the manual and legacy baseline, including weekly-profile custom dates. Recorded non-service is excluded from the trend. Coverage and scheduled minutes reflect the issued roster." if en else
            "趨勢按人工及舊制基準，加上截至各週五的普通安排，並按實際日期納入普通規則自訂表。已記錄未當值的安排會從趨勢扣除。人手安排率及已安排時數按發布更表計算。")
        notes.append("The current baseline can include later legacy adjustments; this is not a dated-only historical accumulation." if en else
            "目前基準可能包含較後的舊制調整；此圖不是日期制單獨的歷史累積。")
        notes.append("Minutes use the published times; closed dates, closed duties and approved unavailable positions are excluded from required duties and listed separately." if en else
            "時數按發布時的時段計算；停開日期、停開崗位及已批准不安排的當值不計入所需人次，另列數目。")
    else:
        notes.append("Legacy trend = raw manual anchor + net ledger of currently published legacy weeks; minutes use current legacy policy." if en else
            "舊制趨勢＝原始人工基準＋目前仍發布週表的淨帳本；分鐘沿用舊制目前時間規則。")
    notes.append(("Practice uses the current synthetic directory, not a historical cohort." if en else
        "演練只使用目前合成名冊，不宣稱歷史人員範圍。") if "practice_current_directory_not_historical_cohort" in report.note_codes else
        ("Cohort uses the original created/active/updated timestamp heuristic; it is not exact historic membership." if en else
        "人員範圍沿用原建立／啟用／更新時間推估，不宣稱精確歷史隊籍。"))
    if report.fairness_ledger_balanced is not None:
        if en:
            notes.append("Legacy records (current team) · " + ("Balanced" if report.fairness_ledger_balanced else "Review required"))
        else:
            notes.append("舊制週表與現有名冊核對 · " + ("相符" if report.fairness_ledger_balanced else "需要覆核"))
    return tuple(notes)
