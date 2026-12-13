"""Explicit, ID-valued attribution controls shared by merge and separation."""
from roster_policy.configurable import parse_business_id
import json
from nicegui_app.ui.date_display import date_range_text
from nicegui import ui
from nicegui_app.ui.member_surface import L


def kind_label(kind):
    return {
        "membership": L("隊籍", "Membership"), "mapping": L("匯入對應", "Import mapping"),
        "account": L("帳戶與登入", "Account and logins"), "mailbox": L("待驗證信箱", "Pending mailbox"),
        "publication": L("已發布當值安排", "Published duty"), "draft": L("草稿當值安排", "Draft duty"),
        "history": L("歷史版本", "Historical revisions"), "requests": L("申請與同意", "Requests and consent"),
        "obligations": L("補當值紀錄", "Return duty obligation"), "availabilityRequests": L("可當值日變更申請", "Availability change request"),
        "obligation_owner": L("補當值雙方", "Current obligation owner"),
        "fairness": L("公平紀錄", "Fairness entry"), "leaves": L("請假紀錄", "Leave record"),
        "merge_link": L("已存在的合併連結", "Existing merge link"),
    }.get(kind, kind)


def resource_label(item, people=None):
    data = item["evidence"]
    if item["kind"] == "merge_link":
        names = people or {}
        return f"{kind_label('merge_link')} · {names.get(data['source_id'], L('來源人員', 'Source person'))} → {names.get(data['target_id'], L('目標人員', 'Target person'))} · v{data['version']}"
    if item["kind"] == "obligation_owner":
        role = L("須補當值的成員", "Owing person") if item["reference"][1] == 0 else L("獲接替的成員", "Entitled person")
        return f"{role} · v{data['version']}"
    if item["kind"] in {"publication", "draft"}:
        from roster_policy.configurable import BusinessId
        from nicegui_app.ui.business_labels import business_label
        return f"{date_range_text(data['date'], data['date'])} · {business_label(parse_business_id(data['post']), data.get('postLabel'), data.get('postLabelZh'))} · {data['seatIndex']} · {data['start']}–{data['end']}"
    if item["kind"] == "membership":
        return f"{kind_label('membership')} · {data['year_start']}–{data['year_start']+1} · {data['class_name']}"
    if item["kind"] == "leaves":
        from datetime import date, timedelta
        from roster_policy import SchoolDay
        day = date.fromisoformat(data["week_start"]) + timedelta(days=int(SchoolDay[data["day"]]))
        return f"{kind_label('leaves')} · {date_range_text(day, day)} · v{data['version']}"
    return kind_label(item["kind"])


def choice_label(value, people):
    if value.startswith("REPOINT:"):
        identity = value.removeprefix("REPOINT:")
        return L("明確重新指定連結 → ", "Explicitly repoint link → ")+people.get(identity,identity)
    if value.startswith("REPLACE_TARGET:"):
        person = value.removeprefix("REPLACE_TARGET:")
        return L("明確取代同日目標請假，保留更正前後證據 → ", "Explicitly replace target leave; retain before/after evidence → ")+people.get(person, person)
    return {
        "KEEP_STATE": L("保留目前隊籍狀態", "Keep current membership state"),
        "KEEP_LINK": L("保留此連結，不轉移登入／權限", "Keep this link; no login or authority transfer"),
        "DETACH_LINK": L("明確解除此連結；隊籍及資料另行選擇", "Detach this link; choose membership and record dispositions separately"),
        "ACTIVATE": L("啟用這份隊籍", "Activate this membership"),
        "DEACTIVATE": L("停用這份隊籍", "Deactivate this membership"),
        "KEEP_BOUND": L("保留獨立綁定及目前安全限制", "Keep separate binding and current restrictions"),
        "SUSPEND_BOUND": L("暫停帳戶；保留信箱所有權", "Suspend account; retain mailbox ownership"),
        "KEEP_ORIGINAL": L("保留原當事人及紀錄", "Retain original parties and record"),
        "KEEP_EVIDENCE": L("保留不可變歷史證據", "Retain immutable historical evidence"),
    }.get(value, people.get(value, value))


def render_attributions(items, people, choices, changed):
    controls, selectors = [], {}
    fixed = [item for item in items if len(item["choices"]) == 1]
    ui.label(L("每項歸屬須明確選擇；未選不會自動保留或轉移。", "Choose every disposition explicitly; no unselected item is silently retained or transferred."))
    if fixed:
        for item in fixed:
            if item["kind"] in {"membership", "mapping"}:
                ui.label(f"{resource_label(item, people)} · {people[item['personId']]} → {choice_label(item['choices'][0], people)}").style("overflow-wrap:anywhere")
        ui.label(L("原帳戶及同意紀錄保留。下方只更正補當值雙方的身分，同意、豁免及完成狀態維持原有紀錄。", "Original accounts and consent evidence stay unchanged. Select current obligation owners separately below; this is not consent, waiver or fulfilment.")).classes("text-sm")
        with ui.expansion(L("原紀錄與必要隊籍變更", "Original records and required membership changes")).classes("w-full"):
            for item in fixed:
                ui.label(f"{resource_label(item, people)} · {people.get(item['personId'], L('人員資料未能顯示', 'Person details unavailable'))}").style("overflow-wrap:anywhere")
                ui.label(choice_label(item["choices"][0], people))
                with ui.expansion(L("核對紀錄", "Review record")).classes("w-full"):
                    ui.code(json.dumps(item["evidence"], ensure_ascii=False, indent=2)).classes("w-full").style("max-width:100%;overflow:auto")

        def acknowledge(event):
            for item in fixed:
                if event.value:
                    choices[item["key"]] = item["choices"][0]
                else:
                    choices.pop(item["key"], None)
            changed()
        controls.append(ui.checkbox(L("我確認上列原當事人、歷史紀錄及必要隊籍變更", "I confirm the listed original parties, evidence and required membership changes"),
            on_change=acknowledge).props("data-testid=attribution-retain-evidence"))
    duties = [item for item in items if item["kind"] in {"publication", "draft"}]
    if duties:
        ui.label(L("目前安排（不改寫舊版本）", "Current arrangements (older versions are unchanged)")).classes("font-semibold")
        def all_duties(identity):
            for item in duties:
                selectors[item["key"]].set_value(identity)
        with ui.row().classes("gap-2 flex-wrap"):
            for identity, label in people.items():
                controls.append(ui.button(L("全部當值歸屬於 ", "Assign all listed duties to ")+label,
                    on_click=lambda selected=identity: all_duties(selected)).props("outline").style("white-space:normal;min-height:44px"))
    for item in items:
        if len(item["choices"]) == 1:
            continue
        kind = item["kind"]
        evidence = item["evidence"]
        ui.label(resource_label(item, people)).style("overflow-wrap:anywhere")
        ui.label(L("目前：", "Current: ")+people.get(item["personId"], L('人員資料未能顯示', 'Person details unavailable'))).classes("text-sm")
        if kind == "leaves":
            ui.label(L("轉移會保留原請假紀錄並標記不再生效。若目標同日已有紀錄，必須明確選擇取代；更正前後證據和舊發布版本保留。",
                "Transfer retains and retires the source leave. An existing target record needs explicit replacement; before/after evidence and published history remain.")).classes("text-sm")
        def select_value(event, key=item["key"]):
            choices[key] = event.value
            changed()
        control = ui.select({value: choice_label(value, people) for value in item["choices"]},
            label=L("明確歸屬／處理方式", "Explicit attribution / disposition"), on_change=select_value).classes("w-full").props(
                f'data-testid="attribution-{kind}" data-resource="{item["key"]}" data-person="{item["personId"]}"')
        selectors[item["key"]] = control
        controls.append(control)
        if kind in {"account", "membership", "mapping", "leaves", "merge_link"}:
            with ui.expansion(L("核對完整影響", "Review full impact")).classes("w-full"):
                ui.code(json.dumps(evidence, ensure_ascii=False, indent=2)).classes("w-full").style("max-width:100%;overflow:auto")
    return controls
