"""On-demand native inputs; date/seat choices remain server-validated intent."""
import json

from nicegui import ui
from nicegui.element import Element
from roster_core.daily_assist import AssistChoice, canonical_choices
from roster_policy import SchoolDay
from roster_policy.configurable import BusinessId, SeatState
from nicegui_app.ui.i18n import day_label
from nicegui_app.ui.date_display import date_range_text
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.person_labels import class_detail, person_options


class DailyAssistControls(Element, component="daily_assist_controls.js"):
    def __init__(self, schedule, choices, people, *, cells=(), saved=False):
        super().__init__()
        self.original = {value.seat: value for value in choices}
        seats = {seat.key: seat for row in schedule.rows if row.business is BusinessId.ASSIST_IN_CHARGE for seat in row.seats}
        self.keys = {key.value: key for key in seats.keys() | self.original.keys()}
        assigned = {cell.key: cell for cell in cells}
        options = person_options((p.person_id, p.name, class_detail(p.class_name, p.form)) for p in people)
        rows = []
        for key in sorted(self.keys.values(), key=lambda item: item.value):
            choice, cell = self.original.get(key), assigned.get(key)
            superseded = choice is not None and choice.status == "superseded"
            weekday = (day_label(SchoolDay(key.duty_date.weekday())) if key.duty_date.weekday() < 5
                       else L("週六", "Saturday") if key.duty_date.weekday() == 5 else L("週日", "Sunday"))
            rows.append(dict(key=key.value, title=f"{date_range_text(key.duty_date, key.duty_date)} · {weekday} · {L(f'第 {key.seat_index} 項', f'Duty {key.seat_index}')}",
                mode="superseded" if superseded else choice.mode if choice else "inherit", person=choice.person_id or "" if choice else "",
                inactive=key not in seats or seats[key].state is not SeatState.REQUIRED,
                history=L("原固定人選已被後續安排取代。", "The original fixed choice was superseded by a later assignment.") if superseded else "",
                historyName=options.get(choice.person_id, "") if superseded else "",
                actual=L("已儲存安排：", "Saved assignment: ") + (cell.prefect_name or "—") if cell else L("尚未生成", "Not generated yet")))
        self._props.update(rows=rows, people=[dict(value=identity, label=label) for identity, label in options.items()], busy=False,
            labels=dict(title=L("選擇每日 Duty Supervisor 人選", "Choose daily Duty Supervisor assignees"), mode=L("選擇方式", "Selection"),
                inherit=L("沿用當值規則", "Follow the duty rules"), random=L("按公平規則隨機選人", "Choose at random under the eligibility and fairness rules"),
                fixed=L("固定人選", "Named prefect"), person=L("助理首席導學風紀員", "Assistant Head Study Prefect"), choose=L("請選擇人員", "Choose a person"),
                invalid=L("目前不在候選名冊；請核對", "Not in the current candidate directory; review"),
                none=L("目前沒有合資格人選。原固定人選仍保留。", "There are no eligible candidates. The original fixed choice is retained."),
                inactive=L("這項當值已停開或移除。可清除原選擇並沿用規則。", "This duty has been closed or removed. You can clear the previous choice and follow the duty rules."),
                superseded=L("歷史選擇已被取代", "Historical choice superseded"), unsaved=L("本頁選擇尚未儲存", "Unsaved choices on this page"),
                original=L("已儲存選擇", "Saved choices") if saved else L("尚未儲存；生成時才儲存", "Not saved; saved only on generation")))

    async def capture(self):
        raw = await ui.run_javascript(f"document.getElementById('c{self.id}')?.querySelector('[data-daily-assist]')?.value ?? null", timeout=5)
        values = json.loads(raw)
        if type(values) is not list or len(values) != len(self.keys):
            raise ValueError("Incomplete daily choices")
        found, choices = set(), []
        for row in values:
            if type(row) is not list or len(row) != 3 or type(row[0]) is not str or row[0] not in self.keys or row[0] in found:
                raise ValueError("Invalid daily choice identity")
            found.add(row[0])
            key, mode, person = self.keys[row[0]], row[1], row[2]
            if mode == "inherit":
                continue
            if mode == "superseded":
                old = self.original.get(key)
                if old is None or old.status != "superseded":
                    raise ValueError("Invalid historical choice")
                choices.append(old)
            else:
                choices.append(AssistChoice(key, mode, person if mode == "fixed" else None))
        return canonical_choices(tuple(choices))

    def set_busy(self, busy):
        self._props["busy"] = busy
        self.update()
