"""Small, lazy two-person correction form; explicit choices, no history copying."""
from nicegui_app.ui.date_display import date_range_text
from nicegui import ui
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.business_labels import business_label

DAY_NAMES = (("MONDAY","星期一","Monday"),("TUESDAY","星期二","Tuesday"),
    ("WEDNESDAY","星期三","Wednesday"),("THURSDAY","星期四","Thursday"),("FRIDAY","星期五","Friday"),
    ("SATURDAY","星期六","Saturday"),("SUNDAY","星期日","Sunday"))


class SchedulingEditor:
    def __init__(self, rows, people, changed, assignments=()):
        self.rows = {row["membershipId"]:row for row in rows}
        self.people, self.controls, self.parts = people, [], []
        ui.label(L("逐人明確更正目前設定；不自動複製另一人的資料。職務、隊籍狀態、帳戶及原批准紀錄不變。",
            "Explicitly correct each person's current settings; nothing is copied automatically. Roles, membership status, accounts and original approvals stay unchanged."))
        for index, (person, label) in enumerate(people.items()):
            with ui.column().classes("w-full gap-2"):
                ui.label(label).classes("font-semibold").style("overflow-wrap:anywhere")
                role_names = {"study_prefect":L("導學風紀", "Study Prefect"), "assistant_head":L("助理首席", "Assistant Head"), "head":L("首席", "Head")}
                options = {key: f"{row['yearStart']}–{row['yearStart']+1} · {role_names[row['role']]}" for key,row in self.rows.items() if row["personId"] == person}
                member = ui.select(options, label=L("明確選擇學年隊籍", "Select school-year membership"), on_change=changed).classes("w-full").props(f"data-testid=scheduling-member-{index}")
                profile_enabled = ui.checkbox(L("更正以下資格資料", "Correct the following profile fields"), on_change=changed).props(f"data-testid=scheduling-profile-{index}")
                form = ui.select(["F.3","F.4","F.5","F.6"], label=L("年級", "Form"), on_change=changed).classes("w-full")
                class_name = ui.input(L("班別", "Class"), on_change=changed).classes("w-full").props(f"data-testid=scheduling-class-{index}")
                mentoring = ui.select({"yes":L("需要", "Required"), "no":L("不需要", "Not required")}, label=L("師徒支援", "Mentoring"), on_change=changed).classes("w-full")
                fixed = ui.select({"NONE":L("無固定星期", "No fixed weekday"), **{key:L(zh,en) for key,zh,en in DAY_NAMES[:5]}},
                    label=L("Assist. in charge 固定星期（不更改職務）", "Assist. in charge fixed weekday (role unchanged)"), on_change=changed).classes("w-full")
                for control in (form,class_name,mentoring,fixed):
                    control.bind_visibility_from(profile_enabled,"value")
                ui.label(L("恆常設定：只改勾選的星期，其他星期不動。", "Recurring availability: only selected weekdays change."))
                weekdays = ui.select({key:L(zh,en) for key,zh,en in DAY_NAMES[:5]}, multiple=True,
                    label=L("修改恆常星期", "Recurring weekdays to change"), on_change=changed).classes("w-full").props(f"data-testid=scheduling-baseline-{index}")
                baseline = ui.select({"yes":L("可當值", "Available"),"no":L("未能當值", "Unavailable")},
                    label=L("所選星期的新設定", "New setting for selected weekdays"), on_change=changed).classes("w-full").props(f"data-testid=scheduling-baseline-value-{index}")
                dated = ui.select({"unchanged":L("不更改日期設定", "Leave date settings unchanged"),"yes":L("指定日期可當值", "Available on selected dates"),"no":L("指定日期未能當值", "Unavailable on selected dates")},
                    value="unchanged", label=L("以下日期範圍的明確設定", "Explicit setting for the date range below"), on_change=changed).classes("w-full").props(f"data-testid=scheduling-dated-{index}")
                part = dict(member=member, profile_enabled=profile_enabled, form=form, class_name=class_name,
                    mentoring=mentoring, fixed=fixed, weekdays=weekdays, baseline=baseline, dated=dated)
                self.parts.append(part)
                self.controls.extend(part.values())
                # Keep dependent edits closed until the selected membership's
                # baseline reaches the browser. Otherwise a quick first edit can
                # be overwritten by the delayed initial value patch (WebKit).
                for key, control in part.items():
                    if key != "member":
                        control.disable()
                hydration = {"generation": 0}
                async def fill(event, part=part, hydration=hydration):
                    hydration["generation"] += 1
                    generation = hydration["generation"]
                    for key, control in part.items():
                        if key != "member":
                            control.disable()
                    if event.value not in self.rows:
                        return
                    current = self.rows[event.value]
                    part["form"].set_value(current["profile"]["form"])
                    part["class_name"].set_value(current["profile"]["class_name"])
                    part["mentoring"].set_value("yes" if current["profile"]["needs_mentoring"] else "no")
                    part["fixed"].set_value(current["profile"]["fixed_general_duty"])
                    # NiceGUI suppresses loopback while applying server values.
                    # Enable input only after the browser has rendered that patch,
                    # not in the same update that installs the initial values.
                    await ui.run_javascript("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))")
                    if generation != hydration["generation"] or part["member"].value != event.value:
                        return
                    for key, control in part.items():
                        if key != "member":
                            control.enable()
                    changed()
                member.on_value_change(fill)
        ui.label(L("日期更正會新增目前管理員的紀錄，不移走原有批准。到期只停止這項更正的適用；不回復過時基準。",
            "A dated correction appends this administrator's decision; it does not move an old approval. Expiry stops its applicability without restoring an obsolete baseline."))
        self.rule = ui.select({"weekly":L("常規規則", "Regular rules"),"cp":L("CP Test Revision 規則", "CP Test Revision rules")},
            label=L("日期更正規則範圍", "Rule scope for dated correction"), on_change=changed).classes("w-full").props("data-testid=scheduling-rule")
        self.start = ui.input(L("開始日期（含）", "Start date (inclusive)"), on_change=changed).props("type=date data-testid=scheduling-start").classes("w-full")
        self.end = ui.input(L("結束日期（含）", "End date (inclusive)"), on_change=changed).props("type=date data-testid=scheduling-end").classes("w-full")
        self.days = ui.select({key:L(zh,en) for key,zh,en in DAY_NAMES}, multiple=True,
            label=L("範圍內適用星期", "Applicable weekdays within the range"), on_change=changed).classes("w-full").props("data-testid=scheduling-days")
        self.controls.extend((self.rule,self.start,self.end,self.days))
        self.adjustments = []
        def mount_adjustments(event):
            if not event.value or self.adjustments:
                return
            with adjustment_body:
                ui.label(L("只更改已選的當值安排，與設定更正一併儲存；任何一項未通過核對，全部不會更改。", "Only selected duties change with the settings. If any check fails, neither change is saved."))
                for index,item in enumerate(assignments):
                    ui.label(f"{date_range_text(item['seat']['date'], item['seat']['date'])} · {business_label(item['seat']['post'], item['seat'].get('postLabel'), item['seat'].get('postLabelZh'))} · {item['personName']}").style("overflow-wrap:anywhere")
                    options = {"KEEP":L("保留原安排", "Keep assignment"),"VACANT":L("明確留空", "Explicit vacancy"),
                        **{key:label for key,label in people.items() if key != item["personId"]}}
                    control = ui.select(options,value="KEEP",label=L("安排處理", "Assignment disposition"),on_change=changed).classes("w-full").props(f"data-testid=scheduling-assignment-{index}")
                    self.adjustments.append((item,control))
                    self.controls.append(control)
        with ui.expansion(L("同時調整已發布當值（選填）", "Also adjust published duties (optional)"),on_value_change=mount_adjustments).classes("w-full") as expansion:
            adjustment_body = ui.column().classes("w-full")
        expansion.props("data-testid=scheduling-adjustments")
        self.controls.append(expansion)

    def values(self, target):
        edits, dated = [], []
        for part in self.parts:
            profile = {}
            if part["profile_enabled"].value:
                if part["mentoring"].value not in {"yes","no"}:
                    raise ValueError("Select mentoring explicitly.")
                profile = {"form":part["form"].value,"class_name":part["class_name"].value,
                    "needs_mentoring":part["mentoring"].value=="yes","fixed_general_duty":part["fixed"].value}
            days = part["weekdays"].value or []
            if days and part["baseline"].value not in {"yes","no"}:
                raise ValueError("Select baseline availability explicitly.")
            if profile or days:
                edits.append({"membershipId":part["member"].value,"profile":profile,
                    "baselineChanges":[{"weekday":day,"allowed":part["baseline"].value=="yes"} for day in days]})
            if part["dated"].value != "unchanged":
                dated.append({"membershipId":part["member"].value,"ruleProfile":self.rule.value,
                    "start":self.start.value,"end":self.end.value,"weekdays":self.days.value or [],
                    "allowed":part["dated"].value=="yes"})
        adjustments = [{"scheduleId":item["scheduleId"],"version":item["version"],"seat":item["seat"],
            "personId":None if control.value == "VACANT" else control.value} for item,control in self.adjustments if control.value != "KEEP"]
        return {"targetId":target,"memberships":edits,"datedChanges":dated,"adjustments":adjustments}


def render_impact(review, people, assignments=()):
    labels = {"class_name":L("班別", "Class"),"form":L("年級", "Form"),
        "needs_mentoring":L("師徒支援", "Mentoring"),"fixed_general_duty":L("固定星期", "Fixed weekday")}
    def display(value):
        if type(value) is bool:
            return L("需要", "Required") if value else L("不需要", "Not required")
        return {"NONE":L("無", "None"), **{key:L(zh,en) for key,zh,en in DAY_NAMES}}.get(value,value)
    def person_name(identity):
        return people.get(identity, L("人員資料未能顯示", "Person details unavailable"))
    def roster_dates(identity):
        dates = sorted({item['seat']['date'] for item in assignments if item['scheduleId'] == identity})
        from nicegui_app.ui.date_display import date_selection_text
        return date_selection_text(dates).replace('\n', ' · ') if dates else L('相關更表', 'Related roster')
    def weekdays(codes):
        names = {key:L(zh,en) for key,zh,en in DAY_NAMES}
        return '、'.join(names[code] for code,_,_ in DAY_NAMES if code in codes) or L('沒有可當值日', 'No available weekdays')
    ui.label(L("本次只更改所選設定；不代表本人同意，也不改寫任何發布版本。", "Only selected inputs change; this does not assert personal consent or rewrite any published version."))
    for item in review["edits"]:
        ui.label(f"{person_name(item['personId'])} · {item['yearStart']}–{item['yearStart']+1}").style("overflow-wrap:anywhere")
        for key in item["selectedFields"]:
            if item["profile"][key] != item["afterProfile"][key]:
                ui.label(f"{labels[key]}: {display(item['profile'][key])} → {display(item['afterProfile'][key])}")
        if item["touchedWeekdays"]:
            ui.label(L("恆常可當值日：", "Recurring available weekdays: ")+weekdays(item["baseline"])+" → "+weekdays(item["afterBaseline"]))
    for item in review["changes"]:
        rule = L('常規更表', 'Regular roster') if item['ruleProfile'] == 'weekly' else 'CP Test Revision'
        ui.label(f"{person_name(item['personId'])} · {rule} · {date_range_text(item['start'], item['end'])} · "+
            L(DAY_NAMES[item["weekday"]][1],DAY_NAMES[item["weekday"]][2])+" · "+
            (L("可當值", "Available") if item["allowed"] else L("未能當值", "Unavailable"))).style("overflow-wrap:anywhere")
    for item in review["assignmentConflicts"]:
        ui.label(roster_dates(item['scheduleId'])+' · '+L('當值安排不符合更正後的設定，請核對替補或留空安排。',
            'Duties do not meet the corrected settings. Review replacements or vacancies.')).props("role=alert").style("overflow-wrap:anywhere")
    for item in review["adjustments"]:
        ui.label(f"{date_range_text(item['seat']['date'], item['seat']['date'])} · {business_label(item['seat']['post'], item['seat'].get('postLabel'), item['seat'].get('postLabelZh'))} → "+(person_name(item["personId"]) if item['personId'] else L("留空待安排", "Leave unassigned"))).style("overflow-wrap:anywhere")
    for item in review.get("preparedPublications",[]):
        ui.label(L("將一併發布更正版本：", "Roster revision to publish together: ")+f"{roster_dates(item['scheduleId'])} · v{item['beforeVersion']} → v{item['afterVersion']}").style("overflow-wrap:anywhere")
