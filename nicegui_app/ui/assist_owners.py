"""Page-local weekday/seat choices, committed only through the existing form."""
import json
from nicegui.element import Element
from roster_policy.configurable import FRIDAY_FAIR_ORDER, FRIDAY_LIST_ORDER
from nicegui_app.ui.supervisor_summary import FRIDAY_LABELS, friday_criteria
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.person_labels import class_detail, person_options


class AssistOwners(Element, component="assist_owners.js"):
    def __init__(self, value, people, *, on_change=None, rotation=None, friday_people=None):
        super().__init__()
        self._props["initial"] = json.loads(value)
        self._props["rotation"] = json.loads(rotation) if rotation else None
        self._props["fairOrder"] = list(FRIDAY_FAIR_ORDER)
        self._props["allowRotation"] = friday_people is not None
        def choices(directory):
            return [{"value": identity, "label": label} for identity, label in person_options(
                (person.person_id, person.name, class_detail(person.class_name, person.form))
                for person in directory).items()]
        self._props["fridayPeople"] = choices(friday_people or ())
        friday_known = {person.person_id for person in (friday_people or ())}
        selected = set((self._props['rotation'] or {}).get('friday_order', ()))
        selected.update(identity for group in (self._props['rotation'] or {}).get('fallback_groups', ()) for identity in group)
        self._props["fridayPeople"].extend({"value": identity, "label": L("已不在候選名冊，請重選", "No longer in the candidate list; choose again"), "disable": True}
            for identity in sorted(selected - friday_known))
        self._props["people"] = choices(people)
        known = {person.person_id for person in people}
        self._props["people"].extend({"value": identity, "label": L("目前不符合名冊條件，請重選", "Not currently eligible; choose again"), "disable": True}
            for identity in sorted(({row[2] for row in self._props["initial"]} | ({self._props["rotation"]["preferred_substitute"]} if (self._props["rotation"] or {}).get("preferred_substitute") else set())) - known))
        self._props["labels"] = {"day": L("星期", "Weekday"), "seat": L("當值次序", "Duty number"),
            "person": L("搜尋助理首席導學風紀員", "Find an Assistant Head Study Prefect"), "add": L("加入負責設定", "Add ownership"),
            "remove": L("移除負責設定", "Remove ownership"),
            "days": [L(name, en) for name, en in zip(("一", "二", "三", "四", "五"), ("Mon", "Tue", "Wed", "Thu", "Fri"))]}
        self._props["labels"].update({
            "mixed": L("星期一至四固定，星期五輪值", "Fixed Monday–Thursday, Friday rotation"),
            "scope": L("這項規則適用於每次只需一位 Duty Supervisor 的新草稿。", "These rules apply to new drafts with one Duty Supervisor per day."),
            "fixed": L("固定當值人選", "Named prefect"),
            "friday": L("選擇星期五候選人", "Choose Friday candidates"),
            "removeFriday": L("移出星期五名單", "Remove from Fridays"),
            "fridayMode": L("星期五編排方式", "Friday allocation"),
            "modes": [{"value": "fair", "label": L("公平輪值", "Fair rotation")},
                      {"value": "ordered", "label": L("按名單輪值", "List rotation")}],
            "criteria": {key: L(*value) for key, value in FRIDAY_LABELS.items()},
            "ranking": L("依次比較，同分按名單次序。", "Compare from top to bottom. Use the candidate list order to break ties."),
            "ordered": friday_criteria(FRIDAY_LIST_ORDER),
            "fallback": L("固定日優先替補（選填）", "Preferred fixed-day substitute (optional)"),
            "fallbackTitle": L("星期一至四替補次序", "Monday–Thursday replacement order"),
            "fallbackOrder": L("先選優先替補，再選其他助理首席導學風紀員；仍未有人選時，依下列組別次序選人。", "Try the preferred substitute, then other Assistant Head Study Prefects, followed by the groups below in order."),
            "fallbackScope": L("同組按負擔選人。指定後備只適用於這項當值，不會更改網站權限或星期五候選名單。", "Within each group, balance workload. These substitutes apply only to this duty; website permissions and Friday candidates stay unchanged."),
            "fallbackGroup": L("指定後備組", "Substitute group"),
            "fallbackPeople": L("搜尋並選擇組內人員", "Find and select group members"),
            "fallbackEmpty": L("選擇至少一人，或移除此組。", "Select at least one person, or remove this group."),
            "fallbackAdd": L("加入後備組", "Add substitute group"),
            "fallbackRemove": L("移除後備組", "Remove substitute group"),
            "up": L("向上移", "Move up"), "down": L("向下移", "Move down"),
            "missing": L("已不在候選名冊，請重選", "No longer in the candidate list; choose again"),
        })
        if on_change:
            self.on("change", on_change)
