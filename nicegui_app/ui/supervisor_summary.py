"""Explain the saved rotation inputs without claiming a manual choice was automatic."""
from nicegui import ui
from roster_core.assist_seats import friday_ranks, plan_rotation
from nicegui_app.ui.roster_ui_common import L
from roster_policy.configurable import FRIDAY_LIST_ORDER


FRIDAY_LABELS = {
    'friday_duties': ('星期五當值較少', 'Fewer Friday duties'),
    'supervisor_duties': ('主管總次數較少', 'Fewer supervisor duties overall'),
    'last_friday': ('上次輪值較早', 'Longest since last Friday duty'),
}


def friday_method(priorities):
    if tuple(priorities) == FRIDAY_LIST_ORDER:
        return L('星期五按名單輪值', 'Friday list rotation')
    return L('星期五公平輪值', 'Fair Friday rotation')


def friday_criteria(priorities):
    if tuple(priorities) == FRIDAY_LIST_ORDER:
        return L('由上次星期五當值成員的下一位開始，略過不合資格者。未有紀錄則由首位開始。',
                 'Continue after the last listed member assigned on a Friday. Skip ineligible members. Start at the top if there is no record.')
    labels = [L(*FRIDAY_LABELS[key]) for key in priorities]
    return ' → '.join(labels + [L('名單次序', 'List order')])


def render_supervisor_summary(plan):
    rotation = plan_rotation(plan)
    if rotation is None:
        return
    names = {person.id: person.name for person in plan.people}
    ranking = friday_ranks(rotation, plan.supervisor_history)
    history = {person: (friday, total, last) for person, friday, total, last in plan.supervisor_history}
    year = plan.schedule.dates[-1].year
    with ui.expansion(L("星期五輪值依據", "Friday rotation basis")).classes(
            "sy-rotation-basis w-full").props("data-testid=supervisor-ranking"):
        ui.label(friday_criteria(rotation.friday_priorities)).classes('font-medium')
        ui.label(L("主管次數按生成時的已發布安排及更正計算。最終人選仍視乎當日資格、手動調整和鎖定。",
                   "Supervisor counts include published duties and corrections at generation. Eligibility, edits and locks can change the final choice.")
                 ).classes("text-sm text-[var(--sy-muted)]")
        with ui.element("div").classes("sy-rotation-scroll").props(
                'tabindex=0 role=region aria-label="' + L("星期五輪值排序", "Friday rotation ranking") + '"'):
            with ui.element("table").classes("sy-rotation-table"):
                with ui.element("thead"):
                    with ui.element("tr"):
                        for heading in (L("次序", "Rank"), L("成員", "Member"), L("週五", "Fridays"),
                                        L("總計", "Total"), L("上次週五", "Last Friday")):
                            with ui.element("th").props("scope=col"):
                                ui.label(heading)
                with ui.element("tbody"):
                    for index, identity in enumerate(sorted(ranking, key=ranking.get), 1):
                        friday, total, day = history.get(identity, (0, 0, None))
                        last = L("未有紀錄", "No record")
                        if day:
                            last = f"{day.day}/{day.month}" + (f"/{day.year}" if day.year != year else "")
                        with ui.element("tr"):
                            with ui.element("td"):
                                ui.label(str(index))
                            with ui.element("th").props("scope=row"):
                                ui.label(names.get(identity, L("已離開名冊的成員", "Member no longer in roster")))
                            for value in (friday, total, last):
                                with ui.element("td"):
                                    ui.label(str(value))
