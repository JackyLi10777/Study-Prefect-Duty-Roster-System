"""Shared, non-sensitive explanations for draft and publication choices."""
from nicegui_app.ui.roster_ui_common import L


def candidate_reason_labels():
    return {
        "role": L("不符合這項服務的當值資格", "Does not meet this service's duty eligibility"),
        "training": L("當值日未有有效培訓紀錄", "No valid training record on this duty date"),
        "weekday": L("這天或這項當值不符合個人可當值設定", "Unavailable under this date's availability rules"),
        "scheduling_paused": L("已暫停編更", "Scheduling paused"),
        "membership": L("此日期沒有有效隊籍", "No effective membership on this date"),
        "leave": L("本日已記錄不可當值", "Unavailable on this date"),
        "occupied": L("本日已有其他有效安排", "Another effective assignment on this date"),
        "external_overlap": L("時段與其他隊伍的有效當值重疊", "Overlaps another team's effective duty"),
        "adjacent_occupied": L("相鄰日已有有效常規安排", "Effective regular duty on an adjacent date"),
        "same_day": L("本表同日已安排其他崗位", "Another post on this date in this roster"),
        "adjacent_day": L("本表相鄰日已有安排", "Adjacent-date duty in this roster"),
        "inactive": L("已不在現用名冊", "No longer in the active directory"),
        "weekly_limit": L("已達每週當值次數上限", "Weekly duty limit reached"),
        "period_limit": L("已達統計期間的當值次數上限", "Duty limit for the selected period reached"),
        "unchanged": L("已是目前安排，無需替換", "Already assigned here; no change needed"),
        "plan_conflict": L("整份表另有資格或安排衝突，請先重新核對", "Other eligibility or assignment conflicts require a roster review"),
    }


def duty_limit_note(excluded):
    """Only count prefects for whom no other obstacle was reported."""
    count = sum(1 for item in excluded if item.reasons and set(item.reasons) <= {"weekly_limit", "period_limit"})
    if not count:
        return ""
    return L(f"{count} 人只因已達當值上限而未能入選。",
             "One prefect is unavailable solely due to the duty limit." if count == 1 else
             f"{count} prefects are unavailable solely due to duty limits.")


def render_excluded_people(excluded, details, *, test_id):
    """Show the reasons from the current review without making an excluded person selectable."""
    from nicegui import ui
    from nicegui_app.ui.person_labels import person_label
    from nicegui_app.ui.search_suggestions import attach_loaded_suggestions

    if not excluded:
        return
    title = L("未能入選", "Unavailable")
    with ui.expansion(f"{title} · {len(excluded)}").classes("w-full").props(f"data-testid={test_id}") as explanation:
        body = ui.column().classes("w-full gap-2")

    filtered_count = None

    def open_reasons(event):
        if not event.value:
            explanation.set_text(f"{title} · {len(excluded)}")
            return
        if filtered_count is not None:
            explanation.set_text(f"{title} · {filtered_count}")
            return
        labels = candidate_reason_labels()
        separator = L("；", "; ")
        rows = [(item.person.name, person_label(item.person.name, details[item.person.id]),
                 separator.join(labels[reason] for reason in item.reasons)) for item in excluded]
        limit = 20
        with body:
            search = ui.input(L("搜尋姓名、班別或原因", "Name, class or reason")).classes("w-full").props(
                f"clearable data-testid={test_id}-search")
            suggest_names, clear_names = attach_loaded_suggestions(search)

            @ui.refreshable
            def results():
                nonlocal filtered_count
                query = str(search.value or "").strip().casefold()
                matches = [(name, label, reasons) for name, label, reasons in rows
                           if query in label.casefold() or query in reasons.casefold()]
                filtered_count = f"{len(matches)} / {len(rows)}" if query else str(len(rows))
                explanation.set_text(f"{title} · {filtered_count}")
                if query and len(matches) > 1:
                    suggest_names(search.value, (name for name, _, _ in matches
                                                 if query in name.casefold() and query != name.casefold()))
                else:
                    clear_names()
                if not matches:
                    ui.label(L("找不到相符的風紀。", "No matching prefects.")).props("role=status")
                for _, label, reasons in matches[:limit]:
                    with ui.column().classes("gap-0 border-b py-2 w-full"):
                        ui.label(label).classes("font-medium")
                        ui.label(reasons).classes("text-sm")
                if len(matches) > limit:
                    def more():
                        nonlocal limit
                        limit += 20
                        results.refresh()
                    ui.button(L("顯示更多", "Show more"), on_click=more).props("flat")

            def filtered():
                nonlocal limit
                limit = 20
                results.refresh()

            search.on_value_change(lambda _: filtered())
            results()

    explanation.on_value_change(open_reasons)
