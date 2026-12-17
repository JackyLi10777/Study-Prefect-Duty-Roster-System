"""Private explanatory context from a reviewed proposal, without new queries."""
from nicegui import ui
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.person_labels import person_options


def _display_order(value):
    # Match the before/after comparison. Preserve the supplied order on ties.
    return sorted(value["people"], key=lambda row: row["before"]["duties"], reverse=True)


def render_workload_summary(value, *, history=False):
    """Decision context stays visible; the original detailed comparison follows."""
    if not value or value.get("contractVersion") != 1 or value.get("scope") != "affected_assignments_only":
        return
    with ui.element("section").props("data-testid=workload-summary").classes("w-full text-sm"):
        if not value["people"]:
            ui.label(L("此提案不更改當值或服務分鐘。", "This proposal changes no duties or service minutes."))
            return
        fields = [("duties", L("次數", "Duties")), ("minutes", L("分鐘", "Minutes"))]
        points_changed = any(person['before']['ordinaryPoints'] != person['after']['ordinaryPoints'] for person in value['people'])
        if points_changed:
            fields.append(('ordinaryPoints', L('工作量分值', 'Workload points')))
        if not points_changed and all(person["before"][key] == person["after"][key]
               for person in value["people"] for key in ("duties", "minutes")):
            ui.label(L("本次當值次數、分鐘及分值均不變。", "Duty counts, minutes and workload points stay the same."))
            return
        names = person_options((p["personId"], p["name"], "") for p in value["people"])
        if value["basis"] == "draft_intent":
            caption = L("原草稿試算", "Original draft estimate") if history else L("草稿試算", "Draft estimate")
        else:
            caption = L("當時核對的編排", "Originally reviewed assignments") if history else L("編排試算", "Scheduling estimate")
        with ui.element("table").classes("duty-change-totals"):
            with ui.element("caption"):
                ui.label(caption + L(" · 只計這次涉及的當值", " · affected duties only"))
            with ui.element("thead"), ui.element("tr"):
                for title in (L("當值者", "Person"), *(label for _, label in fields)):
                    with ui.element("th").props("scope=col"):
                        ui.label(title)
            with ui.element("tbody"):
                for person in _display_order(value):
                    with ui.element("tr"):
                        with ui.element("th").props("scope=row"):
                            ui.label(names[person["personId"]])
                        for field, title in fields:
                            before, after = person["before"][field], person["after"][field]
                            with ui.element("td"):
                                ui.label(title).classes("duty-change-key").props("aria-hidden=true")
                                ui.label(f"{before:g} → {after:g}" if before != after else f"{before:g}")


def render_workload(value, *, history=False):
    if value is None:
        return  # Earlier evidence did not capture this contract; never invent it.
    if value.get("contractVersion") != 1 or value.get("scope") != "affected_assignments_only":
        ui.label(L("此版本的負擔摘要暫不能顯示；請核對逐項安排。", "This workload summary version is unavailable; review the individual assignments.")).props("role=status")
        return
    with ui.element("section").classes("w-full border-y py-3 space-y-3").props("data-testid=member-workload"):
        ui.label(L("本次編排負擔比較（歷史提案）", "Scheduled workload comparison (historical proposal)") if history else
            L("本次編排負擔比較", "Scheduled workload comparison")).classes("font-semibold")
        ui.label(L("只比較本次涉及的當值，不是年度累計或已出席時數。工作量分值與服務分鐘分開；不限制雙方自願調更。",
            "Only assignments involved here, not annual totals or attended hours. Ordinary fairness weights are separate from minutes; this adds no restriction on voluntary exchanges.")).classes("text-sm").style("overflow-wrap:anywhere")
        if value["basis"] == "draft_intent":
            ui.label(L("保留原提案的草稿試算；生效後編排以發布版本為準，本摘要不另行累計。",
                "Original draft proposal estimate retained. Effective duties follow the published version; this summary adds no separate totals.") if history else
                L("此為草稿變更試算；同意或保存申請不等於發布，不計入有效編排。",
                "Draft change estimate: consent or saving a request is not publication and does not count as an effective duty.")).props("data-testid=workload-draft")
        if not value["people"]:
            ui.label(L("此提案不改當值：編排次數、分鐘與公平權重均不增減。", "No assignment changes: duty counts, minutes and ordinary weights do not change.")).props("data-testid=workload-unchanged")
        for person in _display_order(value):
            with ui.column().classes("w-full gap-1 py-1").props("data-testid=workload-person"):
                ui.label(person["name"]).classes("font-medium").style("overflow-wrap:anywhere")
                for field, zh, en in (("duties", "次數", "Duties"), ("minutes", "服務分鐘", "Service minutes"),
                        ("ordinaryPoints", "工作量分值", "Workload points")):
                    old, new, delta = person["before"][field], person["after"][field], person["delta"][field]
                    ui.label(f"{L(zh, en)}：{old:g} → {new:g} ({delta:+g})").style("overflow-wrap:anywhere").props(f"data-testid=workload-{field}")
