"""On-demand native inputs; date/seat choices remain server-validated intent."""
from collections import Counter
import json

from nicegui import ui
from nicegui.element import Element
from roster_core.daily_assist import AssistChoice, canonical_choices
from roster_policy.configurable import BusinessId, SeatState
from nicegui_app.ui.date_display import date_range_text, weekday_text
from nicegui_app.ui.roster_ui_common import L
from nicegui_app.ui.person_labels import class_detail, person_options


class DailyAssistControls(Element, component="daily_assist_controls.js"):
    def __init__(self, schedule, choices, people, *, cells=(), policies=None, saved=False, pending=False):
        super().__init__()
        self.original = {value.seat: value for value in choices}
        seats = {seat.key: seat for row in schedule.rows if row.business is BusinessId.ASSIST_IN_CHARGE for seat in row.seats}
        from roster_core.assist_seats import missing_assist_seats
        gaps = set()
        rotations = set()
        for day, policy in (policies or {}).items():
            if policy.supervisor_rotation is not None:
                rotations.add(day)
            elif not saved:
                required = [seat.key for seat in seats.values()
                            if seat.key.duty_date == day and seat.state is SeatState.REQUIRED]
                gaps.update((day, seat) for _, seat in missing_assist_seats(policy.businesses[0], required))
        self.keys = {key.value: key for key in seats.keys() | self.original.keys()}
        assigned = {cell.key: cell for cell in cells}
        options = person_options((p.person_id, p.name, class_detail(p.class_name, p.form)) for p in people)
        per_day = Counter(key.duty_date for key in self.keys.values())
        period = date_range_text(min(per_day), max(per_day)) if per_day else ""
        across_years = bool(per_day) and min(per_day).year != max(per_day).year
        rows = []
        for key in sorted(self.keys.values(), key=lambda item: item.value):
            choice, cell = self.original.get(key), assigned.get(key)
            superseded = choice is not None and choice.status == "superseded"
            day = key.duty_date
            title = f"{weekday_text(day)} {day.day}/{day.month}"
            if across_years:
                title += f"/{day.year}"
            if per_day[day] > 1 or key.seat_index > 1:
                title += L(f" · 第 {key.seat_index} 席", f" · Seat {key.seat_index}")
            rows.append(dict(key=key.value, title=title, needsOwner=(day, key.seat_index) in gaps,
                rotation=day in rotations,
                mode="superseded" if superseded else choice.mode if choice else "inherit", person=choice.person_id or "" if choice else "",
                inactive=key not in seats or seats[key].state is not SeatState.REQUIRED,
                history=L("原固定人選已被後續安排取代。", "The original fixed choice was superseded by a later assignment.") if superseded else "",
                historyName=options.get(choice.person_id, "") if superseded else "",
                actual=L("原安排：", "Current: ") + (cell.prefect_name or "—") if cell else ""))
        self._props.update(rows=rows, period=period, pending=pending, people=[dict(value=identity, label=label) for identity, label in options.items()], busy=False,
            labels=dict(title=L("每日主管人選", "Daily supervisors"), mode=L("選擇方式", "Selection"),
                inherit=L("沿用當值規則", "Use duty rules"), random=L("按公平規則抽選", "Fair draw"),
                missing=L("未設定固定人選", "No fixed assignee"),
                fill=L("餘下 {n} 席公平抽選", "Fair draw for {n} seats"),
                undo=L("撤回這次抽選", "Undo group draw"),
                rotation=L("當日已採用主管輪值，請改選。", "Supervisor rotation applies. Change this selection."),
                fixed=L("固定人選", "Named prefect"), person=L("助理首席導學風紀員", "Assistant Head Study Prefect"), choose=L("請選擇人員", "Choose a person"),
                invalid=L("目前不在候選名冊；請核對", "Not in the current candidate directory; review"),
                none=L("目前沒有合資格人選。原固定人選仍保留。", "There are no eligible candidates. The original fixed choice is retained."),
                inactive=L("這項當值已停開或移除。可清除原選擇並沿用規則。", "This duty has been closed or removed. You can clear the previous choice and follow the duty rules."),
                superseded=L("歷史選擇已被取代", "Historical choice superseded"), unsaved=L("尚未儲存", "Unsaved changes"),
                submitted=L("上次提交的選擇", "Submitted choices"),
                original=L("已儲存選擇", "Saved choices") if saved else L("生成草稿時一併儲存", "Saved when you create the draft")))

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

    def show_submitted(self):
        self._props["pending"] = True
        self.set_busy(True)

    def set_busy(self, busy):
        self._props["busy"] = busy
        self.update()
