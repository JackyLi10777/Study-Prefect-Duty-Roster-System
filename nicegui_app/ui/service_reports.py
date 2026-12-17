"""On-demand, actual-date service reports from one reviewed publication snapshot."""
from nicegui_app.ui.date_display import date_range_text, history_time_text
from datetime import date, datetime, timedelta
from unicodedata import normalize
from zoneinfo import ZoneInfo

from nicegui_app.ui.person_labels import person_options
from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
from nicegui import ui
from nicegui.element import Element
from nicegui_app.access_context import AccessMode
from roster_core.service_minutes import REPORT_MODES

from nicegui_app.services.service_report_export import (
    build_service_report_json, build_service_report_pdf, duration_text, published_names, report_date_range, report_scope_label,
    service_options, service_source_version_labels,
)
from nicegui_app.ui.downloads import deliver_generated_download, single_use_download_script
from nicegui_app.ui.components import native_dialog
from nicegui_app.ui.export_appearance import AppearanceInput, ExportAppearanceEditor
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.page_access import is_demo_export
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _render_responsive_table, _run_with_progress
from nicegui_app.ui.lazy_sections import ResponsiveTabs, lazy_expansion, render_lazy_tab


def L(zh, en):
    return en if current_locale() == "en" else zh


def _deliver_report_output(output, *, member):
    if member:
        ticket, filename, media_type = output
        ui.run_javascript(single_use_download_script('/api/generated-download/' + ticket.token,
            filename, L("下載未完成，請核對登入與報表來源後重試。", "Download did not complete; check your session and report source."),
            expected_media_type=media_type))
        return True
    return deliver_generated_download(output.content, output.filename, media_type=output.media_type)


class ReportPdfPreview(Element, component="report_pdf_preview.js"):
    def __init__(self, url, filename, *, page_label=None, zoomable=False):
        super().__init__()
        self._props.update(url=url, filename=filename, english=current_locale() == "en", pageLabel=page_label, zoomable=zoomable)


def _show_report_pdf(output, title):
    ticket, filename, media_type = output
    if media_type != "application/pdf":
        raise ValueError("Expected an issued PDF.")
    with native_dialog(title=title, description="", test_id="report-pdf-dialog") as dialog:
        dialog.classes("sy-report-pdf-dialog")
        close_label = L("關閉預覽", "Close preview")
        ui.button(icon="close", on_click=lambda: dialog.run_method("close")).props(
            f'flat round aria-label="{attr(close_label)}" title="{attr(close_label)}" data-testid=report-pdf-close')
        ReportPdfPreview("/api/generated-download/" + ticket.token, filename, zoomable=True).classes("w-full")
    dialog.on("close", dialog.delete)
    dialog.run_method("showModal")


def render_service_reports(workflow, *, pdf_preview=False):
    """Retain each report's distinct scope, inputs and captured preview."""
    ui.add_css("""
    .sy-service-report {width:100%;max-width:64rem;margin:0 auto;gap:1rem}
    .sy-service-report .q-btn {min-height:44px;white-space:normal;text-transform:none}
    .sy-service-report input {font-size:16px;min-width:0}
    .sy-service-report input[type=radio] {accent-color:var(--sy-role-action)}
    .sy-service-report .q-field {min-width:0;max-width:100%}
    .sy-fairness-filters {display:grid;width:100%;gap:.75rem;grid-template-columns:repeat(2,minmax(0,1fr))}
    .sy-fairness-filters .q-field {width:100%}
    .sy-fairness-filters > :first-child {grid-column:1/-1}
    .sy-fairness-tools {display:flex;align-items:center;flex-wrap:wrap;gap:.25rem .75rem;width:100%}
    .sy-fairness-tools [data-testid=service-fairness-retry] {margin-inline-start:auto}
    .sy-service-report [data-testid=service-fairness-panel] {container-type:inline-size}
    @container (min-width:32rem) {
        .sy-fairness-filters {grid-template-columns:minmax(12rem,2fr) repeat(2,minmax(8rem,1fr))}
        .sy-fairness-filters > :first-child {grid-column:auto}
    }
    @container (max-width:18rem) {
        .sy-fairness-filters {grid-template-columns:minmax(0,1fr)}
    }
    .sy-service-report .sy-period-search {border:1px solid var(--sy-control-boundary);background:var(--sy-surface);
      color:var(--sy-ink);font:inherit;min-height:44px;padding:.5rem .75rem;max-width:100%;width:min(100%,22rem);
      border-radius:var(--sy-radius-control)}
    .sy-period-search:focus-visible {outline:2px solid var(--sy-role-action);outline-offset:2px}
    .sy-period-search::placeholder {color:var(--sy-muted);opacity:1}
    .sy-service-report .sy-period-allocations table {min-width:46rem;table-layout:fixed}
    .sy-period-allocations thead th:first-child {width:7rem}
    .sy-period-allocations thead th:nth-child(2) {width:6.75rem}
    .sy-period-allocations thead th:nth-child(4) {width:8rem}
    .sy-period-allocations thead th:nth-child(n+5) {width:6.5rem}
    .sy-period-allocations td:is(:nth-child(2),:nth-child(4)) {white-space:nowrap;font-variant-numeric:tabular-nums}
    .sy-service-report .sy-period-allocations[hidden],.sy-period-allocations tr[hidden] {display:none}
    .sy-service-report details.sy-period-section>summary:not(.trial-navigation-group-title) {
      border:0;border-radius:0;padding-inline-start:0;font-weight:600}
    .sy-period-section>*+* {margin-top:.625rem}
    .sy-service-report .sy-responsive-table--wide :is(thead th,.sy-table-number),
    .sy-period-sources :is(th,td) {white-space:nowrap;font-variant-numeric:tabular-nums}
    .sy-service-report .sy-responsive-table--wide tr>:first-child {min-width:5rem}
    .sy-service-report .sy-responsive-table--wide th:has(.sy-table-sort):first-child {min-width:7rem}
    .sy-service-report .sy-responsive-table--wide .sy-table-number .sy-table-sort-icon {order:-1}
    @media (max-width:38rem) {
      .sy-service-report .sy-responsive-table--wide table {min-width:100%}
      .sy-service-report .sy-period-statistics table {font-size:.875rem}
      .sy-service-report .sy-responsive-table--wide tr>:first-child {min-width:auto}
      .sy-service-report .sy-responsive-table--wide th:has(.sy-table-sort):first-child {min-width:calc(4.5rem + 1px)}
      .sy-service-report .sy-responsive-table--wide :is(td,th:not(:has(.sy-table-sort))) {padding-inline:.25rem}
      .sy-service-report .sy-responsive-table--wide thead th {font-size:.875rem;line-height:1.25;overflow-wrap:normal}
      .sy-service-report .sy-responsive-table--wide .sy-table-sort {
        padding-inline:.25rem;gap:.125rem;min-width:44px;text-align:inherit;white-space:normal}
    }
    @media (max-width:31rem) {
      .sy-service-report .sy-responsive-table--wide th .sy-table-sort {
        flex-direction:column;align-items:stretch;justify-content:center;gap:0;padding-block:.25rem}
      .sy-service-report .sy-responsive-table--wide .sy-table-sort .sy-table-sort-icon {order:1;line-height:1}
    }
    .sy-period-sources tr>:first-child {min-width:8.25rem;max-width:9rem;white-space:normal;overflow-wrap:normal}
    .sy-service-report .sy-period-trend {height:14rem}
    .sy-period-trend svg text {fill:var(--sy-ink);font-family:inherit;font-variant-numeric:tabular-nums}
    .sy-service-report .sy-hours-order {width:11.5rem}
    .sy-service-report .sy-hours-list {max-height:min(36rem,66vh)}
    .sy-service-report .sy-hours-list table {table-layout:fixed;min-width:min(100%,17rem)}
    .sy-service-report .sy-hours-list thead th:first-child {width:38%}
    .sy-service-report .sy-hours-list :is(td,th) {padding-inline:clamp(.375rem,2vw,.65rem)}
    .sy-report-dates {display:grid;width:100%;gap:.75rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr))}
    .sy-period-totals {display:grid;width:100%;margin:0;column-gap:2rem;row-gap:.35rem;
        grid-template-columns:repeat(auto-fit,minmax(min(100%,17.5rem),1fr));font-variant-numeric:tabular-nums}
    .sy-period-totals>div {display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:0 .75rem}
    .sy-period-totals dd {margin:0 0 0 auto;font-weight:600}
    .sy-period-totals>div:first-child {font-size:1.125rem;font-weight:600}
    .sy-service-report .q-expansion-item {width:100%;min-width:0}
    .sy-service-report .q-item {min-width:0}
    .sy-service-report .q-item__label {overflow-wrap:anywhere}
    .workbench-controls dialog.sy-report-pdf-dialog {width:min(880px,calc(100% - 24px))}
    .sy-service-report [role=status]:empty,.sy-service-report .sy-report-options:empty {display:none}
    .sy-service-report .sy-report-options {display:flex;align-items:center;flex-wrap:wrap;gap:8px 16px}
    .sy-service-report .sy-report-options .q-expansion-item {width:auto;flex:1 1 14rem}
    .sy-service-report .sy-report-options .q-expansion-item--expanded {flex-basis:100%}
    .workbench-controls .sy-report-pdf-dialog>.sy-dialog {
      display:grid;grid-template-columns:minmax(0,1fr) auto;
      max-width:none;padding:clamp(12px,3vw,24px);gap:8px;grid-template-rows:auto minmax(0,1fr)
    }
    .sy-report-pdf-dialog .sy-dialog-title {align-self:center}
    .sy-report-pdf-dialog .sy-dialog-content {display:contents}
    .sy-report-pdf-dialog [data-testid=report-pdf-close] {grid-row:1;grid-column:2;width:44px;min-width:44px;padding:0}
    .sy-report-pdf-dialog .sy-report-pdf-view {grid-column:1/-1;align-self:stretch;min-height:0;min-width:0;overflow:auto;overscroll-behavior:contain}
    @media(min-height:32rem) {
      .sy-report-pdf-dialog .sy-report-pdf-view {display:flex;flex-direction:column}
      .sy-report-pdf-dialog .sy-report-pdf-sheet {min-height:10rem}
    }
    .sy-report-pdf-dialog .sy-report-pdf-sheet {overflow:auto;overscroll-behavior-x:contain}
    .sy-report-pdf-dialog .sy-report-pdf-sheet:focus-visible {outline-offset:-3px !important}
    .sy-report-pdf-dialog .sy-report-pdf-sheet.is-enlarged .sy-report-pdf-page {width:62rem;max-width:none}
    .sy-report-pdf-dialog a.sy-report-pdf-download {text-decoration:none}
    .sy-report-pdf-actions {display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap;margin-bottom:12px}
    .sy-report-pdf-page {display:block;width:min(100%,46rem);height:auto;margin:0 auto;border:1px solid var(--sy-line);background:#fff}
    """)
    with ui.column().classes("sy-service-report w-full").props("data-testid=service-report"):
        with ResponsiveTabs(value="hours").classes("w-full sy-task-tabs").props(
                "data-testid=service-task-navigation") as tabs:
            ui.tab("hours", label=L("服務時數", "Service hours"), icon="schedule").props(
                "data-testid=service-task-hours")
            ui.tab("fairness", label=L("公平負擔", "Fairness load"), icon="balance").props(
                "data-testid=service-fairness")
            ui.tab("period", label=L("期間總結與趨勢", "Summary & trends"), icon="insights").props(
                "data-testid=service-period")
        with ui.tab_panels(tabs, value="hours", animated=False, keep_alive=True).classes("w-full bg-transparent"):
            with ui.tab_panel("hours").classes("px-0").props("data-testid=service-hours-panel"):
                if pdf_preview:
                    _render_service_hours(workflow, pdf_preview=True)
                else:
                    _render_service_hours(workflow)
            with ui.tab_panel("fairness").classes("px-0").props("data-testid=service-fairness-panel") as fairness:
                ui.label(L("按已發布的有效安排及人工基準計分。分數不代表服務分鐘，也不受服務時數的日期範圍影響。",
                    "Scores use current published duties and manual adjustments. They are independent of service minutes and the hours report’s date range.")).classes(
                        "text-sm").props("data-testid=service-fairness-scope")
                fairness_status = ui.label().props("role=status aria-live=polite data-testid=service-fairness-status")
                with ui.element("div").classes("sy-fairness-filters") as fairness_filters:
                    search = ui.input(L("搜尋姓名或班別", "Search by name or class")).props(
                        "outlined clearable debounce=150 autocomplete=off data-testid=service-fairness-search")
                    form_filter = ui.select({}, label=L("年級", "Form")).props("outlined data-testid=service-fairness-form")
                    class_filter = ui.select({}, label=L("班別", "Class")).props("outlined data-testid=service-fairness-class")
                fairness_filters.set_visibility(False)
                with ui.element("div").classes("sy-fairness-tools"):
                    match_status = ui.label().props("role=status aria-live=polite data-testid=service-fairness-matches")
                    clear = ui.button(L("清除篩選", "Clear filters")).props("flat no-caps data-testid=service-fairness-clear")
                    clear.set_visibility(False)
                    retry = ui.button(L("重新核對", "Recheck"), icon="refresh").props(
                        "outline no-caps data-testid=service-fairness-retry")
                    retry.set_visibility(False)
                fairness_rows = ui.column().classes("w-full").props("data-testid=service-fairness-result")
                checked_at = ui.label().classes("text-sm").props("data-testid=service-fairness-checked-at")
            render_lazy_tab(tabs, "period", lambda: _render_period_summary(workflow, pdf_preview=pdf_preview))
        state = {"loaded": False, "busy": False, "rows": []}

        def draw_fairness_table(rows):
            fairness_rows.clear()
            with fairness_rows:
                _render_responsive_table(rows=rows, columns=[
                    {"field": "nameZh", "label": L("姓名", "Name"), "sort_by": "nameZh", "sort_locale": "zh-u-co-pinyin"},
                    {"field": "className", "label": L("班別", "Class"), "sort_by": "className"},
                    {"field": "historyWeight", "label": L("負擔", "Load"), "align": "right",
                     "sort_by": "historyWeight", "sort_type": "number"},
                    {"field": "historyDuties", "label": L("次數", "Duties"), "align": "right",
                     "sort_by": "historyDuties", "sort_type": "number"},
                ], label=L("公平負擔", "Fairness load"), classes="sy-responsive-table--wide",
                    test_id="service-fairness-table")

        def search_key(value):
            return "".join(normalize("NFKC", value or "").casefold().split())

        def show_fairness_rows(_=None):
            if not state["loaded"]:
                return
            query = search_key(search.value)
            rows = state["rows"]
            matches = [index for index, row in enumerate(rows)
                       if (not form_filter.value or row.get("form") == form_filter.value)
                       and (not class_filter.value or row.get("className") == class_filter.value)
                       and (not query or query in search_key(row.get("nameZh")) or query in search_key(row.get("className")))]
            clear.set_visibility(bool(rows and (query or form_filter.value or class_filter.value)))
            fairness_rows.set_visibility(bool(matches))
            if not rows:
                match_status.set_text(L("暫時沒有在隊風紀。", "There are no active prefects yet."))
                return
            match_status.set_text(
                L(f"顯示 {len(matches)} 人", f"{len(matches)} shown") if matches else
                L("沒有符合篩選條件的風紀。", "No prefects match these filters."))
            if not fairness_rows.client.has_socket_connection:
                return
            # Sorting moves rows in the browser. Match their original positions without rebuilding the table.
            ui.run_javascript(f"""
                const region = getElement({fairness_rows.id}).querySelector('[data-testid="service-fairness-table"]');
                const visible = new Set({matches});
                for (const row of region.querySelectorAll('tbody tr')) {{
                    row.hidden = !visible.has(Number(row.dataset.syTableOrder));
                }}
                region.scrollTop = 0;
            """)

        def clear_filters():
            search.set_value("")
            form_filter.set_value("")
            class_filter.set_value("")
            search.run_method("focus")

        clear.on_click(clear_filters)
        for control in (search, form_filter, class_filter):
            control.on_value_change(show_fairness_rows)

        async def load_fairness(event=None, *, refresh=False):
            selected = event.value if event is not None else tabs.value
            if selected != "fairness" or (state["loaded"] and not refresh) or state["busy"] or fairness.is_deleted:
                return
            state["busy"] = True
            retry.disable()
            fairness_status.set_text(L("正在核對公平負擔…", "Checking fairness load…"))
            try:
                rows = await _run_with_progress(workflow.fairness_rows, title_key="progress_summary_report_title",
                    working_key="progress_summary_report_working", icon="balance", success_feedback=False)
                if fairness.is_deleted:
                    return
                if rows is _OPERATION_FAILED:
                    fairness_status.set_text(
                        L("未能載入最新資料，仍顯示上次核對的結果。", "Could not refresh. The previous results are still shown.")
                        if state["loaded"] else L("未能載入公平負擔，請重新核對。", "Could not load fairness data. Try again."))
                    retry.set_visibility(True)
                    return
                state["loaded"] = False
                if rows != state["rows"]:
                    draw_fairness_table(rows)
                    state["rows"] = rows
                for control, key, all_label in (
                    (form_filter, "form", L("所有年級", "All forms")),
                    (class_filter, "className", L("所有班別", "All classes")),
                ):
                    values = sorted({str(row[key]) for row in rows if row.get(key)})
                    options = {"": all_label, **{value: value for value in values}}
                    control.set_options(options, value=control.value if control.value in options else "")
                fairness_filters.set_visibility(bool(rows))
                state["loaded"] = True
                show_fairness_rows()
                checked_at.set_text(L("上次成功核對：", "Last successful check: ") + history_time_text(datetime.now().astimezone()))
                fairness_status.set_text("")
            finally:
                state["busy"] = False
                retry.set_visibility(True)
                retry.enable()

        tabs.on_value_change(load_fairness)
        retry.on_click(lambda: load_fairness(refresh=True))


def _render_period_totals(report, *, language):
    from nicegui_app.services.period_report_export import supervisor_count_label

    na = L("不適用", "N/A")

    def assigned(count, required):
        return f"{count:,} / {required:,}" if required else na

    with ui.element("dl").classes("sy-period-totals"):
        for label, value in (
            (L("人手安排率", "Staffing rate"), na if report.coverage_rate is None else f"{report.coverage_rate:.2f}%"),
            (L("已安排／所需人次", "Assigned / required"), assigned(report.active_assignment_count, report.recorded_slot_count)),
            (supervisor_count_label(report, language=language), assigned(report.assist_filled_count, report.assist_required_count)),
            (L("已安排當值", "Scheduled time"), L(f"{report.scheduled_minutes:,} 分鐘", f"{report.scheduled_minutes:,} min")),
            (L("已安排負擔", "Scheduled workload"), L(f"{report.workload_points:g} 分", f"{report.workload_points:g} pts")),
            (L("已發布週數", "Published weeks"), f"{report.published_week_count:,}"),
        ):
            with ui.element("div"):
                with ui.element("dt"):
                    ui.label(label)
                with ui.element("dd"):
                    ui.label(value)


def _render_coverage_issues(report, *, language, exclusions):
    from nicegui_app.ui.roster_tasks import detail_destination

    issues = report.coverage_issues
    if not issues:
        return
    labels = {"vacant": L("空缺", "Vacant"), "day_closed": L("整日停開", "Day closed"),
        "business_closed": L("崗位停開", "Duty closed"), "unavailable": L("已批准不安排", "Approved unavailable")}
    cross_year = report.period_start.year != (report.period_end + timedelta(days=4)).year
    rows = []
    for index, issue in enumerate(issues):
        day = issue.duty_date
        date_label = f"{day.day}/{day.month}" + (f"/{day.year}" if cross_year else "")
        duty = issue.location if language == "en" else issue.location_zh
        rows.append(dict(id=index, date=date_label, duty=duty, version=f"v{issue.source_version}",
            url=detail_destination(issue.source_id), link_label=L(
                f"開啟 {date_label} 的現行更表（新分頁）", f"Open the current roster for {date_label} in a new tab"),
            location=f"{duty} · {issue.start}–{issue.end}",
            state=issue.state, status=labels[issue.state], count=issue.count))
    vacancies = report.vacant_slot_count
    excluded = report.day_closed_count + report.business_closed_count + report.unavailable_count
    title = (L(f"空缺及停開安排（{vacancies} 個空缺）", f"Vacancies and closures ({vacancies} vacant)")
             if vacancies else L(f"停開或不安排（{excluded} 席）", f"Excluded duties ({excluded})"))
    with ui.expansion(title, icon="event_busy").classes("w-full").props("data-testid=period-coverage-details"):
        ui.label(exclusions).classes("text-sm")
        options = {"all": L("全部", "All"), "vacant": labels["vacant"], "closed": L("停開或不安排", "Excluded")}
        duties = sorted({row["duty"] for row in rows})
        with ui.row().classes("w-full flex-wrap gap-3"):
            selected = ui.select(options, label=L("狀態", "Status"), value="vacant" if vacancies else "closed").classes(
                "w-48 max-w-full").props("outlined data-testid=period-coverage-filter")
            duty_filter = ui.select({"": L("所有崗位及地點", "All duties and locations"),
                                     **{duty: duty for duty in duties}}, label=L("崗位及地點", "Duty and location"),
                                    value="", with_input=True).classes("sy-choice-wrap grow basis-48 min-w-0 max-w-full").props(
                "outlined data-testid=period-coverage-duty", remove="hide-selected fill-input")
        status = ui.label().props("role=status aria-live=polite data-testid=period-coverage-status")
        table = ui.table(columns=[
            dict(name="date", field="date", label=L("日期", "Date"), align="left",
                style="white-space:nowrap"),
            dict(name="location", field="location", label=L("崗位及時段", "Duty and time"), align="left"),
            dict(name="status", field="status", label=L("狀態及人次", "Status and count"), align="left",
                style="white-space:nowrap", headerStyle="white-space:nowrap"),
        ], rows=[], row_key="id", pagination=10).classes("sy-table w-full").props(
            f'flat bordered dense wrap-cells rows-per-page-label="{attr(L("每頁顯示", "Rows per page"))}" '
            'data-testid=period-coverage-table')
        table.props(':pagination-label="(first,last,total) => first + \'–\' + last + \' / \' + total"')
        table.add_slot("body-cell-date", """<q-td :props="props">
            <a :href="props.row.url" :aria-label="props.row.link_label" target="_blank" rel="noopener"
                class="inline-flex min-h-11 flex-col justify-center">
                <span>{{ props.value }}</span>
                <span class="text-xs">{{ props.row.version }}</span>
            </a>
        </q-td>""")
        table.add_slot("body-cell-status", """<q-td :props="props">
            <div>{{ props.value }}</div>
            <div>{{ props.row.count }}</div>
        </q-td>""")
        filters = {"all": labels.keys(), "vacant": {"vacant"}, "closed": labels.keys() - {"vacant"}}

        def show(_=None):
            matches = [row for row in rows if row["state"] in filters[selected.value]
                       and (not duty_filter.value or row["duty"] == duty_filter.value)]
            table.update_rows(matches)
            table.set_visibility(bool(matches))
            table.props(add="hide-bottom" if len(matches) <= 10 else None,
                remove="hide-bottom" if len(matches) > 10 else None)
            status.set_text(L(f"顯示 {len(matches)} 項", f"{len(matches)} shown") if matches
                            else L("沒有符合篩選條件的安排。", "No entries match these filters."))

        selected.on_value_change(show)
        duty_filter.on_value_change(show)
        show()


def _render_period_allocations(report, *, language):
    from nicegui_app.services.period_report_export import period_allocation_headings, period_allocation_row

    fields = ("name", "date", "location", "time", "minutes", "version")
    rows = []
    cross_year = report.period_start.year != (report.period_end + timedelta(days=4)).year
    for person in report.contributions:
        for entry in person.allocations:
            row = dict(zip(fields, period_allocation_row(entry, language=language)))
            day = entry.duty_date
            row["date"] = f"{day.day}/{day.month}" + (f"/{day.year}" if cross_year else "")
            row["day"] = day.isoformat()
            rows.append(row)
    if not rows:
        return

    title = L("當值明細", "Scheduled duties")
    with ui.element("details").classes("w-full sy-period-section").props("data-testid=period-details"):
        with ui.element("summary"):
            ui.label(f"{title} ({len(rows)})")
        query = L("搜尋姓名、崗位或地點", "Search by name, duty or location")
        empty = L("找不到相符的安排，請更改或清除搜尋字詞。", "No matching duties. Change or clear your search.")
        with ui.row().classes("w-full flex-wrap items-center gap-2"):
            search = ui.element("input").classes("sy-period-search").props(
                f'type=search autocomplete=off placeholder="{attr(query)}" aria-label="{attr(query)}" '
                'data-testid=period-search')
            ui.label().classes("text-sm").props(f'role=status data-testid=period-match-count data-empty="{attr(empty)}"')
        # Search just this reviewed table, even while disconnected. The download still covers the full report.
        search.on("input", js_handler="""event => {
            const input = event.target;
            const panel = input.closest('[data-testid="period-details"]');
            const area = panel.querySelector('[data-testid="period-allocations"]');
            const status = panel.querySelector('[data-testid="period-match-count"]');
            const rows = area.querySelector('tbody').rows;
            const normalize = s => s.normalize('NFKC').toLowerCase().replace(/\\s+/g, '');
            const text = normalize(input.value);
            let matches = 0;
            for (const row of rows) {
                row.hidden = !!text && ![0, 2].some(i => normalize(row.cells[i].textContent).includes(text));
                if (!row.hidden) matches++;
            }
            area.hidden = !matches;
            area.scrollTop = area.scrollLeft = 0;
            status.textContent = !text ? '' : matches ? matches + ' / ' + rows.length : status.dataset.empty;
        }""")
        columns = [{"field": key, "label": label, "sort_by": key} for key, label in
                   zip(fields, period_allocation_headings(language=language))]
        columns[0]["sort_locale"] = "zh-u-co-pinyin"
        columns[1]["sort_by"] = "day"
        columns[4].update(align="right", sort_type="number")
        columns[5]["align"] = "right"
        _render_responsive_table(rows=rows, columns=columns, label=title, classes="sy-period-allocations",
                                 test_id="period-allocations")


def _render_period_trend(report):
    label = L("累積當值負擔（分）", "Cumulative workload (points)")
    ui.label(label).classes("font-semibold")
    low, middle, high = L("最低", "Min"), L("中位數", "Median"), L("最高", "Max")
    cross_year = report.period_start.year != report.period_end.year
    weeks = [f"{d.day}/{d.month}" + (f"/{d.year}" if cross_year else "")
             for d in (point.week_start for point in report.trend)]
    if len(weeks) > 1:
        series = [
            (low, "minimum", "dashed", "circle", "var(--sy-muted)"),
            (middle, "median", "solid", "diamond", "var(--sy-role-stable)"),
            (high, "maximum", "dotted", "triangle", "var(--sy-ink)"),
        ]
        ui.echart({
            "animation": False,
            "tooltip": {"trigger": "axis", "confine": True, "backgroundColor": "var(--sy-surface)",
                        "textStyle": {"color": "var(--sy-ink)"}, "borderColor": "var(--sy-control-boundary)"},
            "legend": {"top": 0, "selectedMode": False},
            "grid": {"left": 4, "right": 18, "top": 48, "bottom": 8, "containLabel": True},
            "xAxis": {"type": "category", "data": weeks, "axisLabel": {"hideOverlap": True}},
            "yAxis": {"type": "value", "splitNumber": 4,
                      "splitLine": {"lineStyle": {"color": "var(--sy-line)", "type": "dashed"}}},
            "series": [{"name": name, "type": "line", "symbol": symbol, "symbolSize": 8,
                        "color": color, "lineStyle": {"type": line, "width": 2.5},
                        "emphasis": {"disabled": True},
                        "data": [getattr(point, field) for point in report.trend]}
                       for name, field, line, symbol, color in series],
        }, renderer="svg").classes("w-full sy-period-trend").props("aria-hidden=true data-testid=period-trend")
    _render_responsive_table(rows=[{"date": day, "min": point.minimum, "median": point.median,
        "max": point.maximum, "spread": point.spread, "sigma": point.population_stddev, "n": len(point.cohort_ids)}
        for day, point in zip(weeks, report.trend)],
        columns=[{"field": "date", "label": L("週次", "Week of")}] +
            [{"field": key, "label": title, "align": "right"} for key, title in
             (("min", low), ("median", middle), ("max", high), ("spread", L("差距", "Spread")),
              ("sigma", L("標準差", "Std. dev.")), ("n", L("人數", "People")))],
        label=label, classes="sy-responsive-table--wide sy-period-statistics", test_id="period-trend-values")


def _render_period_summary(workflow, *, pdf_preview=False):
    from nicegui_app.services.period_report import report_weeks
    from nicegui_app.services.period_report_export import (
        build_period_report_json, build_period_report_pdf, period_domain_label,
        period_exclusions, period_scope_notes, period_source_table,
        supervisor_count_label,
    )
    demo = is_demo_export()
    member = getattr(workflow, "access_mode", None) is AccessMode.MEMBER
    pdf_preview = pdf_preview and member
    today = datetime.now(ZoneInfo("Asia/Hong_Kong")).date()
    monday = today - timedelta(days=today.weekday())
    state = {"report": None, "selection": None, "busy": False, "epoch": 0}
    statement = {"person": None, "buttons": []}
    ui.label(L("常規週表總結", "Regular roster summary")).classes("text-xl font-semibold")
    ui.label(L("按週查看人手和公平負擔。查 CP 或自訂更表的時數，請選「服務時數」。",
        "Review weekly staffing and fairness. For CP or custom rosters, choose Service hours.")).classes("text-sm")
    domains = getattr(workflow, "period_report_domains", ("dated", "legacy"))
    with ui.element("fieldset").classes("w-full flex flex-wrap gap-4 border-0 p-0").props(
            f'aria-label="{attr(L("來源制度", "Source records"))}"') as source_controls:
        for value in domains:
            label = period_domain_label(value, language="en" if current_locale() == "en" else "zh")
            with ui.element("label").classes("flex items-center gap-2 min-h-11"):
                ui.element("input").props(f'type=radio name=period-domain value={value}' + (" checked" if value == "dated" else ""))
                ui.label(label)
    with ui.element("div").classes("sy-report-dates"):
        start = ui.input(L("首週星期一", "First week (Mon)"), value=monday.isoformat()).props(
            "type=date data-testid=period-start")
        end = ui.input(L("末週星期一", "Last week (Mon)"), value=monday.isoformat()).props(
            "type=date data-testid=period-end")
    with ui.row().classes("w-full items-center flex-wrap gap-2"):
        generate = ui.button(L("生成期間總結", "Generate period summary"), icon="analytics").props(
            "unelevated no-caps data-testid=period-generate")
        status = ui.label().classes("text-sm").props("role=status aria-live=polite data-testid=period-status")

    def invalidate(_=None):
        state["epoch"] += 1
        state["report"] = state["selection"] = None
        statement["person"] = None
        statement["buttons"].clear()
        result_area.clear()
        status.set_text(L("範圍已更改，請重新核對總結。", "Scope changed; review a new summary."))

    async def selection():
        packet = await ui.run_javascript("""[...['period-start','period-end'].map(id => {
            const el=document.querySelector('[data-testid="'+id+'"]');
            return (el?.matches('input')?el:el?.querySelector('input'))?.value;
        }),document.querySelector('input[name="period-domain"]:checked')?.value]""", timeout=5)
        if not isinstance(packet, list) or len(packet) != 3 or packet[2] not in domains:
            raise ValueError("Select the report source.")
        first, last = (date.fromisoformat(value) for value in packet[:2])
        report_weeks(first, last)
        return first, last, packet[2]

    def busy(value):
        state["busy"] = value
        for control in (start, end, generate):
            control.set_enabled(not value)
        source_controls.props("disabled") if value else source_controls.props(remove="disabled")
        person = statement["person"]
        if person is not None and not person.is_deleted:
            person.set_enabled(not value)
            report = state["report"]
            valid = report is not None and person.value in {item.person_id for item in report.contributions}
            for button in statement["buttons"]:
                if not button.is_deleted:
                    button.set_enabled(not value and valid)

    async def export(kind, person_id=None):
        report = state["report"]
        if report is None or state["busy"]:
            return
        if person_id is not None and (kind not in {"zh", "en"}
                or person_id not in {person.person_id for person in report.contributions}):
            return
        reviewed_scope = state["selection"]
        busy(True)
        try:
            current_scope = await selection()
            if state["report"] is not report:
                return
            if current_scope != reviewed_scope:
                invalidate()
                return
            if person_id is not None and (statement["person"] is None or statement["person"].is_deleted
                    or statement["person"].value != person_id):
                return False
            download = await _run_with_progress(lambda: workflow.issue_period_report_download(report, kind=kind, person_id=person_id) if member else
                build_period_report_json(report, demo=demo) if kind == "json" else build_period_report_pdf(report, demo=demo, language=kind, person_id=person_id),
                title_key="progress_summary_export_title", working_key="progress_summary_export_working",
                icon="download", success_feedback=False)
            if download is _OPERATION_FAILED:
                return False
            current_scope = await selection()
            if state["report"] is not report:
                return False
            if current_scope != reviewed_scope:
                invalidate()
                return False
            selected_person = statement["person"]
            if person_id is None or (selected_person is not None and not selected_person.is_deleted and selected_person.value == person_id):
                if pdf_preview and kind != "json":
                    _show_report_pdf(download, L("個人當值時數紀錄", "Individual scheduled duty hours")
                        if person_id is not None else L("期間總結 PDF 預覽", "Period summary PDF preview"))
                    return True
                return _deliver_report_output(download, member=member)
        except (ValueError, TypeError, TimeoutError):
            status.set_text(L("請核對起迄星期一及來源；未產生新的下載。", "Check the Monday bounds and source; no new download was produced."))
        finally:
            busy(False)
        return False

    def display(report):
        result_area.clear()
        statement["person"] = None
        statement["buttons"].clear()
        with result_area:
            language = "en" if current_locale() == "en" else "zh"
            scope_label = period_domain_label(report.source_domain, language=language)
            bounds = date_range_text(report.period_start, report.period_end + timedelta(days=4))
            with ui.row().classes("w-full gap-x-3 gap-y-0 items-baseline").props("data-testid=period-reviewed-scope"):
                ui.label(scope_label)
                ui.label(bounds).classes("font-semibold")
            if report.published_week_count:
                _render_period_totals(report, language=language)
                exclusions = period_exclusions(report, language=language)
                if report.source_domain == "dated":
                    ui.label(L("人手及時數按已發布更表計算。記錄未當值會扣減公平排序的次數及負擔。",
                        "Staffing and hours use the published roster. Recording a missed duty reduces the count and workload used for fairness.")).classes(
                        "text-sm").props("data-testid=period-fairness-scope")
                    _render_coverage_issues(report, language=language, exclusions=exclusions)
                else:
                    ui.label(exclusions).classes("text-sm")
            else:
                ui.label(L("這段期間沒有已發布的常規週表。請另選日期或核對資料來源。",
                           "No regular rosters were published for these weeks. Try different dates or check the source."))
            with ui.expansion(L("統計方式", "How figures are calculated")).classes("w-full").props(
                    "data-testid=period-calculation-details"):
                for note in period_scope_notes(report, language=language):
                    ui.label(note).classes("text-sm")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                for kind, label in (("zh", L("預覽中文 PDF", "Preview Chinese PDF") if pdf_preview else "中文 PDF"),
                    ("en", L("預覽英文 PDF", "Preview English PDF") if pdf_preview else "English PDF"),
                    ("json", L("下載資料（JSON）", "Download data (JSON)"))):
                    ui.button(label, on_click=lambda kind=kind: export(kind)).props(f"outline data-testid=period-download-{kind}")
            with ui.expansion(L("個人當值時數紀錄", "Individual scheduled duty hours"), icon="assignment_ind").classes("w-full").props("data-testid=period-statements"):
                ui.label(L("選擇人員及文件語言。核對實際出席並完成首席及老師簽署後，才可作已完成服務證明。",
                    "Choose a person and statement language. Use the statement as completed-service evidence after checking attendance and obtaining Head and Teacher signatures.")).classes("text-sm")

                options = person_options((item.person_id, item.name, L(f"{item.duty_count} 次 · {item.scheduled_minutes} 分鐘",
                    f"{item.duty_count} duties · {item.scheduled_minutes} minutes")) for item in report.contributions)
                person_selector = ReferenceSearchSelect(options, label=L("選擇報告人員", "Select report person")).classes("w-full").props("clearable data-testid=period-statement-person")
                statement["person"] = person_selector
                statement_status = ui.label().props("role=status aria-live=polite data-testid=period-statement-status")
                async def download_statement(kind):
                    identity = person_selector.value
                    if identity in {item.person_id for item in report.contributions}:
                        statement_status.set_text(L("正在按所選人員及本次報告準備 PDF。", "Preparing the selected person's PDF from this report."))
                        queued = await export(kind, identity)
                        if not statement_status.is_deleted:
                            statement_status.set_text(L("請在預覽核對當值紀錄。", "Review the duty record in the preview.") if queued and pdf_preview else
                                L("PDF 已準備，瀏覽器正在核對下載。", "PDF prepared; the browser is checking the download.") if queued else
                                L("未能處理 PDF；請核對報告、人員及登入狀態。", "Could not prepare the PDF; check the report, person and session."))
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    for kind, label in (("zh", L("預覽中文紀錄", "Preview Chinese statement") if pdf_preview else L("下載中文紀錄 PDF", "Download Chinese statement PDF")),
                        ("en", L("預覽英文紀錄", "Preview English statement") if pdf_preview else L("下載英文紀錄 PDF", "Download English statement PDF"))):
                        button = ui.button(label, on_click=lambda kind=kind: download_statement(kind)).props(
                            f"outline data-testid=period-statement-{kind}")
                        button.disable()
                        statement["buttons"].append(button)
                person_selector.on_value_change(lambda _: busy(state["busy"]))
                if not report.contributions:
                    ui.label(L("本次報告沒有人員可供選擇。", "This reviewed report has no people to select."))
            _render_responsive_table(rows=[{"name": person.name, "duties": person.duty_count,
                "points": person.workload_points, "minutes": person.scheduled_minutes, "assist": person.assist_count}
                for person in report.contributions], columns=[
                    {"field": "name", "label": L("姓名", "Name"), "sort_by": "name", "sort_locale": "zh-u-co-pinyin"},
                    {"field": "duties", "label": L("次數", "Duties"), "align": "right", "sort_by": "duties", "sort_type": "number"},
                    {"field": "points", "label": L("負擔分", "Points"), "align": "right", "sort_by": "points", "sort_type": "number"},
                    {"field": "minutes", "label": L("分鐘", "Minutes"), "align": "right", "sort_by": "minutes", "sort_type": "number"},
                    {"field": "assist", "label": supervisor_count_label(report, language=language), "align": "right", "sort_by": "assist", "sort_type": "number"},
                ], label=L("個人服務總結", "Individual service summary"), classes="sy-responsive-table--wide")
            if report.trend:
                _render_period_trend(report)
            _render_period_allocations(report, language=language)
            headings, sources = period_source_table(report, language=language)
            if sources:
                with ui.element("details").classes("w-full sy-period-section").props("data-testid=period-versions"):
                    with ui.element("summary"):
                        ui.label(L("更表版本", "Roster versions"))
                    fields = ("dates", "roster", "version", "status", "scope")
                    _render_responsive_table(rows=[dict(zip(fields, values)) for values in sources],
                        columns=[{"field": field, "label": label, "align": "right" if field == "version" else "left"}
                                 for field, label in zip(fields, headings)],
                        label=L("更表版本", "Roster versions"), classes="sy-period-sources",
                        test_id="period-versions-table")

    async def preview():
        if state["busy"]:
            return
        busy(True)
        epoch = state["epoch"]
        try:
            first, last, domain = await selection()
            report = await _run_with_progress(lambda: workflow.build_period_report(period_start=first,
                period_end=last, source_domain=domain), title_key="progress_summary_report_title",
                working_key="progress_summary_report_working", icon="insights", success_feedback=False)
            if epoch != state["epoch"] or result_area.is_deleted:
                return
            if report is _OPERATION_FAILED:
                status.set_text(L("未能核對總結；沒有修改業務資料。", "Could not review the summary; no business data changed."))
                return
            reviewed_scope = first, last, domain
            current_scope = await selection()
            if epoch != state["epoch"] or result_area.is_deleted:
                return
            if current_scope != reviewed_scope:
                invalidate()
                return
            state["report"], state["selection"] = report, reviewed_scope
            display(report)
            status.set_text(L("已生成總結。發布或調更後請重新生成。", "Summary ready. Regenerate after publishing or changing duties."))
        except (ValueError, TypeError, TimeoutError):
            status.set_text(L("請選有效且順序正確的起迄星期一。", "Select valid inclusive Monday week bounds in order."))
        finally:
            busy(False)

    generate.on_click(preview)
    if "dated" in domains and callable(getattr(workflow, "dated_roster_summaries", None)):
        with ui.expansion(L("從已發布週選取", "Choose a published week"), icon="date_range").classes("w-full").props("data-testid=period-published-weeks"):
            ui.label(L("選取後只填入起迄週；請再核對總結。亦可自行調整為多週範圍。", "A selection fills both week bounds only. Review the summary, or adjust the dates for multiple weeks."))
            week_status = ui.label().props("role=status data-testid=period-weeks-status")
            week_rows = ui.column().classes("w-full")
            paging = {"page": 1, "busy": False}

            async def choose_week(week):
                if state["busy"]:
                    return
                start.set_value(week.isoformat())
                end.set_value(week.isoformat())
                await ui.run_javascript("""const radio=document.querySelector('input[name="period-domain"][value="dated"]');
                    if(radio){radio.checked=true;radio.dispatchEvent(new Event('change',{bubbles:true}));}""")
                invalidate()

            async def load_weeks(page):
                if paging["busy"] or state["busy"]:
                    return
                paging["busy"] = True
                try:
                    rows = await _run_with_progress(lambda: workflow.dated_roster_summaries(
                        page=page, mode="weekly", lookahead=True, published_only=True),
                        title_key="progress_summary_report_title", working_key="progress_summary_report_working", icon="date_range", success_feedback=False)
                    if rows is _OPERATION_FAILED or week_rows.is_deleted:
                        week_status.set_text(L("未能核對已發布週，原日期保留。", "Published weeks could not be checked; dates are retained."))
                        return
                    paging["page"] = page
                    week_rows.clear()
                    with week_rows:
                        for row in rows[:20]:
                            ui.button(f"{date_range_text(row.week_start, row.week_start)} · v{row.publication_version}", on_click=lambda week=row.week_start: choose_week(week)).props("outline data-testid=period-use-week")
                        with ui.row().classes("gap-2"):
                            ui.button(L("上一頁", "Previous"), on_click=lambda: load_weeks(page-1)).props("flat").set_enabled(page > 1)
                            ui.button(L("下一頁", "Next"), on_click=lambda: load_weeks(page+1)).props("flat").set_enabled(len(rows) > 20)
                    if rows:
                        week_status.set_text(L(f"第 {page} 頁 · 有效的常規發布週", f"Page {page} · Current published regular weeks"))
                    elif page == 1:
                        week_status.set_text(L("目前沒有有效的常規發布週。仍可直接選日期。", "No current regular weeks are published. You can still select dates."))
                    else:
                        week_status.set_text(L("此頁已沒有有效發布週。請返回上一頁，或直接選日期。", "This page no longer has published weeks. Go back a page or select dates."))
                finally:
                    paging["busy"] = False

            ui.button(L("核對已發布週", "Check published weeks"), on_click=lambda: load_weeks(paging["page"])).props("outline data-testid=period-load-weeks")
    result_area = ui.column().classes("w-full gap-3").props("data-testid=period-results")
    start.on_value_change(invalidate)
    end.on_value_change(invalidate)
    source_controls.on("change", invalidate)


def _render_service_hours(workflow, *, pdf_preview=False):
    demo = is_demo_export()
    member = getattr(workflow, "access_mode", None) is AccessMode.MEMBER
    pdf_preview = pdf_preview and member
    state = {"report": None, "busy": False}
    service_picker = None
    statement = {"person": None, "button": None}
    appearance = AppearanceInput()
    palette = None
    today = datetime.now(ZoneInfo("Asia/Hong_Kong")).date()
    start_year = today.year if today.month >= 9 else today.year - 1
    with ui.column().classes("sy-service-report"):
        ui.label(L("已編排服務時數", "Scheduled service hours")).classes("text-xl font-semibold")
        ui.label(L("按已發布更表計算，未核實出席。", "Based on published duties. Attendance is unverified.")).classes("text-sm")
        with ui.element("fieldset").classes("w-full flex flex-wrap gap-x-4 border-0 p-0 m-0").props(
                f'data-testid=service-mode aria-label="{attr(L("報告範圍", "Report scope"))}"') as modes:
            for value, label in (("all", L("合計", "Combined")), ("weekly", L("常規週表", "Regular")), ("cp", "CP Test Revision")):
                with ui.element("label").classes("flex items-center gap-2 min-h-11 cursor-pointer"):
                    ui.element("input").props(f'type=radio name=service-mode value={value} data-testid=service-mode-{value}'
                                              + (" checked" if value == "all" else "")).classes("w-5 h-5")
                    ui.label(label)
        with ui.element("div").classes("sy-report-dates"):
            start = ui.input(L("開始日期（包括）", "Start date (inclusive)"), value=f"{start_year}-09-01").props("type=date data-testid=service-start")
            end = ui.input(L("結束日期（包括）", "End date (inclusive)"), value=today.isoformat()).props("type=date data-testid=service-end")
        with ui.row().classes("w-full items-center flex-wrap gap-2"):
            generate = ui.button(L("生成時數報表", "Generate hours report"), icon="analytics").props(
                "unelevated no-caps data-testid=service-generate")
            status = ui.label().classes("text-sm").props("role=status data-testid=service-status")
        with ui.element("div").classes("w-full sy-report-options"):
            filter_area = ui.element("div").classes("sy-report-options max-w-full")
            with ui.expansion(L("PDF 主題與配色", "PDF theme and colors")).props("data-testid=service-appearance") as appearance_section:
                appearance_status = ui.label().classes("text-sm").props("role=status data-testid=service-appearance-status")
            if pdf_preview:
                appearance_section.set_visibility(False)
        result_area = ui.column().classes("w-full gap-3").props("data-testid=service-result")

        def ensure_palette():
            nonlocal palette
            if palette is not None:
                return
            def changed(event):
                try:
                    if appearance.accept(event.args):
                        palette.acknowledge(appearance)
                        appearance_status.set_text(L("請先修正配色，再準備 PDF。", "Correct the colors before preparing a PDF.")
                            if appearance.error else L("已套用主題。", "Theme applied."))
                except ValueError:
                    appearance_status.set_text(L("無法讀取款式，請重新選擇。", "Could not read style; choose again."))
            with appearance_section:
                palette = ExportAppearanceEditor(english=current_locale() == "en", on_change=changed, mode="report").classes("w-full")
        def mount_appearance(event):
            if event.value:
                ensure_palette()
            elif palette is not None:
                palette.release_image()
        appearance_section.on_value_change(mount_appearance)

        def invalidate(_=None):
            nonlocal service_picker
            state["report"] = None
            service_picker = None
            filter_area.clear()
            statement.update(person=None, button=None)
            result_area.clear()
            if pdf_preview:
                appearance_section.set_visibility(False)
            status.set_text(L("日期或範圍已更改，請重新生成報表。", "Dates or scope changed; generate the report again."))

        async def selected_scope():
            # Native date inputs can contain a final edit not yet echoed to Python.
            values = await ui.run_javascript("""[...['service-start','service-end'].map(id => {
                const root = document.querySelector('[data-testid="'+id+'"]');
                return (root.matches('input') ? root : root.querySelector('input')).value;
            }), document.querySelector('input[name="service-mode"]:checked')?.value]""", timeout=5)
            if not isinstance(values, list) or len(values) != 3 or values[2] not in REPORT_MODES:
                raise ValueError("Select a report scope.")
            return (*report_date_range(*values[:2]), values[2])

        def busy(value):
            state["busy"] = value
            for element in (start, end, generate):
                element.set_enabled(not value)
            modes.props("disabled") if value else modes.props(remove="disabled")
            if service_picker is not None and not service_picker.is_deleted:
                service_picker.set_enabled(not value)
            person, button = statement["person"], statement["button"]
            if person is not None and not person.is_deleted:
                person.set_enabled(not value)
                if button is not None and not button.is_deleted:
                    report = state["report"]
                    button.set_enabled(not value and report is not None and person.value in {item.person_id for item in report.people})

        def same_person(person_id):
            person = statement["person"]
            return person_id is None or (person is not None and not person.is_deleted and person.value == person_id)

        async def export(kind, person_id=None):
            report = state["report"]
            if report is None or state["busy"]:
                return
            try:
                if await selected_scope() != (report.start, report.end, report.mode):
                    invalidate()
                    return
            except (ValueError, TypeError, TimeoutError):
                invalidate()
                return
            if state["busy"] or state["report"] is not report or not same_person(person_id):
                return
            busy(True)
            try:
                # Mount only when first requested. This also loads explicit saved
                # preferences when downloading without opening the style section.
                if kind != "json" and palette is None:
                    ensure_palette()
                editor = palette if kind != "json" else None
                packet = await editor.run_method("snapshot", timeout=5) if editor is not None else None
                if editor is not None:
                    appearance.accept(packet)
                    editor.acknowledge(appearance)
                    if appearance.error:
                        appearance_section.set_value(True)
                        appearance_status.set_text(L("請先修正配色，再準備 PDF。", "Correct the colors before preparing a PDF."))
                        return
                selected_appearance = appearance.value
                if not same_person(person_id):
                    return
                download = await _run_with_progress(
                    lambda: workflow.issue_service_report_download(report, kind=kind, person_id=person_id,
                        appearance=selected_appearance) if member else build_service_report_json(report, demo=demo) if kind == "json" else
                    build_service_report_pdf(report, demo=demo, language=kind, person_id=person_id, appearance=selected_appearance),
                    title_key="progress_summary_export_title", working_key="progress_summary_export_working", icon="download",
                    success_feedback=False,
                )
                if download is not _OPERATION_FAILED:
                    if await selected_scope() != (report.start, report.end, report.mode):
                        invalidate()
                        return
                    if state["report"] is not report:
                        return
                    if editor is not None and await editor.run_method("snapshot", timeout=5) != packet:
                        appearance_status.set_text(L("主題已更改，請重新準備 PDF。", "Theme changed. Prepare the PDF again."))
                        return
                    if state["report"] is not report or not same_person(person_id):
                        status.set_text(L("選取人員已改變，未交付先前人員的檔案。", "The selected person changed; the previous person's file was not delivered."))
                        return
                    if pdf_preview and kind != "json":
                        _show_report_pdf(download, L("單人服務時數 PDF 預覽", "Individual hours PDF preview")
                            if person_id is not None else L("服務時數 PDF 預覽", "Service hours PDF preview"))
                    else:
                        _deliver_report_output(download, member=member)
            except (ValueError, TypeError, TimeoutError):
                status.set_text(L("未能讀取完整下載選擇，請重試；預覽保留。", "Could not read all download options; retry. Preview retained."))
            finally:
                busy(False)

        def display(report):
            result_area.clear()
            statement.update(person=None, button=None)
            if pdf_preview:
                appearance_section.set_visibility(True)
            with result_area:
                total = ui.label().classes("text-xl font-semibold").props("data-testid=service-total")
                with ui.row().classes("w-full flex-wrap gap-x-4 gap-y-1 text-sm"):
                    ui.label(date_range_text(report.start, report.end)).props("data-testid=service-reviewed-range")
                    ui.label(report_scope_label(report.mode, language="en" if current_locale() == "en" else "zh")).props("data-testid=service-reviewed-mode")
                with ui.row().classes("w-full gap-2 flex-wrap"):
                    for kind, label in (("zh", L("預覽中文 PDF", "Preview Chinese PDF") if pdf_preview else "中文 PDF"),
                        ("en", L("預覽英文 PDF", "Preview English PDF") if pdf_preview else "English PDF"),
                        ("json", L("下載資料（JSON）", "Download data (JSON)"))):
                        ui.button(label, on_click=lambda kind=kind: export(kind)).props(f"outline data-testid=service-download-{kind}")
                if not report.people:
                    ui.label(L("此範圍沒有有效發布安排；撤回、停開及空缺不計時數。", "No effective assignments in this range; withdrawn, closed and vacant seats do not count.")).props("data-testid=service-empty")
                ordered = sorted(report.people, key=lambda person: (published_names(person), person.person_id))
                if ordered:
                    with ui.row().classes("w-full items-center gap-x-4 gap-y-1"):
                        sort_order = ui.select({
                            "name": L("姓名", "Name"),
                            "count_asc": L("次數由少至多", "Fewest duties first"),
                            "count_desc": L("次數由多至少", "Most duties first"),
                            "minutes_asc": L("時數由少至多", "Shortest time first"),
                            "minutes_desc": L("時數由多至少", "Longest time first"),
                        }, label=L("排列次序", "Sort by"), value="name").classes("sy-hours-order").props("data-testid=service-hours-sort")
                        minutes = ui.checkbox(L("以分鐘顯示", "Show minutes")).props("data-testid=service-hours-minutes")
                people_area = ui.column().classes("w-full gap-0")
                offset = {"value": 0}

                def render_people():
                    show_minutes = bool(ordered and minutes.value)
                    duration = f"{report.total_minutes} " + L("分鐘", "min") if show_minutes else duration_text(report.total_minutes)
                    total.set_text(f"{duration} · {len(ordered)} " + L("人", "people"))
                    order = sort_order.value if ordered else "name"
                    people = ordered if order == "name" else sorted(
                        ordered,
                        key=lambda person: len(person.entries) if order.startswith("count_") else person.total_minutes,
                        reverse=order.endswith("_desc"),
                    )
                    people_area.clear()
                    with people_area:
                        if ordered:
                            _render_responsive_table(
                                rows=[{"name": published_names(person), "count": len(person.entries),
                                       "duration": person.total_minutes if show_minutes else duration_text(person.total_minutes)}
                                      for person in people[offset["value"]:offset["value"] + 20]],
                                columns=[{"field": "name", "label": L("姓名", "Name")},
                                         {"field": "count", "label": L("編排次數", "Duties"), "align": "right"},
                                         {"field": "duration", "label": L("分鐘", "Minutes") if show_minutes else L("時數", "Duration"),
                                          "align": "right"}],
                                label=L("個人服務時數", "Individual service hours"),
                                classes="sy-hours-list", test_id="service-hours-people-table",
                            )
                        if len(ordered) > 20:
                            def turn(delta):
                                offset["value"] += delta
                                render_people()
                            with ui.row().classes("w-full items-center gap-2"):
                                ui.button(L("上一批", "Previous"), on_click=lambda: turn(-20)).props("flat").set_enabled(offset["value"] > 0)
                                ui.label(f"{offset['value'] + 1}–{min(offset['value'] + 20, len(ordered))} / {len(ordered)}")
                                ui.button(L("下一批", "Next"), on_click=lambda: turn(20)).props("flat").set_enabled(offset["value"] + 20 < len(ordered))
                def change_sort(_):
                    offset["value"] = 0
                    render_people()

                if ordered:
                    sort_order.on_value_change(change_sort)
                    minutes.on_value_change(lambda _: render_people())
                render_people()
                if ordered:
                    def show_person():
                        options = person_options((item.person_id, published_names(item), duration_text(item.total_minutes))
                                                 for item in ordered)
                        person = ReferenceSearchSelect(options, label=L("搜尋人員", "Search people")).classes("w-full").props("clearable data-testid=service-detail-person")
                        async def download_person():
                            if person.value in {item.person_id for item in ordered}:
                                await export("en" if current_locale() == "en" else "zh", person.value)
                        label = L("預覽單人明細 PDF", "Preview individual details PDF") if pdf_preview else L("下載單人安排明細", "Download individual assignments")
                        button = ui.button(label,
                                           on_click=download_person).props("outline data-testid=service-detail-download")
                        statement.update(person=person, button=button)
                        button.disable()
                        person.on_value_change(lambda _: busy(state["busy"]))

                    lazy_expansion(L("單人明細", "Individual details"),
                                   test_id="service-details", render=show_person)

                if report.publication_versions:
                    def show_sources():
                        language = "en" if current_locale() == "en" else "zh"
                        for label in service_source_version_labels(report, language=language):
                            ui.label(label).classes("tabular-nums")

                    lazy_expansion(L("報表來源", "Source rosters"),
                                   test_id="service-source-versions", render=show_sources)

        def show_report(report):
            nonlocal service_picker
            filter_area.clear()
            service_picker = None
            choices = service_options(report)
            if len(choices) > 1:
                def select_service(event):
                    if event.value == "" or event.value in choices:
                        selected = report.for_service(event.value) if event.value else report
                        state["report"] = selected
                        display(selected)

                with filter_area:
                    service_picker = ui.select({"": L("所有服務", "All services"), **choices},
                        label=L("服務", "Service"), value="", on_change=select_service).classes("w-48 max-w-full").props(
                            "outlined data-testid=service-hours-service")
            state["report"] = report
            display(report)

        async def preview():
            if state["busy"]:
                return
            try:
                first, last, mode = await selected_scope()
            except (ValueError, TypeError, TimeoutError):
                status.set_text(L("請選擇有效日期，開始不能晚於結束。", "Choose valid dates; start must not follow end."))
                return
            if state["busy"]:
                return
            busy(True)
            try:
                report = await _run_with_progress(lambda: workflow.scheduled_service_report(start=first, end=last, mode=mode),
                    title_key="progress_summary_report_title", working_key="progress_summary_report_working", icon="analytics", success_feedback=False)
                if result_area.is_deleted:
                    return
                if report is _OPERATION_FAILED:
                    status.set_text(L("未能更新服務時數。可按原按鈕重試；已有預覽會保留。",
                        "Could not update service hours. Retry using the same button; any previous preview is retained."))
                    return
                current_scope = await selected_scope()
                if result_area.is_deleted:
                    return
                if current_scope != (first, last, mode):
                    invalidate()
                    return
                show_report(report)
                status.set_text(L("報表已生成。發布或調更後請重新生成。", "Report ready. Regenerate after publishing or changing duties."))
            except (ValueError, TypeError, TimeoutError):
                invalidate()
            finally:
                busy(False)
        start.on_value_change(invalidate)
        end.on_value_change(invalidate)
        modes.on("change", invalidate)
        generate.on_click(preview)
