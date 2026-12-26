"""Mobile-first ordinary workflow backed by immutable dated revisions."""
from datetime import date, timedelta
from functools import partial
from nicegui_app.ui.i18n import current_locale, render_locale
from nicegui_app.ui.date_display import date_range_text, date_selection_text
from uuid import uuid4

from nicegui_app.ui.collaboration_policy_labels import missing_policy_settings
from nicegui import run, ui
from nicegui_app.access_context import AccessMode

from roster_core.policy_settings import PolicyNotFound
from roster_core.cp_draft import CpDraft
from roster_core.schedule_draft import draft_kind
from roster_core.publication import PublicationId
from roster_policy import AssistAssignmentMode
from roster_policy.configurable import ApprovedUnavailable, ScheduleExceptions, SeatKey, row_for_seat, rows_by_seat
from nicegui_app.ui.roster_context import get_roster_workflow as get_workflow
from nicegui_app.services.dated_draft_types import DatedDraftSnapshot
from nicegui_app.services.dated_editor import DatedEditor
from nicegui_app.services.roster_presentation import SERVICE_NAMES, draft_post_title
from nicegui_app.services.daily_assist import DailySelectionError
from nicegui_app.services.publication_types import ApprovalAttestation
from nicegui_app.ui.components import dialog
from nicegui_app.ui.publication_dialog_attempt import PublicationDialogAttempt
from nicegui_app.ui.dated_save_attempt import DatedSaveAttempt
from nicegui_app.ui.roster_context import navigate_to
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _next_monday, _open_roster_export_dialog
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.reference_details import reference_details
from nicegui_app.ui.roster_context import roster_shell as page_shell
from nicegui_app.ui.roster_ui_common import (
    L, status_text, install_roster_styles as _styles, run_roster_action as _run, show_receipt as _receipt,
    show_backup_recovery, show_command_reference,
)
from nicegui_app.ui.roster_tasks import (
    render_hub_navigation, render_saved_heading, render_editor_context, render_saved_rosters,
    detail_destination, return_destination, history_context,
    dates_text, snapshot_version_text, render_snapshot_identity,
)


def _show_roster_result(label, result):
    _receipt(label, result)
    if isinstance(result.snapshot, DatedDraftSnapshot):
        state = L("草稿已儲存", "Draft saved")
    else:
        state = L("更表已發布", "Roster published")
    message = f"{state} · v{result.snapshot.version}"
    if result.backup_status == "pending":
        message += L("。備份待修復，暫停後續寫入。", ". Backup repair required before further changes.")
    label.set_text(message)


def _parse_regular_inputs(values):
    if (not isinstance(values, dict) or not isinstance(values.get("week"), str)
            or not isinstance(values.get("weight"), str)):
        raise ValueError("The displayed generation fields are unavailable.")
    monday = date.fromisoformat(values["week"])
    weight = float(values["weight"])
    if monday.weekday() != 0 or not .8 <= weight <= 2.:
        raise ValueError("Select a Monday and a weight from 0.8 to 2.0.")
    return monday, weight


async def _capture_regular_inputs(week_id: int, weight_id: int | None = None):
    """Read the visible final input, not a possibly delayed NiceGUI value event."""
    values = await ui.run_javascript(f"""(() => {{
        const read = id => {{
            const node = document.getElementById('c' + id);
            const input = node?.matches('input') ? node : node?.querySelector('input');
            return input?.value ?? null;
        }};
        return {{week: read({week_id}), weight: {f"read({weight_id})" if weight_id is not None else "'1'"}}};
    }})()""", timeout=5)
    return _parse_regular_inputs(values)


async def _capture_generation_inputs(week, weight, closed, mode):
    """Freeze the actual displayed configuration in one browser observation."""
    values = await ui.run_javascript(f"""(() => {{
        const node = id => document.getElementById('c' + id);
        const read = id => {{const e=node(id);return (e?.matches('input')?e:e?.querySelector('input'))?.value ?? null;}};
        return {{week:read({week}),weight:{f'read({weight})' if weight is not None else "'1'"},
          closed:{list(closed)}.map(id=>{{const e=node(id);return (e?.matches('[role=checkbox]')?e:e?.querySelector('[role=checkbox]'))?.getAttribute('aria-checked') ?? null;}}),
          mode:{f"Array.from(node({mode})?.querySelectorAll('[role=radio]') ?? []).findIndex(e=>e.getAttribute('aria-checked')==='true')" if mode is not None else '0'}}};
    }})()""", timeout=5)
    monday, multiplier = _parse_regular_inputs(values)
    selected = values.get('closed')
    if (type(selected) is not list or len(selected) != len(closed) or
            any(value not in {'true', 'false'} for value in selected) or
            type(values.get('mode')) is not int or values['mode'] not in (0, 1)):
        raise ValueError('The displayed closures or Assist mode are unavailable.')
    return monday, multiplier, tuple(i for i, value in enumerate(selected) if value == 'true'), (
        AssistAssignmentMode.LEGACY_FIXED_WEEKDAY.value, AssistAssignmentMode.FLEXIBLE_WEEKLY.value)[values['mode']]


def _regular_schedule(workflow, monday, closed):
    from roster_policy.configurable import compile_weekly, default_weekly_policy
    from roster_core.dated_draft import _compiled_policy_schedule
    from nicegui_app.services.policy_calendars import calendar_years, select_calendar_week
    year = monday.year if monday.month >= 9 else monday.year - 1
    calendars = ()
    try:
        revision = workflow.policy_current(year)
        policy = revision.policy
    except PolicyNotFound:
        revision, policy = None, default_weekly_policy()
    if revision is not None:
        calendars = tuple(workflow.policy_calendar(value) for value in calendar_years(monday))
        selected, effective, events = select_calendar_week(revision, monday, calendars,
            tuple((item.year_start, item.revision) for item in calendars))
    exceptions = ScheduleExceptions(closed_dates=tuple(monday + timedelta(days=i) for i in closed))
    schedule = (_compiled_policy_schedule(selected, monday, exceptions, None, effective, events) if revision is not None else
                compile_weekly(policy, monday, exceptions=exceptions))
    return schedule, revision, calendars


def _calendar_dates(values):
    """A short date key inside a roster or event whose year is already shown."""
    days = sorted(values)
    short = lambda day: f'{day.day}/{day.month}'
    if len(days) <= 5 and days[0].year == days[-1].year:
        if len(days) > 1 and (days[-1] - days[0]).days + 1 == len(days):
            return f'{short(days[0])}–{short(days[-1])}'
        return L('、', ', ').join(short(day) for day in days)
    return date_selection_text(days).replace('\n', ' · ')


def _event_summary(events, days, *, schedule=None, daily_names=None, activity=False):
    from nicegui_app.ui.policy_calendar import calendar_service_names
    names = calendar_service_names((schedule.policy,)) if schedule is not None else {}
    daily_names = daily_names or {}
    lines = []
    for event in events:
        dates = tuple(day for day in days if event.start <= day <= event.end)
        if not dates:
            continue
        period = (date_range_text(dates[0], dates[-1]) if len(dates) == (dates[-1] - dates[0]).days + 1
                  else date_selection_text(dates).replace('\n', ' · '))
        prefix = f'{period} · {event.name}'
        if event.close_all:
            effect = L('整日停開', 'Closed all day') if activity else L('常規服務整日停開', 'Regular services closed all day')
        elif not event.services and event.window is None:
            effect = L('沿用當日規則', 'Uses the day’s rules')
        else:
            def targets(groups):
                return L('、', ', ').join(label if selected == set(dates) else
                    f'{_calendar_dates(selected)} {label}' for (_, label), selected in groups.items())

            requested = {}
            for service in event.services:
                for day in dates:
                    label = (daily_names.get(day, names).get(service.value) or SERVICE_NAMES.get(service)
                             or L('當期未列入的服務', 'Service outside current rules'))
                    requested.setdefault((service, label), set()).add(day)
            scope = targets(requested) if requested else L('所有服務', 'All services')
            timing = L('指定服務停開', 'Services closed') if event.window is None else L(
                f'{event.window.start}–{event.window.end} 停開', f'Closed for {event.window.start}–{event.window.end}')
            effect = f'{timing} · {scope}'
            if schedule is not None:
                affected = {}
                for row in schedule.rows:
                    for seat in row.seats:
                        context = seat.context or row
                        if (seat.key.duty_date in dates and seat.state.value == 'business_closed'
                                and event.closes_service(row.business, context.service)):
                            name = daily_names.get(seat.key.duty_date, names).get(row.business.value, context.business_name)
                            affected.setdefault((row.business, name), set()).add(seat.key.duty_date)
                if affected:
                    effect = f'{timing} · {targets(affected)}'
                else:
                    period = f'{event.window.start}–{event.window.end} · ' if event.window else ''
                    effect = f'{period}{scope} · ' + L('沒有受影響的當值', 'No affected duties')
        lines.append(f'{prefix} · {effect}')
    return '\n'.join(lines)


def _plan_event_summary(plan, events, *, activity=False):
    from nicegui_app.ui.policy_calendar import calendar_service_names
    daily = {day: calendar_service_names((ref.policy,)) for day, ref in getattr(plan, 'effective_policies', ())}
    return _event_summary(events, plan.schedule.dates, schedule=plan.schedule, daily_names=daily, activity=activity)


def _calendar_summary(calendars, days, *, include_uniform_dates=True, schedule=None):
    lines = []
    for snapshot in calendars:
        if snapshot.calendar is None:
            continue
        grouped = {}
        for day in days:
            if snapshot.year_start == (day.year if day.month >= 9 else day.year-1):
                reference = snapshot.calendar.for_date(day)
                grouped.setdefault(reference.revision, []).append(day)
        for version, dates in grouped.items():
            label = L(f'規則 v{version}', f'Rules v{version}')
            if not include_uniform_dates:
                lines.append(label if len(dates) == len(days) else f'{_calendar_dates(dates)} · {label}')
            else:
                lines.append(f'{label}\n{date_selection_text(dates)}')
        if snapshot.calendar.events:
            from nicegui_app.ui.policy_calendar import calendar_service_names
            daily = {day: calendar_service_names((snapshot.calendar.for_date(day).policy,))
                     for dates in grouped.values() for day in dates}
            summary = _event_summary(snapshot.calendar.events, days, schedule=schedule, daily_names=daily)
        else:
            summary = ''
        if summary:
            lines.append(summary)
    return ('\n\n' if include_uniform_dates else '\n').join(lines)


def _policies_by_day(revision, calendars, days):
    if revision is None:
        return {}
    result = {}
    for day in days:
        year = day.year if day.month >= 9 else day.year-1
        calendar = next((item.calendar for item in calendars if item.year_start == year), None)
        result[day] = calendar.for_date(day).policy if calendar else revision.policy
    return result


def _rotation_summary(rotations):
    from nicegui_app.ui.date_display import weekday_selection_text
    from roster_policy import SchoolDay
    from roster_policy.configurable import FRIDAY_LIST_ORDER
    fixed = [SchoolDay(day.weekday()) for day in rotations if day.weekday() != 4]
    friday = next((rule for day, rule in rotations.items() if day.weekday() == 4), None)
    parts = []
    if fixed:
        parts.append(weekday_selection_text(fixed) + L("固定人選", " · Named prefects"))
    if friday is not None:
        parts.append(L("星期五按名單輪值", "Friday · List rotation") if friday.friday_priorities == FRIDAY_LIST_ORDER
                     else L("星期五公平輪值", "Friday · Fair rotation"))
    return L("，", " / ").join(parts)


def _assist_context(schedule):
    """Only date/Assist-seat structure binds page-local daily choices."""
    from roster_policy.configurable import BusinessId
    return tuple((seat.key, seat.state) for row in schedule.rows
                 if row.business is BusinessId.ASSIST_IN_CHARGE for seat in row.seats)


def _register_leave_guard(locked, receipt, *, daily_pending=None):
    """Retain this existing page's generation/editor recovery before navigation."""
    from nicegui_app.ui.trial_navigation import register_page_leave_guard, confirm_native_page_leave
    async def leave():
        if receipt.is_deleted:
            return True
        if locked():
            receipt.set_text(L('操作尚在處理或結果待核對；請保留原頁及操作編號。',
                'An operation is active or needs reconciliation; retain this page and its command identity.'))
            return False
        if daily_pending:
            from nicegui_app.ui.trial_navigation import confirm_page_discard
            accepted = await confirm_page_discard(L(
                "每日人選的儲存結果尚未確認。離開會失去此頁的核對及重試選項，已送出的操作不會取消。",
                "The daily choices are not yet confirmed. Leaving drops the check and retry options. It will not cancel the submission."))
        else:
            accepted = await confirm_native_page_leave()
        if locked():
            receipt.set_text(L('操作狀態已改變，原頁保留，請先核對。',
                'The operation state changed; the original page is retained for reconciliation.'))
            return False
        return accepted
    register_page_leave_guard(leave)
    return leave


def render_hub(*, history=False, page=1, mode="weekly"):
    if mode == "custom":
        from nicegui_app.ui.custom_rosters import render_custom_hub
        render_custom_hub(history=history, page=page)
        return
    if mode == "cp":
        from nicegui_app.ui.cp_rosters import render_cp_hub
        render_cp_hub(history=history, page=page)
        return
    _styles()
    workflow = get_workflow()
    with (
        page_shell("/rosters", compact=True, workspace=True),
        render_locale(current_locale()),
        ui.column().classes("sy-dated-work sy-weave-hub sy-weekly-workspace") as week_area,
    ):
        def deny_generation():
            from nicegui_app.ui.member_mutation import remove_protected_content
            if not week_area.is_deleted:
                remove_protected_content(week_area)

        render_hub_navigation('weekly', history=history)
        if history:
            from nicegui_app.ui.trial_navigation import register_page_leave_guard
            register_page_leave_guard(lambda: True)
        if not history:
            initial_week = _next_monday()
            requested_week = ui.context.client.request.query_params.get('week', '')
            if requested_week:
                try:
                    selected_week = date.fromisoformat(requested_week)
                    if selected_week.weekday() == 0:
                        initial_week = selected_week
                except ValueError:
                    pass
            overview = workflow.dashboard_summary(initial_week)
            if not overview["hasPrefects"]:
                ui.label(L("先建立名冊，再開始排班。", "Set up the directory before generating."))
                ui.button(L("建立名冊", "Set up directory"), on_click=lambda: navigate_to("/prefects"))
                return
            selected_week = initial_week
            saved = overview["selectedWeek"]

            def move_week(days):
                if selected_week is not None and week.enabled:
                    week.set_value((selected_week + timedelta(days=days)).isoformat())

            with ui.column().classes("sy-roster-week-input w-full"):
                with ui.element("div").classes("sy-week-heading").props("role=status aria-atomic=true"):
                    period = ui.label().props("role=heading aria-level=2 data-testid=dated-generation-summary")
                    status_label = ui.label().classes("sy-week-status")
                with ui.element("div").classes("sy-week-controls"):
                    with ui.element("div").classes("sy-week-picker"):
                        previous = ui.button(icon="chevron_left", on_click=lambda: move_week(-7)).props(
                            f'flat round data-testid=dated-previous-week aria-label="{attr(L("上一週", "Previous week"))}"')
                        week = ui.input(L("週一日期", "Monday"), value=initial_week.isoformat()).props("type=date data-testid=dated-week")
                        following = ui.button(icon="chevron_right", on_click=lambda: move_week(7)).props(
                            f'flat round data-testid=dated-next-week aria-label="{attr(L("下一週", "Next week"))}"')
                    actions = ui.element("div").classes("sy-week-actions")
                planning_summary = ui.label().classes("text-sm").style("white-space:pre-line").props("role=status")
                daily_summary = ui.label().classes("text-sm").props("data-testid=daily-assist-summary")
            feedback = ui.column().classes("sy-week-feedback w-full gap-2")

            with feedback:
                receipt = ui.label().classes("sy-dated-receipt").props("role=status aria-live=polite data-testid=dated-generation-receipt")
            backup_pending = [False]
            choices = {"closed": set(), "mode": AssistAssignmentMode.LEGACY_FIXED_WEEKDAY.value}
            weight_control = [None]
            rotation_note = [None]
            closed_controls, mode_control = [], [None]
            policy_opening = [False]
            unresolved_command = [None]
            with ui.expansion().classes("w-full sy-roster-generation-options").props("data-testid=dated-generation-options") as options:
                option_actions = ui.row().classes("w-full items-start gap-2")
                container = ui.column().classes("w-full gap-2")
                rule_actions = ui.row().classes("w-full items-start gap-2")
                from nicegui_app.ui.roster_themes import roster_theme_select
                roster_theme_select()
            mounted = [False]
            def mount_options(event):
                if not event.value or mounted[0]:
                    return
                mounted[0] = True
                with container:
                    async def open_settings():
                        if busy[0] or daily_opening[0] or policy_opening[0] or unresolved_command[0] is not None:
                            return
                        policy_opening[0] = True
                        settings_button.disable()
                        try:
                            selected, _ = await _capture_regular_inputs(week.id)
                            if settings_button.is_deleted:
                                return
                            year = selected.year if selected.month >= 9 else selected.year - 1
                            from nicegui_app.ui.policy_settings import open_policy_settings
                            await open_policy_settings(workflow, year=year, on_saved=policy_saved,
                                return_focus_id=settings_button.id, week_start=selected)
                            if not planning_summary.is_deleted:
                                refresh_planning_context()
                        except (ValueError, TypeError, TimeoutError, RuntimeError):
                            if not receipt.is_deleted:
                                receipt.set_text(L("請先選擇有效週次；如連線中斷，請重試。", "Choose a valid week; retry if the connection was interrupted."))
                        finally:
                            policy_opening[0] = False
                            if not settings_button.is_deleted:
                                settings_button.enable()
                    ui.label(L("勾選該週整日停開的日子", "Select any full-day closures for this week")).classes("font-semibold")
                    with ui.row().classes("w-full gap-1"):
                        for index, name in enumerate((L("週一", "Mon"), L("週二", "Tue"), L("週三", "Wed"), L("週四", "Thu"), L("週五", "Fri"))):
                            def changed(event, day=index):
                                if event.value == (day in choices["closed"]):
                                    return
                                choices["closed"].add(day) if event.value else choices["closed"].discard(day)
                                if receipt.text and receipt.text == choices.pop("missing_owner_notice", None):
                                    receipt.set_text("")
                                refresh_planning_context()
                            closed_controls.append(ui.checkbox(name, on_change=changed).props(f'data-testid=dated-closed-{index}'))
                    ui.label(L("主管輪值及分配規則", "Supervisor rotation and allocation rules")).classes("font-semibold")
                    mode_control[0] = ui.radio({AssistAssignmentMode.LEGACY_FIXED_WEEKDAY.value: L("固定星期", "Fixed weekday"),
                              AssistAssignmentMode.FLEXIBLE_WEEKLY.value: L("每週彈性", "Flexible weekly")},
                             value=choices["mode"], on_change=lambda e: (choices.update(mode=e.value), refresh_planning_context())).props('data-testid=dated-assist-mode')
                    rotation_note[0] = ui.label()
                    weight_control[0] = ui.number(L("歷史公平權重", "Historical fairness weight"), value=1.0, min=.8, max=2., step=.1).classes('w-full').props('data-testid=dated-history-weight')
                with rule_actions:
                    settings_button = ui.button(L("崗位與排班規則", "Posts and scheduling rules"), on_click=open_settings).props("outline no-caps data-testid=dated-policy-settings")
                refresh_planning_context()
            options.on_value_change(mount_options)
            leave_opening = [False]
            async def manage_leave():
                if leave_opening[0]:
                    return
                leave_opening[0] = True
                try:
                    selected, _ = await _capture_regular_inputs(week.id)
                except (ValueError, TypeError, TimeoutError, RuntimeError):
                    leave_opening[0] = False
                    receipt.set_text(L("請先選擇有效週一日期。", "Choose a valid Monday first."))
                    return
                from nicegui_app.ui.regular_leave import open_regular_leave
                try:
                    await open_regular_leave(workflow, selected)
                finally:
                    leave_opening[0] = False
            with option_actions:
                leave_button = ui.button(L("登記排表請假", "Record leave for this week"), icon="event_busy", on_click=manage_leave).props("outline no-caps data-testid=dated-manage-leave")
                calendar_button = ui.button(L('校務日曆', 'School calendar'), icon='date_range').props(
                    'outline no-caps data-testid=dated-school-calendar')
            daily_choices = [()]
            daily_context = [None]
            calendar_context = [()]
            stale_choices = [False]
            week_choices = {}

            def update_actions():
                if receipt.is_deleted:
                    return
                available = not busy[0] and unresolved_command[0] is None
                week.set_enabled(available)
                previous.set_enabled(available and selected_week is not None and selected_week.toordinal() > 7)
                following.set_enabled(available and selected_week is not None and (date.max - selected_week).days >= 7)
                generate_button.set_visibility(saved is None)
                generate_button.set_enabled(available and not stale_choices[0])
                open_button.set_visibility(saved is not None)
                open_button.set_enabled(available)
                clear_daily_button.set_enabled(available and bool(daily_choices[0]))

            def show_week(record):
                nonlocal saved
                saved = record
                status = saved["status"] if saved else None
                container.set_visibility(not saved)
                supervisor_button.set_visibility(not saved)
                leave_button.set_visibility(status in (None, "draft"))
                if saved:
                    options.set_text(L("請假、排表與顯示設定", "Leave, scheduling and display settings") if status == "draft"
                                     else L("排表與顯示設定", "Scheduling and display settings"))
                    options.props(remove="caption")
                else:
                    options.set_text(L("停開日與生成選項", "Closures and generation options"))
                    caption = L("請假、主管人選、規則及顯示主題", "Leave, supervisors, rules and display theme")
                    options.props(f'caption="{caption}"')
                status_label.set_text(f"{status_text(status)} · v{saved['version']}" if saved else "")
                generate_button.set_text(L("生成草稿", "Generate draft") if selected_week else L("選擇星期一", "Choose a Monday"))
                generate_button.set_icon("calendar_month" if selected_week else "edit_calendar")
                if saved:
                    label, icon = {
                        "draft": (L("核對草稿", "Review draft"), "fact_check"),
                        "published": (L("查看已發布更表", "View published roster"), "description"),
                        "withdrawn": (L("查看已撤回更表", "View withdrawn roster"), "history"),
                    }[status]
                    open_button.set_text(label)
                    open_button.set_icon(icon)
                    open_button.props(f"data-testid=dated-open-{status}")
                    planning_summary.set_text("")
                    daily_summary.set_visibility(False)
                    clear_daily_button.set_visibility(False)
                update_actions()

            def refresh_planning_context(_=None):
                nonlocal selected_week, receipt
                try:
                    selected = date.fromisoformat(str(week.value))
                    if selected.weekday() != 0:
                        selected = None
                except ValueError:
                    selected = None
                if selected != selected_week:
                    # Date-specific choices belong to this open page and their original week.
                    if selected_week is not None:
                        if choices["closed"] or daily_choices[0]:
                            week_choices[selected_week] = (choices["closed"], daily_choices[0], daily_context[0])
                        else:
                            week_choices.pop(selected_week, None)
                    selected_week = selected
                    choices["closed"], daily_choices[0], daily_context[0] = week_choices.get(selected, (set(), (), None))
                    for index, control in enumerate(closed_controls):
                        control.set_value(index in choices["closed"])
                    if not backup_pending[0]:
                        receipt.set_text("")
                        # Remove the previous week's expandable reference, keeping the live region and leave guard.
                        for child in list(feedback):
                            if child is not receipt:
                                child.delete()
                    current = workflow.dashboard_summary(selected) if selected else None
                    show_week(current["selectedWeek"] if current else None)
                    show_recent(current["recentWeeks"] if current else [])
                if selected is None:
                    period.set_text(L("選擇當值週", "Choose the duty week"))
                    planning_summary.set_text("")
                    calendar_button.set_visibility(False)
                    daily_summary.set_visibility(False)
                    clear_daily_button.set_visibility(False)
                    stale_choices[0] = False
                    update_actions()
                    return
                period.set_text(date_range_text(selected, selected + timedelta(days=4)))
                if saved:
                    calendar_button.set_visibility(True)
                    return
                try:
                    schedule, revision, calendars = _regular_schedule(workflow, selected, choices['closed'])
                    calendar_button.set_visibility(revision is not None)
                    calendar_context[0] = tuple((item.year_start, item.revision) for item in calendars)
                    if mode_control[0] is not None:
                        from roster_policy.configurable import SeatState
                        policies = _policies_by_day(revision, calendars, schedule.dates)
                        open_days = {key.duty_date for key, state in _assist_context(schedule) if state is SeatState.REQUIRED}
                        rotations = {day: p.supervisor_rotation for day, p in policies.items()
                                     if day in open_days and p.supervisor_rotation is not None}
                        mode_control[0].set_visibility(bool(open_days - rotations.keys()))
                        rotation_note[0].set_text(_rotation_summary(rotations))
                        rotation_note[0].set_visibility(bool(rotations))
                    stale_choices[0] = bool(daily_choices[0] and daily_context[0] != _assist_context(schedule))
                    closures = date_selection_text(selected + timedelta(days=i) for i in choices['closed'])
                    details = []
                    if closures:
                        details.append(L(f'整日停開：{closures}', f'Full-day closures: {closures}'))
                    if any(item.calendar for item in calendars):
                        details.append(_calendar_summary(calendars, schedule.dates, include_uniform_dates=False, schedule=schedule))
                    planning_summary.set_text("\n".join(details))
                    if stale_choices[0]:
                        daily_summary.set_text(L('週次或 Duty Supervisor 安排已改變。請核對或清除原有人選。',
                            'The week or Duty Supervisor duties changed. Review or clear the retained choices.'))
                    elif daily_choices[0]:
                        count = len(daily_choices[0])
                        daily_summary.set_text(L(f'已選 {count} 席主管，生成草稿時儲存。',
                            f'Supervisor choices for {count} seat{"s" if count != 1 else ""} will be saved with the draft.'))
                    else:
                        daily_summary.set_text('')
                except (ValueError, TypeError):
                    calendar_button.set_visibility(False)
                    stale_choices[0] = bool(daily_choices[0])
                    planning_summary.set_text("")
                    period.set_text(L("請選有效的週一日期。", "Choose a valid Monday."))
                daily_summary.set_visibility(bool(daily_choices[0]))
                clear_daily_button.set_visibility(bool(daily_choices[0]))
                update_actions()

            async def open_school_calendar():
                calendar_button.disable()
                try:
                    selected, _ = await _capture_regular_inputs(week.id)
                    year = selected.year if selected.month >= 9 else selected.year - 1
                    from nicegui_app.ui.policy_calendar import open_policy_calendar
                    await open_policy_calendar(workflow, year=year, run_action=_run, return_to_planning=refresh_planning_context)
                except (ValueError, TypeError, TimeoutError, RuntimeError):
                    receipt.set_text(L('未能開啟校務日曆，請核對當值週。', 'Could not open the school calendar. Check the duty week.'))
                finally:
                    if not calendar_button.is_deleted:
                        calendar_button.enable()

            calendar_button.on_click(open_school_calendar)
            def policy_saved(result):
                receipt.set_text(L(f'規則已儲存 · v{result.policy_revision.revision}；本頁選擇保留，尚未生成或發布。',
                    f'Rules saved · v{result.policy_revision.revision}; page choices retained, nothing generated or published.'))
                refresh_planning_context()
            daily_opening = [False]
            async def daily_options():
                if busy[0] or daily_opening[0] or unresolved_command[0] is not None:
                    return
                daily_opening[0] = True
                from nicegui_app.ui.daily_assist import open_generation_choices
                try:
                    selected, _, closed, mode = await _capture_generation_inputs(week.id,
                        weight_control[0].id if weight_control[0] is not None else None,
                        [control.id for control in closed_controls], mode_control[0].id if mode_control[0] is not None else None)
                    choices.update(closed=set(closed), mode=mode)
                    schedule, selected_revision, calendars = _regular_schedule(workflow, selected, closed)
                    def keep(values):
                        daily_choices[0] = values
                        daily_context[0] = _assist_context(schedule)
                        receipt.set_text("")
                        refresh_planning_context()
                    await open_generation_choices(workflow, schedule, daily_choices[0], keep,
                        policies=_policies_by_day(selected_revision, calendars, schedule.dates))
                except PermissionError:
                    deny_generation()
                except (ValueError, TypeError, TimeoutError, RuntimeError):
                    receipt.set_text(L("未能開啟每日選擇；請核對日期與連線。", "Could not open daily choices; check the date and connection."))
                finally:
                    daily_opening[0] = False
            with option_actions:
                supervisor_button = ui.button(L("選擇每日主管", "Choose supervisors"), on_click=daily_options).props(
                    "outline no-caps data-testid=dated-daily-assist")
            def clear_daily_choices():
                if busy[0] or daily_opening[0] or not daily_choices[0] or unresolved_command[0] is not None:
                    return
                with dialog(title=L('清除本頁每日覆寫？', 'Clear page overrides?'),
                        description=L('只清除本頁尚未生成的每日選擇，回復沿用規則；不更改已儲存草稿或請假。',
                            'Clear only this page\'s ungenerated daily choices; saved drafts and leave are unchanged.'),
                        presentation='alert', test_id='dated-clear-daily-confirm') as modal:
                    def clear():
                        if not busy[0] and unresolved_command[0] is None:
                            daily_choices[0], daily_context[0] = (), None
                            refresh_planning_context();modal.close()
                    ui.button(L('確認清除覆寫', 'Clear overrides'), on_click=clear).props('data-testid=dated-clear-daily-confirm-action')
                    ui.button(L('取消', 'Cancel'), on_click=modal.close).props('flat')
                modal.on('hide', modal.delete);modal.open()
            with option_actions:
                clear_daily_button = ui.button(L('清除每日調整', 'Clear daily changes'), on_click=clear_daily_choices).props(
                    'flat no-caps data-testid=dated-clear-daily')
            intent = [None]
            busy = [False]
            _register_leave_guard(lambda: busy[0] or unresolved_command[0] is not None, receipt)
            async def open_selected():
                if busy[0] or unresolved_command[0] is not None or not saved:
                    return
                try:
                    monday, _ = await _capture_regular_inputs(week.id)
                except (ValueError, TypeError, TimeoutError, RuntimeError):
                    receipt.set_text(L("請先核對週一日期。", "Check the Monday date first."))
                    return
                if monday != selected_week or not saved:
                    return
                existing = workflow.dated_roster_summaries(week_start=monday)
                if existing:
                    navigate_to(f"/rosters/{existing[0].route_id}")
                else:
                    show_week(None)
                    refresh_planning_context()
                    receipt.set_text(L("該週的更表已更改，請重新核對。", "This week has changed. Review it again."))

            def draft_saved(result):
                snapshot = result.snapshot
                backup_pending[0] = result.backup_status == "pending"
                _show_roster_result(receipt, result)
                if backup_pending[0]:
                    receipt.set_text(date_range_text(selected_week, selected_week + timedelta(days=4)) + " · " + receipt.text)
                options.close()
                recent.set_visibility(False)
                show_week({"status": "draft", "version": snapshot.version})
                status_label.set_text("")

            async def generate():
                if busy[0] or unresolved_command[0] is not None or saved:
                    return
                if selected_week is None:
                    receipt.set_text(L("請選擇有效星期一。", "Choose a valid Monday."))
                    week.run_method("focus")
                    return
                busy[0] = True
                update_actions()
                try:
                    try:
                        monday, weight, closed, assist_mode = await _capture_generation_inputs(
                            week.id, weight_control[0].id if weight_control[0] is not None else None,
                            [control.id for control in closed_controls], mode_control[0].id if mode_control[0] is not None else None)
                        if monday != selected_week or saved:
                            return
                        choices.update(closed=set(closed), mode=assist_mode)
                        schedule, selected_revision, calendars = _regular_schedule(workflow, monday, closed)
                        reviewed_calendars = tuple((item.year_start, item.revision) for item in calendars)
                        if reviewed_calendars != calendar_context[0]:
                            refresh_planning_context()
                            receipt.set_text(L('規則生效日期已更新。請核對上方摘要後再生成。',
                                'The effective dates changed. Review the summary above before generating.'))
                            return
                        rotation_days = {day for day, p in _policies_by_day(selected_revision, calendars, schedule.dates).items()
                                         if p.supervisor_rotation is not None}
                        if any(choice.mode == "random" and choice.seat.duty_date in rotation_days for choice in daily_choices[0]):
                            receipt.set_text(L("部分日子已採用主管輪值，請在每日人選中改為沿用當值規則或指定人選。",
                                               "Supervisor rotation applies on some days. Use the duty rules or a named prefect for those days."))
                            options.set_value(True)
                            return
                        from nicegui_app.services.daily_assist import validate_selection_update
                        validate_selection_update(daily_choices[0], schedule)
                        if daily_choices[0] and daily_context[0] != _assist_context(schedule):
                            refresh_planning_context()
                            receipt.set_text(L('每日選擇需要重新核對；尚未派發生成。', 'Review daily choices again; generation has not been dispatched.'))
                            return
                    except DailySelectionError:
                        refresh_planning_context()
                        receipt.set_text(L('草稿尚未生成。每日人選與本次日期或崗位不符，請重新核對或清除選擇。',
                            'Daily choices belong to another date or seat. Review or explicitly clear overrides; generation has not been dispatched.'))
                        return
                    except (ValueError, TypeError):
                        receipt.set_text(L("請選擇有效星期一及 0.8–2.0 的公平權重。", "Choose a valid Monday and fairness weight between 0.8 and 2.0."))
                        week.run_method("focus")
                        return
                    except (TimeoutError, RuntimeError):
                        receipt.set_text(L("未能讀取目前選擇，請檢查連線後重試。未有生成週表。", "Could not read your current choices. Check the connection and retry; no roster was generated."))
                        return
                    existing = workflow.dated_roster_summaries(week_start=monday)
                    if existing:
                        receipt.set_text("")
                        recent.set_visibility(False)
                        show_week(existing[0].dashboard_week())
                        return
                    payload = (monday, tuple(sorted(choices["closed"])), choices["mode"], weight, daily_choices[0], reviewed_calendars)
                    if intent[0] is None or intent[0][0] != payload:
                        intent[0] = (payload, f"dated-generate:{uuid4().hex}")
                    command = intent[0][1]
                    year = monday.year if monday.month >= 9 else monday.year - 1
                    dispatched = [False]
                    policy_binding = [selected_revision]
                    def work():
                        dispatched[0] = True
                        if policy_binding[0] is None:
                            initialized = workflow.initialize_policy(year, command_id=command + ":policy")
                            policy_binding[0] = initialized.policy_revision
                            if initialized.backup_status == "pending":
                                return initialized
                        policy = policy_binding[0]
                        return workflow.create_dated_weekly_draft(year, policy.revision, monday, command_id=command,
                            exceptions=ScheduleExceptions(closed_dates=tuple(monday + timedelta(days=day) for day in payload[1])),
                            assist_mode=AssistAssignmentMode(payload[2]), history_multiplier=payload[3], assist_choices=payload[4],
                            calendar_revisions=payload[5])
                    from nicegui_app.ui.daily_assist import guarded_selection, SelectionRejected
                    result = await _run(lambda: guarded_selection(work), progress="generate", conflict_receipt=receipt)
                    if result is _OPERATION_FAILED and not dispatched[0]:
                        result = SelectionRejected(L("操作未送出；請等候進行中的操作。", "Not submitted; wait for the operation already in progress."))
                    if isinstance(result, SelectionRejected):
                        if result.denied:
                            deny_generation()
                            return
                        receipt.set_text(L("草稿尚未生成。", "No draft created. ") + result.guidance())
                        if result.ownership is not None:
                            choices["missing_owner_notice"] = receipt.text
                            options.set_value(True)
                    elif result is _OPERATION_FAILED:
                        unresolved_command[0] = command
                        receipt.set_text(L("尚未確認草稿是否已儲存。", "Draft not yet confirmed."))
                        from nicegui_app.ui.daily_assist import offer_receipt_recovery
                        def resolved(value):
                            if (unresolved_command[0] == command and value.command_id == command and
                                    isinstance(value.snapshot, DatedDraftSnapshot) and value.snapshot.draft.schedule.dates[0] == monday):
                                unresolved_command[0] = None
                                recovery.set_visibility(False)
                                draft_saved(value)
                                return True
                            return False
                        async def retry_original_generation():
                            if busy[0] or unresolved_command[0] != command:
                                return
                            busy[0] = True
                            original_retry.disable()
                            try:
                                # Reuse the captured policy revision, choices and
                                # command, never the new visible form values.
                                repeated = await _run(lambda: guarded_selection(work), progress="generate", conflict_receipt=receipt)
                                if isinstance(repeated, SelectionRejected) and repeated.denied:
                                    deny_generation()
                                    return
                                if unresolved_command[0] == command and not (
                                        isinstance(getattr(repeated, 'snapshot', None), DatedDraftSnapshot)
                                        and resolved(repeated)):
                                    receipt.set_text(L("仍未確認草稿是否已儲存。已保留原有選擇，請再查閱儲存結果。",
                                        "Draft not yet confirmed. Your choices are kept. Check the save result again."))
                            finally:
                                busy[0] = False
                                if not original_retry.is_deleted:
                                    original_retry.set_enabled(unresolved_command[0] == command)
                                update_actions()
                        with feedback, ui.row().classes("w-full gap-2") as recovery:
                            offer_receipt_recovery(workflow, command, recovery.default_slot, on_resolved=resolved,
                                                   on_denied=deny_generation)
                            original_retry = ui.button(L('按原有選擇重試', 'Retry with the same choices'),
                                on_click=retry_original_generation).props('outline no-caps data-testid=dated-generation-retry')
                        show_command_reference(receipt, command)
                    elif not isinstance(getattr(result, "snapshot", None), DatedDraftSnapshot):
                        backup_pending[0] = True
                        receipt.set_text(L("學年設定已儲存，但備份待修復。請前往設定處理。", "Year settings saved; repair the pending backup in Settings."))
                        show_backup_recovery(receipt)
                    else:
                        draft_saved(result)
                finally:
                    busy[0] = False
                    update_actions()
            with actions:
                generate_button = ui.button(L("生成草稿", "Generate draft"), icon="calendar_month", on_click=generate).props("no-caps data-testid=dated-generate")
                open_button = ui.button(on_click=open_selected).props("no-caps")

            recent = ui.element("section").classes("sy-saved-rosters w-full")

            def show_recent(rows):
                recent.clear()
                latest = rows[0] if rows else None
                visible = latest is not None and latest["weekStart"] != selected_week
                recent.set_visibility(visible)
                if visible:
                    with recent:
                        render_saved_heading()
                        with ui.row().classes("sy-saved-roster-row w-full items-center justify-between"):
                            with ui.column().classes("gap-1 min-w-0"):
                                start = latest["weekStart"]
                                ui.label(date_range_text(start, start + timedelta(days=4))).classes("font-semibold")
                                ui.label(f"{status_text(latest['status'])} · v{latest['version']}").classes("text-sm")
                            ui.button(L("查看", "View"), on_click=lambda: navigate_to(f"/rosters/{latest['id']}")).props(
                                "outline no-caps data-testid=roster-open-summary")

            show_recent(overview["recentWeeks"])
            week.on_value_change(refresh_planning_context)
            show_week(saved)
            refresh_planning_context()
            if ui.context.client.request.query_params.get('task') == 'leave':
                options.open()
        else:
            render_saved_rosters(workflow, 'weekly', page=page, history=True, navigate=navigate_to)


def render_detail(identity: str, *, adjustment=False, from_task='', page=1):
    from_task, page = history_context(from_task, page)
    _styles()
    workflow = get_workflow()
    with (
        page_shell("/rosters", compact=True, workspace=True),
        render_locale(current_locale()),
        ui.column().classes("sy-dated-work") as work_area,
    ):
        with ui.row().classes("sy-roster-links w-full items-center justify-between gap-1") as editor_links:
            back = ui.button(L("返回草稿與歷史", "Back to drafts and history") if from_task else L("返回更表", "Back to rosters")).props("flat data-testid=roster-back-to-list")
        try:
            snapshot = workflow.publication_snapshot(PublicationId(identity)) if identity.startswith("ROSTER-") else workflow.dated_draft_snapshot(identity)
            draft = snapshot.draft if isinstance(snapshot, DatedDraftSnapshot) else snapshot.plan
            is_cp = isinstance(draft, CpDraft)
            source_id = snapshot.schedule_id if isinstance(snapshot, DatedDraftSnapshot) else snapshot.source.identity
            kind = draft_kind(draft)
            entry = workflow.dated_roster_summaries(mode=kind, draft_id=source_id)[0]
            if isinstance(snapshot, DatedDraftSnapshot) and entry.route_id != identity:
                navigate_to(detail_destination(entry.route_id, from_task=from_task, page=page))
                return
        except (ValueError, IndexError):
            back.on_click(lambda: navigate_to("/rosters"))
            ui.label(L("找不到這份週表，請返回重新選擇。", "This roster is unavailable; return and select it again."))
            return
        publication = None if isinstance(snapshot, DatedDraftSnapshot) else snapshot
        editor = DatedEditor(snapshot) if publication is None else None
        render_editor_context(kind, status=publication.status if publication else 'draft')
        if editor:
            ui.run_javascript("""(() => {
              window.__syDraftBeforeUnloadCleanup?.();
              window.__syDraftDirty = false;
              const guard = event => {
                if (!window.__syDraftDirty) return;
                event.preventDefault(); event.returnValue = '';
              };
              const cleanup = () => {
                window.removeEventListener('beforeunload', guard);
                window.removeEventListener('pagehide', cleanup);
                delete window.__syDraftBeforeUnloadCleanup;
              };
              window.__syDraftBeforeUnloadCleanup = cleanup;
              window.addEventListener('beforeunload', guard);
              window.addEventListener('pagehide', cleanup, {once:true});
            })()""")
        with ui.column().classes("sy-workspace-heading"):
            with ui.column().classes("gap-1"):
                title_label = ui.label(draft.custom.title if draft.custom else "CP Test Revision" if is_cp else L("常規週表", "Regular weekly roster")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
                dates_label = ui.label(dates_text(draft)).classes("text-sm text-[var(--sy-muted)]").style('white-space: pre-line; overflow-wrap: normal')
            with ui.column().classes("items-end gap-1 text-right text-sm"):
                status_label = ui.label(L("待核對", "Review needed") if editor else "").classes("text-sm empty:hidden")
                version = ui.label(snapshot_version_text(snapshot)).classes("text-sm").props('data-testid=roster-source-version')
        events_label = ui.label().classes('w-full text-sm break-words whitespace-pre-line').props(
            'data-testid=dated-operational-events')
        if getattr(workflow, 'access_mode', None) is AccessMode.MEMBER:
            from nicegui_app.ui.picture_guide import picture_guide_button
            with editor_links:
                picture_guide_button("head-rosters")
        from nicegui_app.ui.weekly_output import render_weekly_preview
        official_preview = ui.column().classes('w-full')
        rotation_summary = ui.column().classes('w-full empty:hidden').style('min-width:0;max-width:100%')
        preview_binding = [None]
        receipt = ui.label().classes("sy-dated-receipt").props("role=status aria-live=polite data-testid=dated-receipt")
        receipt_actions = ui.row().classes("w-full").props("data-testid=dated-receipt-actions")
        vacancy_actions = ui.row().classes('w-full gap-2')
        vacancy_actions.set_visibility(False)
        locating_vacancies = False
        shortage_button = shortage_panel = None
        checking_shortages = False
        share_draft = None
        saved_export_button = [None]
        export_owner = None
        if getattr(workflow, 'access_mode', None) is AccessMode.MEMBER:
            from nicegui_app.ui.member_mutation import MemberMutation
            with receipt_actions:
                export_owner = MemberMutation(work_area, receipt, describe=lambda _value: '', test_id='head-workspace-export', concise=True)

        async def download_saved():
            if editor and (editor.dirty or editor.saving or editor.recovery_pending):
                receipt.set_text(L('請先儲存修改，再下載草稿。',
                    'Save the changes before downloading the draft.'))
                return
            selected = editor.snapshot if editor else snapshot
            if export_owner is not None:
                from nicegui_app.ui.head_exports import open_head_exports
                await open_head_exports(workflow.portal, identity, selected.version, export_owner)
            elif kind != 'weekly':
                from nicegui_app.ui.cp_rosters import open_cp_download
                open_cp_download(workflow, selected)
            else:
                _open_roster_export_dialog(identity if editor else PublicationId(identity))
        from nicegui_app.ui.roster_workspace import (
            RosterWorkspace, candidate_choices, candidate_details, draft_range_changes, published_open_seat_actions, published_started_seats,
            seat_id, workspace_model, valid_action,
        )
        event_state = {"sequence": 0, "candidates": {}, "batch": None}
        reviewing_publication = False
        from nicegui_app.services.dated_candidates import CandidateCache
        candidate_cache = CandidateCache()
        from nicegui_app.ui.head_open_seat import open_published_seat_dialog, opening_unsettled, report_unavailable
        policy_label = None
        # Re-read durable recovery state when opening/reloading, not only when
        # this browser happened to witness the failed snapshot operation.
        publication_recovery_pending = workflow.pending_backup_obligation_count() > 0
        if editor:
            editor.recovery_pending = publication_recovery_pending
        daily_pending = {}
        leave = _register_leave_guard(lambda: publication_recovery_pending or opening_unsettled(receipt) or bool(editor and (
            editor.saving or editor.recovery_pending or editor._intent is not None)), receipt, daily_pending=daily_pending)
        async def return_to_list(*, history=False):
            if await leave():
                navigate_to(return_destination(kind, from_task="history" if history else from_task, page=page))
        back.on_click(return_to_list)
        def explain_backup_repair():
            receipt.set_text(L("備份待修復，目前只可查看。修復後請重新開啟這份更表。",
                               "A backup needs repair. You can view this roster now. Reopen it after the repair to make changes."))
            show_backup_recovery(receipt)

        if publication_recovery_pending:
            explain_backup_repair()

        def accept_publication(result):
            nonlocal snapshot, publication, draft, publication_recovery_pending
            # Only a committed service receipt advances the displayed publication.
            # The existing canvas keeps its view, selected day, DOM and focus target.
            snapshot = publication = result.snapshot
            draft = publication.plan
            publication_recovery_pending = result.backup_status == "pending"
            refresh()
            publication_actions.refresh()

        def range_edit_enabled():
            return (editor is not None and not getattr(editor, '_published_source_readonly', False)
                    and not editor._intent and not reviewing_publication
                    and hasattr(workflow, 'dated_draft_edit_preview'))

        def workspace_controls():
            # Re-evaluate permissions and the version on each action. A candidate
            # request does not need to build and translate the entire grid.
            read_only_source = bool(editor and getattr(editor, '_published_source_readonly', False))
            read_only_view = read_only_source or (editor is None and export_owner is not None)
            value = dict(version=editor.snapshot.version if editor else snapshot.version,
                generation=editor.generation if editor else 0,
                editable=editor is not None and not read_only_source,
                busy=(not read_only_source and (editor.saving or editor.recovery_pending)) if editor else (
                    (export_owner is None and publication.status != "published") or publication_recovery_pending))
            if read_only_view:
                value['readOnly'] = True
            if (editor is None and export_owner is not None and publication.status == "published"
                    and not publication_recovery_pending and not opening_unsettled(receipt)):
                value['openSeatActions'] = published_open_seat_actions(publication.plan)
                if value['openSeatActions']:
                    value['openSeatOnly'] = True
                    value['readOnly'] = False
            value['showVersion'] = False
            if value['editable']:
                value['viewFilters'] = True
            if value['editable'] and hasattr(workflow, 'dated_draft_edit_preview'):
                value['rangeEdit'] = range_edit_enabled()
                value['canUndo'] = bool(editor._undo)
                value['canRedo'] = bool(editor._redo)
            return value

        def model():
            controls = workspace_controls()
            with render_locale(current_locale()):
                return workspace_model(editor.preview if editor else draft,
                    version=controls["version"], generation=controls["generation"],
                    pending=editor.changed_keys if editor else (), editable=controls["editable"],
                    busy=controls["busy"]) | controls

        def show_vacancies():
            nonlocal locating_vacancies
            locating_vacancies = True
            update_vacancies()

        def vacancy_link(key, row):
            title = draft_post_title(row, weekly=kind == 'weekly' and editor is not None)
            label = L(f'{date_range_text(key.duty_date, key.duty_date)} · {title} · 第 {key.seat_index} 項',
                      f'{date_range_text(key.duty_date, key.duty_date)} · {title} · Duty {key.seat_index}')
            ui.button(label, on_click=lambda k=seat_id(key), v=editor.snapshot.version, g=editor.generation:
                      workspace.run_method('locateVacancy', k, v, g)).props('outline type=button data-testid=dated-locate-vacancy')

        def update_vacancies():
            nonlocal locating_vacancies
            if not locating_vacancies:
                return
            vacancy_actions.clear()
            current = editor.preview
            keys = [cell.key for cell in current.cells if cell.state == 'vacant']
            locating_vacancies = bool(keys) and not getattr(editor, '_published_source_readonly', False)
            show = locating_vacancies and not editor.saving and not editor.recovery_pending
            vacancy_actions.set_visibility(show)
            if not show:
                return
            with vacancy_actions:
                ui.label(L(f'仍有 {len(keys)} 個空缺。選擇班格補上人選，或按原流程核准停開。',
                           f'Vacant seats: {len(keys)}. Choose a seat to fill it or record an approved closure.')).classes('w-full').props(
                               'role=status data-testid=dated-vacancy-summary')
                for key in keys:
                    vacancy_link(key, row_for_seat(current.schedule, key))

        async def check_shortages():
            nonlocal checking_shortages
            if checking_shortages or editor.saving or editor.recovery_pending or getattr(editor, '_published_source_readonly', False):
                return
            checking_shortages = True
            shortage_button.disable()
            shortage_panel.clear()
            version, generation = editor.snapshot.version, editor.generation
            changes, locks = dict(editor.pending), editor.locks
            try:
                groups = await run.io_bound(lambda: workflow.dated_draft_vacancy_shortages(identity,
                    expected_version=version, changes=changes, locks=locks))
            except PermissionError:
                if export_owner:
                    export_owner.deny()
                    return
                groups = None
            except Exception:
                groups = None
            finally:
                checking_shortages = False
                if not shortage_button.is_deleted:
                    shortage_button.enable()
            if (shortage_panel.is_deleted or editor.generation != generation or editor.snapshot.version != version
                    or editor.saving or editor.recovery_pending or getattr(editor, '_published_source_readonly', False)):
                return
            with shortage_panel:
                if groups is None:
                    ui.label(L('未能核對完整候選名單。請核對身份及草稿版本後重試。',
                               'Could not verify all candidate lists. Check your access and draft version, then retry.'))
                    return
                if not groups:
                    ui.label(L('按目前安排，未發現多個空缺爭用不足人選的情況。',
                               'No group of vacancies was found competing for too few candidates in this draft.'))
                    return
                for day, seats, count in groups:
                    missing = len(seats) - count
                    ui.label(L(f'{date_range_text(day, day)} · {len(seats)} 項當值只有 {count} 位合資格風紀，至少尚欠 {missing} 人。',
                               f'{date_range_text(day, day)} · {len(seats)} seats share {count} eligible candidates. Shortfall in this draft: {missing}.'))
                    with ui.row().classes('w-full flex-wrap gap-2'):
                        for key in seats:
                            vacancy_link(key, row_for_seat(editor.preview.schedule, key))

        def refresh():
            plan = editor.preview if editor else draft
            events = getattr(plan, 'operational_events', ())
            events = _plan_event_summary(plan, events, activity=kind != 'weekly') if events else ''
            events_label.set_text(events)
            events_label.set_visibility(bool(events))
            update_vacancies()
            if shortage_button is not None:
                shortage_panel.clear()
                vacant_days = [cell.key.duty_date for cell in editor.preview.cells if cell.state == 'vacant']
                shortage_button.set_visibility(len(vacant_days) > len(set(vacant_days)) and not (
                    editor.saving or editor.recovery_pending or getattr(editor, '_published_source_readonly', False)))
            workspace.present(model())
            if share_draft is not None:
                share_draft.set_visibility(not editor.dirty and not getattr(editor, '_published_source_readonly', False))
                share_draft.set_enabled(can_share_draft())
            if saved_export_button[0] is not None:
                saved_export_button[0].set_enabled(not editor.dirty and not editor.saving and not editor.recovery_pending)
            current_preview = editor.snapshot if editor else snapshot
            binding = (current_preview, bool(editor and editor.dirty))
            if preview_binding[0] != binding:
                rotation_summary.clear()
                with rotation_summary:
                    from nicegui_app.ui.supervisor_summary import render_supervisor_summary
                    render_supervisor_summary(current_preview.draft if isinstance(current_preview, DatedDraftSnapshot) else current_preview.plan)
                official_preview.clear()
                with official_preview:
                    if editor and editor.dirty:
                        ui.label(L('儲存修改後可預覽更表樣式。', 'Save your changes to preview the roster style.'))
                    else:
                        from nicegui_app.services.dated_document import current_dated_snapshot
                        preview_identity = (current_preview.schedule_id if isinstance(current_preview, DatedDraftSnapshot)
                                            else current_preview.identity)
                        render_weekly_preview(current_preview,
                            read_current=lambda: current_dated_snapshot(workflow, preview_identity),
                            read_profile=workflow.export_profile)
                preview_binding[0] = binding
            version.set_text(snapshot_version_text(editor.snapshot if editor else snapshot))
            if publication:
                status_label.set_text("" if publication.status == "published" else status_text(publication.status))
            if editor:
                if getattr(editor, '_published_source_readonly', False):
                    status_label.set_text(L("此草稿已發布", "This draft has been published"))
                    version.set_text(L(f"發布來源：草稿 v{editor.snapshot.version}", f"Published from draft v{editor.snapshot.version}"))
                    action_dock.set_visibility(False)
                    draft_tools.set_visibility(False)
                    official_preview.set_visibility(False)
                    review_button.set_visibility(False)
                current = editor.snapshot.draft
                title_label.set_text(current.custom.title if current.custom else "CP Test Revision" if is_cp else L("常規週表", "Regular weekly roster"))
                dates_label.set_text(dates_text(current))
                if policy_label is not None:
                    policy_label.set_text(L(f"設定版本 v{current.policy_ref.revision}", f"Settings revision v{current.policy_ref.revision}"))
                ui.run_javascript(f"window.__syDraftDirty = {str(editor.dirty).lower()}; document.body.dataset.syFormDirty = String(window.__syDraftDirty);")
                available = not (editor.saving or editor.recovery_pending or reviewing_publication
                                 or getattr(editor, '_published_source_readonly', False))
                for control in (save_button, save_review_button):
                    control.set_enabled(editor.dirty and available)
                    control.set_visibility(editor.dirty)
                publish_button.set_enabled(not editor.dirty and available and not daily_pending)
                publish_button.set_visibility(not editor.dirty)
                for control in (undo_button, redo_button):
                    control.set_visibility(bool(editor._undo or editor._redo))
                undo_button.set_enabled(bool(editor._undo) and not editor.saving and not editor.recovery_pending)
                redo_button.set_enabled(bool(editor._redo) and not editor.saving and not editor.recovery_pending)
                pending_label.set_text(L(f"本頁待儲存：{len(editor.changed_keys)} 項", f"Unsaved on this page: {len(editor.changed_keys)}"))
                pending_label.props('data-unsaved='+str(bool(editor.dirty)).lower())

        def edit_history(direction):
            if direction == "undo":
                editor.undo()
            else:
                editor.redo()
            refresh()

        async def edit_range(packet, current, cells, cell):
            from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowMaintenanceError
            sequence = packet["sequence"]
            binding = editor.snapshot, editor.generation
            stale = L("草稿或即時規則有更新，請重新選取並預覽。", "The draft or live rules changed. Select the range and preview again.")
            previewing = packet["action"] == "batch-preview"
            previous = event_state["batch"]
            event_state["batch"] = None
            if not range_edit_enabled() or workspace.is_deleted:
                workspace.settle(sequence, stale)
                return
            try:
                if previewing:
                    operation = packet["operation"]
                    end = cells.get(packet["end"])
                    destination = cells.get(packet.get("target")) if operation == "paste" else None
                    if end is None or (operation == "paste" and destination is None):
                        raise WorkflowConflictError("A selected seat no longer exists.")
                    changes, locks, differences, skipped = draft_range_changes(
                        current, cells, cell, end, operation, destination=destination)
                    if not differences:
                        workspace.settle(sequence, L("所選範圍沒有格子需要修改。", "No cells in the selected range need changes."))
                        return
                else:
                    if previous is None or previous["binding"] != binding or previous["token"] != packet["token"]:
                        workspace.settle(sequence, stale)
                        return
                    changes, locks = previous["changes"], previous["locks"]
                pending, proposed_locks, _ = editor.prepare_changes(changes, locks=locks)
                final_draft = await run.io_bound(lambda: workflow.dated_draft_edit_preview(
                    identity, expected_version=binding[0].version, changes=pending, locks=proposed_locks))
                if workspace.is_deleted or event_state["sequence"] != sequence:
                    return
                if (binding != (editor.snapshot, editor.generation) or editor.saving or editor.recovery_pending
                        or not range_edit_enabled()):
                    workspace.settle(sequence, stale)
                    return
                if previewing:
                    token = uuid4().hex
                    event_state["batch"] = {"token": token, "binding": binding, "changes": changes,
                                            "locks": locks, "draft": final_draft}
                    workspace.batch_preview(sequence, binding[0].version, binding[1], token, differences, skipped)
                    return
                if final_draft != previous["draft"]:
                    workspace.settle(sequence, stale)
                    return
                editor.stage_changes(changes, locks=locks)
            except (PermissionError, WorkflowMaintenanceError) as error:
                if export_owner and isinstance(error, PermissionError):
                    export_owner.deny()
                    return
                workspace.settle(sequence, L("目前權限或備份狀態不容許編輯，草稿未改動。",
                                             "Current access or recovery status blocks editing. The draft is unchanged."))
                return
            except WorkflowConflictError:
                workspace.settle(sequence, stale)
                return
            except ValueError:
                workspace.settle(sequence, L("整批未有改動。請核對選取範圍、鎖定、停開、人選資格及其他當值安排。",
                                             "The range exceeds the draft, includes a locked or closed destination, or conflicts with eligibility or occupancy. No changes were staged."))
                return
            except Exception as error:
                import logging
                logging.getLogger(__name__).warning("Roster range validation failed (%s)", type(error).__name__)
                workspace.settle(sequence, L("未能核對整批修改。草稿未改動，請重新預覽。",
                                             "The batch could not be verified. The draft is unchanged. Preview it again."))
                return
            event_state["candidates"].clear()
            refresh()
            workspace.settle(sequence)

        async def action(event):
            packet = event.args
            if not valid_action(packet):
                return
            sequence = packet["sequence"]
            if sequence <= event_state["sequence"]:
                return
            event_state["sequence"] = sequence
            kind = packet["action"]
            if kind != "batch-confirm":
                event_state["batch"] = None
            state = workspace_controls()
            if (packet.get("generation") != state["generation"] or packet.get("version") != state["version"]
                    or state["busy"] or (editor is not None and editor.saving)):
                workspace.settle(sequence, L("畫面狀態已改變，請重新選擇。", "The page changed. Select the duty again."))
                return
            current = editor.preview if editor else draft
            cells = {seat_id(cell.key): cell for cell in current.cells}
            cell = cells.get(packet.get("key"))
            if cell is None:
                workspace.settle(sequence, L("這個崗位已不在本日更表。", "This duty is no longer on the roster for that date."))
                return
            if kind in {"undo", "redo", "batch-preview", "batch-confirm"}:
                if not state.get("rangeEdit"):
                    workspace.settle(sequence, L("目前草稿不可編輯。", "This draft cannot be edited right now."))
                    return
                if kind in {"undo", "redo"}:
                    edit_history(kind)
                    workspace.settle(sequence)
                else:
                    await edit_range(packet, current, cells, cell)
                return
            if editor and not state["editable"]:
                workspace.settle(sequence)
                return
            if publication:
                if export_owner is not None:
                    opening = state.get("openSeatActions", {}).get(packet["key"])
                    if kind == "open-seat" and not opening:
                        workspace.present(model())
                        if not opening_unsettled(receipt):
                            elapsed = packet["key"] in published_started_seats(publication.plan)
                            report_unavailable(receipt, started=elapsed)
                        return
                    if kind == "open-seat":
                        reviewed = publication
                        async def reload_opening():
                            nonlocal reviewed, snapshot, publication, draft, publication_recovery_pending
                            latest = await run.io_bound(workflow.publication_snapshot, reviewed.identity)
                            pending = await run.io_bound(workflow.pending_backup_obligation_count)
                            if (receipt.is_deleted or publication is not reviewed or latest.identity != reviewed.identity
                                    or latest.version < reviewed.version):
                                return
                            snapshot = publication = reviewed = latest
                            draft = latest.plan
                            if pending and not publication_recovery_pending:
                                explain_backup_repair()
                            publication_recovery_pending = pending > 0
                            refresh()
                            publication_actions.refresh()
                            return latest

                        await open_published_seat_dialog(workflow, reviewed, cell.key,
                            reload_publication=reload_opening, on_return=lambda: return_to_list(history=True),
                            backup_pending=lambda: publication_recovery_pending,
                            reopen=opening == "reopen", receipt=receipt, on_commit=accept_publication,
                            on_denied=export_owner.deny,
                            can_submit=lambda: (not receipt.is_deleted and publication is reviewed
                                and not publication_recovery_pending and not opening_unsettled(receipt)),
                            on_close=lambda: workspace.settle(sequence))
                        return
                    workspace.settle(sequence, L('在「已發布更表」點選當值，在展開的「登記已議定調更」內核對雙方同意與時限。',
                        'Select a duty in Published rosters. Check consent and deadlines in the form that opens.'))
                    return
                if kind == "adjust" and publication.status == "published" and cell.state in {"assigned", "vacant"}:
                    render_adjustment(workflow, publication, cell.key, receipt,
                        on_close=lambda: workspace.settle(sequence), on_commit=accept_publication,
                        receipt_actions=receipt_actions, from_task=from_task, page=page,
                        return_focus=lambda: workspace.run_method("focusCell", seat_id(cell.key)))
                else:
                    workspace.settle(sequence)
                return
            if kind == "review-version" and editor:
                resume = not editor.dirty
                await review_version()
                if (resume and editor.snapshot.version != packet["version"] and not workspace.is_deleted
                        and event_state["sequence"] == sequence):
                    workspace.run_method("locateSeat", packet["key"], editor.snapshot.version, editor.generation)
                return
            if kind == "closure":
                if editor.dirty:
                    receipt.set_text(L("請先儲存本頁修改，再記錄停開。", "Save the page before recording a closure."))
                else:
                    render_exception(workflow, editor, cell.key, receipt, refresh)
                return
            if kind == "candidates":
                from nicegui_app.services.workflow_types import WorkflowConflictError
                from nicegui_app.ui.roster_rule_details import duty_rule_details
                event_state["candidates"].clear()
                generation = editor.generation
                if cell.key in editor.locks:
                    with render_locale(current_locale()):
                        workspace.candidates(sequence, generation, packet["key"], rules=duty_rule_details(current, cell.key))
                    return
                expected_version, changes = editor.snapshot.version, dict(editor.pending)
                selected_locks = editor.locks
                try:
                    review = await run.io_bound(lambda: workflow.dated_draft_candidate_review(identity, cell.key,
                        expected_version=expected_version, changes=changes, locks=selected_locks, cache=candidate_cache))
                except WorkflowConflictError:
                    workspace.candidates(sequence, generation, packet["key"], stale=True)
                    return
                except Exception as error:
                    if export_owner and isinstance(error, PermissionError):
                        export_owner.deny()
                        return
                    import logging
                    logging.getLogger(__name__).warning("Roster candidate lookup failed (%s)", type(error).__name__)
                    workspace.candidates(sequence, generation, packet["key"], error=L(
                        "未能取得候選人。請檢查連線、身份及資料版本後重試。",
                        "Candidates could not be loaded. Check the connection, session and data version."))
                    return
                if editor.generation != generation or event_state["sequence"] != sequence:
                    return
                candidates = review.eligible
                reviewed_people = (*candidates, *(item.person for item in review.excluded))
                event_state["candidates"] = {packet["key"]: (generation, {person.id: person for person in candidates})}
                with render_locale(current_locale()):
                    from nicegui_app.ui.candidate_labels import duty_limit_note
                    details = candidate_details(reviewed_people)
                    rules = duty_rule_details(current, cell.key, people=reviewed_people)
                    if not candidates:
                        rules["limitNote"] = duty_limit_note(review.excluded)
                    workspace.candidates(sequence, generation, packet["key"],
                        candidate_choices(current, cell, candidates, details=details, ranking_evidence=review.ranking_evidence),
                        excluded=[{"id": item.person.id, "name": item.person.name,
                            "detail": details[item.person.id], "reasons": item.reasons} for item in review.excluded],
                        rules=rules)
                return
            try:
                if kind == "lock":
                    editor.stage_lock(cell.key, packet["locked"])
                elif kind == "stage":
                    person_id = packet.get("person")
                    loaded = event_state["candidates"].get(packet["key"])
                    if person_id is not None and (not loaded or loaded[0] != editor.generation or person_id not in loaded[1]):
                        raise ValueError("Candidate binding expired.")
                    candidate = loaded[1][person_id] if person_id is not None else None
                    editor.stage(cell.key, person_id, candidate=candidate)
                elif kind == "transfer":
                    target = cells.get(packet.get("target"))
                    if not cell.prefect_id or target is None or target.key == cell.key or target.state not in {"assigned", "vacant"}:
                        raise ValueError("Select another available seat.")
                    editor.stage_changes({cell.key: target.prefect_id, target.key: cell.prefect_id})
                else:
                    raise ValueError("Unsupported roster action.")
            except ValueError:
                workspace.settle(sequence, L(
                    "這組修改與鎖定、崗位資格、可當值日期或重複／連續當值限制衝突；原安排未改動。請先解除相關鎖定。",
                    "These changes conflict with locks, eligibility, availability, duplicate or consecutive duty rules. The original assignments are unchanged. Unlock affected seats first."))
                return
            event_state["candidates"].clear()
            refresh()
            workspace.settle(sequence)

        eligibility_links = ([{"href": "/members/head/availability/manage", "label": L("核對隊員可當值日", "Review member availability")}]
            if editor and getattr(workflow, "access_mode", None) is AccessMode.MEMBER else [])
        workspace = RosterWorkspace(model(), on_action=action, eligibility_links=eligibility_links).classes("w-full")
        if editor:
            draft_actions = ui.column().classes('w-full gap-2')
            official_preview.move(work_area)
            from nicegui_app.ui.dated_conflicts import review_draft_version
            reviewing_version = [False]
            async def review_version():
                if reviewing_version[0]:
                    return
                reviewing_version[0] = True
                try:
                    original_version = editor.snapshot.version
                    await review_draft_version(workflow, editor, receipt, refresh)
                    if editor.snapshot.version != original_version and not review_button.is_deleted:
                        review_button.set_visibility(False)
                    event_state["candidates"].clear()
                finally:
                    reviewing_version[0] = False
            review_button = ui.button(L("核對最新草稿", "Review latest draft"), icon="compare_arrows",
                on_click=review_version).props("outline no-caps data-testid=dated-review-version")
            review_button.set_visibility(False)
            def compare_proposals():
                from nicegui_app.ui.roster_repair import open_repair
                open_repair(workflow, editor, receipt, refresh)
            with ui.column().classes("w-full gap-2") as draft_tools:
                ui.button(L("修補／比較方案", "Repair / compare proposals"), icon="tune",
                          on_click=compare_proposals).props("flat data-testid=dated-repair")
                if kind == 'weekly' and hasattr(workflow, 'dated_draft_vacancy_shortages'):
                    shortage_button = ui.button(L('核對同日空缺人選', 'Check candidates shared by vacancies'),
                                                on_click=check_shortages).props('flat type=button')
                    shortage_panel = ui.column().classes('w-full gap-2').props('aria-live=polite')
                if not is_cp:
                    from nicegui_app.ui.daily_assist import open_daily_editor
                    daily_opening = [False]
                    def deny_daily():
                        if export_owner:
                            export_owner.deny()
                        elif not work_area.is_deleted:
                            from nicegui_app.ui.member_mutation import remove_protected_content
                            remove_protected_content(work_area)

                    async def open_daily():
                        if daily_opening[0]:
                            return
                        daily_opening[0] = True
                        try:
                            await open_daily_editor(workflow, editor, receipt, refresh,
                                unresolved=daily_pending, on_denied=deny_daily)
                        except PermissionError:
                            deny_daily()
                        except Exception:
                            receipt.set_text(L("未能開啟每日選擇；請核對連線及草稿版本。", "Could not open daily choices; check the connection and draft version."))
                        finally:
                            daily_opening[0] = False
                    ui.button(L("選擇每日主管", "Choose supervisors"),
                        on_click=open_daily).props("flat data-testid=dated-daily-assist")
                with ui.expansion(L("規則與重新生成", "Rules and regeneration")).classes("w-full") as rules:
                    rules_body = ui.column().classes("w-full")
                rules_mounted = [False]
                ui.button(L("保留鎖定，重排其餘", "Keep locks, regenerate remaining"), icon="refresh",
                          on_click=lambda: render_regeneration(workflow, editor, receipt, refresh)).props("flat data-testid=dated-regenerate")
            def mount_rules(event):
                nonlocal policy_label
                if not event.value or rules_mounted[0]:
                    return
                rules_mounted[0] = True
                with rules_body:
                    current = editor.snapshot.draft
                    policy_label = ui.label(L(f"設定版本 v{current.policy_ref.revision}", f"Settings revision v{current.policy_ref.revision}")).props("data-testid=dated-policy-version")
                    if draft.custom is not None:
                        from nicegui_app.ui.custom_rosters import open_custom_settings
                        ui.label(L("這份更表沿用已儲存的自訂設定。", "This roster uses its saved custom settings."))
                        ui.button(L("修改日期、房間與時段", "Edit dates, rooms and hours"), on_click=lambda: open_custom_settings(editor)).props("outline data-testid=custom-edit-settings")
                        return
                    if kind != "weekly":
                        from nicegui_app.ui.cp_rosters import render_cp_regeneration
                        render_cp_regeneration(workflow, editor, receipt, refresh)
                        return
                    ui.label(L("改用規則會保留鎖定並重排其餘安排；設定與鎖定衝突時停止。已發布版本不變。", "Adopting rules keeps locks and regenerates the rest; conflicting locks stop the operation. Published revisions remain unchanged."))
                    editing_year_rules = [False]
                    async def edit_year_rules():
                        if editor.saving or editor.recovery_pending or editing_year_rules[0]:
                            return
                        editing_year_rules[0] = True
                        year_settings_button.disable()
                        from nicegui_app.ui.policy_settings import open_policy_settings
                        def saved_rules(result):
                            receipt.set_text(L(f'學年規則已儲存 · v{result.policy_revision.revision}；這份草稿仍沿用原規則，沒有自動重排或發布。',
                                f'Year rules saved · v{result.policy_revision.revision}; this draft retains its original rules, with no regeneration or publication.'))
                        try:
                            await open_policy_settings(workflow, year=draft.policy_ref.year_start,
                                on_saved=saved_rules, return_focus_id=year_settings_button.id,
                                week_start=draft.schedule.dates[0])
                        finally:
                            editing_year_rules[0] = False
                            if not year_settings_button.is_deleted:
                                year_settings_button.enable()
                    year_settings_button = ui.button(L("學年設定", "Year settings"), on_click=edit_year_rules).props("flat data-testid=dated-editor-policy-settings")
                    ui.button(L("核對並採用目前規則", "Review and adopt current rules"),
                              on_click=lambda: render_adoption(workflow, editor, receipt, refresh)).props("outline data-testid=dated-adopt-policy")
            rules.on_value_change(mount_rules)
            async def save(*, then_review=False):
                if (editor.saving or editor.recovery_pending or not editor.dirty or reviewing_publication
                        or getattr(editor, '_published_source_readonly', False)):
                    return
                intent = editor.prepare_save()
                with receipt_actions:
                    attempt = DatedSaveAttempt(workflow, editor, receipt, intent=intent,
                        runner=partial(_run, conflict_receipt=receipt, progress="draft_change"), show_receipt=_receipt, refresh=refresh,
                        review_button=review_button, on_denied=export_owner.deny if export_owner else None,
                        review_saved=review_publication if then_review else None,
                        reader=workflow.dated_draft_command_result
                        if getattr(workflow, 'access_mode', None) is AccessMode.MEMBER else None)
                refresh()
                await attempt.dispatch()

            async def save_and_review():
                await save(then_review=True)

            async def review_publication(*, expected=None):
                nonlocal reviewing_publication
                if (reviewing_publication or daily_pending or editor.dirty or editor.saving or editor.recovery_pending
                        or editor._intent is not None or getattr(editor, '_published_source_readonly', False)):
                    return
                if expected is not None and expected != (editor.snapshot, editor.generation):
                    return
                reviewing_publication = True
                publish_button.disable()
                try:
                    if expected is not None:
                        reviewed, generation = expected
                        try:
                            current, pending = await run.io_bound(lambda: (
                                workflow.dated_draft_snapshot(reviewed.schedule_id),
                                workflow.pending_backup_obligation_count(),
                            ))
                        except Exception:
                            if not receipt.is_deleted:
                                receipt.set_text(receipt.text + "\n" + L("未能重新核對目前版本。請從原草稿再核對。",
                                    "The save receipt is available, but the current version could not be verified. Review from the draft."))
                            return
                        if (receipt.is_deleted or editor.generation != generation or editor.snapshot != reviewed
                                or editor.dirty or editor.saving or editor.recovery_pending or editor._intent is not None):
                            return
                        if pending or current != reviewed:
                            receipt.set_text(receipt.text + "\n" + L("目前版本或備份狀態須重新核對，未開啟發布確認。",
                                "The save receipt is available. Review the version or backup before opening publication confirmation."))
                            return
                    await render_publish(workflow, editor, entry, receipt, refresh, on_vacancies=show_vacancies,
                        from_task=from_task, page=page, export_owner=export_owner)
                finally:
                    reviewing_publication = False
                    if not publish_button.is_deleted:
                        available = not (editor.saving or editor.recovery_pending
                                         or getattr(editor, '_published_source_readonly', False))
                        publish_button.set_enabled(available and not editor.dirty and editor._intent is None and not daily_pending)
                        save_button.set_enabled(available and editor.dirty)
                        save_review_button.set_enabled(available and editor.dirty)

            with draft_actions, ui.column().classes("sy-dated-dock").props('role=group aria-label="' + L('草稿儲存與發布', 'Draft save and publication') + '" data-testid=dated-action-dock') as action_dock:
                with ui.row().classes("w-full"):
                    pending_label = ui.label().classes('grow').props("aria-live=polite data-testid=dated-pending")
                    undo_button = ui.button(icon="undo", on_click=lambda: edit_history("undo")).props(f'flat round aria-label="{attr(L("撤銷", "Undo"))}"')
                    redo_button = ui.button(icon="redo", on_click=lambda: edit_history("redo")).props(f'flat round aria-label="{attr(L("重做", "Redo"))}"')
                with ui.row().classes("w-full"):
                    from nicegui_app.ui.components import action as render_action
                    save_button = render_action(L("儲存修改", "Save changes"), on_click=save,
                        variant='primary', test_id='dated-save')
                    save_review_button = render_action(L("儲存並核對發布", "Save and review publication"),
                        on_click=save_and_review, variant='secondary', test_id='dated-save-review')
                    saved_export_button[0] = render_action(L('下載已儲存草稿', 'Download saved draft'),
                        on_click=download_saved, variant='secondary', test_id='dated-draft-download')
                    if export_owner is not None:
                        from nicegui_app.ui.head_sharing import share_image_button
                        def can_share_draft():
                            return not (editor.dirty or editor.saving or editor.recovery_pending or reviewing_publication
                                        or editor._intent is not None or getattr(editor, '_published_source_readonly', False))
                        share_draft = share_image_button(workflow.portal, export_owner,
                            lambda: (identity, editor.snapshot.version), draft=True, available=can_share_draft)
                    publish_button = render_action(L("核對並發布", "Review and publish"), on_click=review_publication,
                        variant='primary', test_id='dated-publish')
        @ui.refreshable
        def publication_actions():
            if editor:
                return

            def correction_button():
                if publication.plan.schedule.mode.value == 'weekly':
                    from nicegui_app.ui.nonservice_corrections import open_nonservice_corrections
                    ui.button(L('未當值更正', 'Non-service corrections'),
                        on_click=lambda event: open_nonservice_corrections(workflow.portal, publication.identity.value,
                            export_owner, return_focus_id=event.sender.id)).props('flat data-testid=head-nonservice-corrections')

            if publication.status == "published":
                download = ui.button(L("下載更表", "Download roster"), icon="download", on_click=download_saved).props("data-testid=dated-download")
                if export_owner is not None:
                    with ui.row().classes('head-desk-publication-meta') as tools:
                        receipt._sy_published_tools = tools
                        with ui.row().classes('head-published-files') as files:
                            download.move(files)
                            from nicegui_app.ui.head_sharing import published_sharing
                            published_sharing(workflow.portal, export_owner, publication)
                        with ui.row().classes('head-published-review'):
                            from nicegui_app.ui.head_publication_comparison import open_head_comparison
                            ui.button(L("比較版本", "Compare versions"),
                                on_click=lambda event: open_head_comparison(workflow.portal, publication.identity.value, export_owner,
                                    return_focus_id=event.sender.id)).props(
                                    "flat data-testid=head-publication-compare")
                            correction_button()
                            from urllib.parse import urlencode
                            ui.button(L('登記已議定調更', 'Record an agreed change'),
                                on_click=lambda: navigate_to('/members/head?' + urlencode({
                                    'task': 'published', 'publication': publication.identity.value}))).props(
                                    'flat data-testid=head-published-registration')
                    return
                if draft_kind(publication.plan) == "weekly":
                    from nicegui_app.ui.lazy_sections import lazy_expansion
                    from nicegui_app.ui.access_control import render_roster_share_action
                    lazy_expansion(L("公開唯讀連結", "Public read-only link"), icon="link", test_id="dated-public-sharing",
                        render=lambda: render_roster_share_action(workflow, publication))
                withdraw_button = ui.button(L("撤回這份週表", "Withdraw roster"),
                    on_click=lambda: render_withdraw(workflow, publication, receipt,
                        on_commit=accept_publication, receipt_actions=receipt_actions)).props("flat")
                withdraw_button.set_enabled(not publication_recovery_pending)
            else:
                if export_owner is not None:
                    correction_button()
                    return
                ui.label(L("如需重新發布，請先重建草稿。", "Rebuild a draft before publishing again."))
                rebuild_button = ui.button(L("重建草稿", "Rebuild draft"), on_click=lambda: render_rebuild(workflow, publication, entry, receipt, from_task=from_task, page=page))
                rebuild_button.set_enabled(not publication_recovery_pending)
        outcomes = draft_actions if editor else work_area
        if not publication_recovery_pending:
            receipt.move(outcomes)
        publication_actions()
        if editor:
            review_button.move(outcomes)
        vacancy_actions.move(outcomes)
        receipt_actions.move(outcomes)
        refresh()


def render_regeneration(workflow, editor, receipt, refresh):
    if editor.dirty or editor.saving or editor.recovery_pending:
        receipt.set_text(L("請先儲存修改和鎖定安排，或修復待處理的備份。", "Save edits and locks, or resolve the pending backup first."))
        return
    reviewed, generation = editor.snapshot, editor.generation
    count = len(reviewed.draft.locks)
    with dialog(title=L("保留鎖定，重排其餘？", "Keep locks and regenerate?"),
                description=L(f"保留 {count} 個鎖定安排；其餘已儲存安排會重新計算。鎖定人選如遇請假、另有當值或資格不符，會保留原草稿。",
                    f"Keep {count} locked assignments and recalculate the rest. A lock that conflicts with leave, occupancy or eligibility stops regeneration without changing the saved draft."),
                presentation="alert", test_id="dated-regenerate-confirm") as modal:
        command = f"dated-regenerate:{uuid4().hex}"
        async def submit():
            if editor.dirty or editor.saving or editor.generation != generation or editor.snapshot != reviewed:
                return
            editor.saving = True
            confirm.disable()
            refresh()
            def settled(result):
                editor.finish(None if result is _OPERATION_FAILED else result)
                if receipt.is_deleted:
                    return
                if result is not _OPERATION_FAILED:
                    _receipt(receipt, result)
                    if not modal.is_deleted:
                        modal.close()
                else:
                    receipt.set_text(L("未重新生成，原草稿與鎖定仍保留。請核對鎖定人員的請假、資格、佔用及資料版本。",
                        "Regeneration failed; the original draft and locks remain. Check locked personnel, leave, eligibility, occupancy and data versions."))
                    if not confirm.is_deleted:
                        confirm.enable()
                refresh()
            await _run(lambda: workflow.regenerate_dated_draft(reviewed.schedule_id,
                expected_version=reviewed.version, command_id=command), on_settled=settled, progress="generate")
        confirm = ui.button(L("確認重排其餘安排", "Regenerate remaining assignments"), on_click=submit).props("data-testid=dated-confirm-regenerate")
        ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
    modal.on("hide", modal.delete)
    modal.open()


def render_exception(workflow, editor, key, receipt, refresh):
    if editor.dirty or editor.saving or editor.recovery_pending:
        receipt.set_text(L("請先儲存本頁修改或處理未完成備份。", "Save page changes or resolve the pending backup first."))
        return
    reviewed, generation = editor.snapshot, editor.generation
    previous = next((item for item in reviewed.draft.exceptions.unavailable if item.seat == key), None)
    reopening = previous is not None
    row = row_for_seat(reviewed.draft.schedule, key)
    with dialog(title=L("重新開放這項當值", "Reopen this duty") if reopening else L("記錄已批准停開", "Record approved closure"),
                description=L("其他安排不會重排。重新開放後先保留空缺，需另選合資格人員。", "Other assignments are retained. A reopened seat is vacant until an eligible person is selected.") if reopening
                else L("只有已獲批准的停開才可記錄；這不是將缺人自動當成停開。批准來源及其他必需資料會在發布前核對。", "Record only an authorized closure, not an automatic substitute for missing staff. You will review the approval source and any other required details before publishing."),
                presentation="alert", test_id="dated-exception-confirm") as modal:
        title = draft_post_title(row, weekly=draft_kind(reviewed.draft) == 'weekly')
        ui.label(f"{date_range_text(key.duty_date, key.duty_date)} · {title} · {row.room or ''} · {key.seat_index}")
        if reopening:
            ui.label(L("原批准依據：", "Previous approval: ") + previous.approval_reference)
        else:
            reference = ui.input(L("批准依據／參考編號", "Approval reference")).classes("w-full").props("maxlength=160 data-testid=dated-exception-reference")
        command, busy, intent = f"dated-exceptions:{uuid4().hex}", [False], [None]
        def ready():
            submit_button.set_enabled(not busy[0] and (reopening or bool(str(reference.value or "").strip())))
        async def submit():
            if busy[0] or editor.dirty or editor.generation != generation or editor.snapshot != reviewed:
                return
            if not reopening and not str(reference.value or "").strip():
                return
            entries = tuple(item for item in reviewed.draft.exceptions.unavailable if item.seat != key)
            if not reopening:
                entries += (ApprovedUnavailable(key, reference.value.strip()),)
            exceptions = ScheduleExceptions(closed_dates=reviewed.draft.exceptions.closed_dates, unavailable=entries)
            # A changed reference is a new intent, an unchanged retry keeps its ID.
            if intent[0] is None or intent[0][0] != exceptions:
                intent[0] = exceptions, command if intent[0] is None else f"dated-exceptions:{uuid4().hex}"
            selected, selected_command = intent[0]
            busy[0] = True
            editor.saving = True
            refresh()
            ready()
            def settled(result):
                editor.finish(None if result is _OPERATION_FAILED else result)
                busy[0] = False
                if receipt.is_deleted:
                    return
                refresh()
                if result is not _OPERATION_FAILED:
                    _receipt(receipt, result)
                    if not modal.is_deleted:
                        modal.close()
                elif not modal.is_deleted:
                    ready()
            await _run(lambda: workflow.revise_dated_exceptions(reviewed.schedule_id, selected,
                expected_version=reviewed.version, command_id=selected_command), on_settled=settled, progress="draft_change")
        submit_button = ui.button(L("確認重新開放", "Reopen") if reopening else L("確認停開", "Confirm closure"), on_click=submit).props("data-testid=dated-confirm-exception")
        if not reopening:
            reference.on_value_change(lambda _: ready())
        ready()
        ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
    modal.on("hide", modal.delete)
    modal.open()


async def render_adoption(workflow, editor, receipt, refresh):
    if editor.dirty or editor.saving or editor.recovery_pending:
        receipt.set_text(L("請先儲存本頁修改，或處理未完成備份。", "Save this page's changes or resolve the pending backup first."))
        return
    reviewed, generation = editor.snapshot, editor.generation
    def capture():
        from nicegui_app.services.policy_calendars import calendar_years, select_calendar_week
        monday = reviewed.draft.schedule.dates[0]
        current = workflow.policy_current(reviewed.draft.policy_ref.year_start)
        calendars = tuple(workflow.policy_calendar(year) for year in calendar_years(monday))
        versions = tuple((item.year_start, item.revision) for item in calendars)
        baseline, effective, events = select_calendar_week(current, monday, calendars, versions)
        return current, calendars, versions, baseline, effective, events
    captured = await _run(capture)
    if captured is _OPERATION_FAILED:
        return
    current, calendars, calendar_versions, baseline, effective, events = captured
    if (baseline == reviewed.draft.policy_ref and effective == reviewed.draft.effective_policies
            and events == reviewed.draft.operational_events):
        receipt.set_text(L("草稿已使用目前規則。", "This draft already uses the current rules."))
        return
    from nicegui_app.services.policy_form import policy_form_values
    from nicegui_app.ui.policy_settings import FIELD_LABELS, field_value
    before_dates, after_dates = dict(reviewed.draft.effective_policies), dict(effective)
    groups = []
    for day in reviewed.draft.schedule.dates:
        previous, following = before_dates.get(day, reviewed.draft.policy_ref), after_dates.get(day, baseline)
        if previous == following:
            continue
        if groups and groups[-1][1:] == (previous, following):
            groups[-1][0].append(day)
        else:
            groups.append(([day], previous, following))
    people = {}
    if any(policy_form_values(old.policy)['assist_in_charge'][name] != policy_form_values(new.policy)['assist_in_charge'][name]
           for _, old, new in groups for name in ('friday_order', 'preferred_substitute')) or any(
               post.eligibility is not None and (post.eligibility.included_ids or post.eligibility.excluded_ids)
               for _, old, new in groups for policy in (old.policy, new.policy) for post in policy.businesses):
        choices = await _run(lambda: workflow.cp_people_choices(only_assist=False))
        if choices is _OPERATION_FAILED:
            return
        people = {item.person_id: item.name for item in choices}
    with dialog(title=L("確認採用新規則並重新生成", "Confirm new rules and regeneration"),
                description=L(f"未鎖定的安排會重新編排，並按新規則更新名稱及地點。會核對 {len(reviewed.draft.locks)} 項鎖定安排。若人選不符合新規則，將保留原草稿。",
                    f"Unlocked seats will be regenerated. The {len(reviewed.draft.locks)} locked seats keep their assignees if valid, and will use the new locations or names. Incompatible locks block the update."),
                presentation="alert", test_id="dated-adopt-confirm") as modal:
        summary = _calendar_summary(calendars, reviewed.draft.schedule.dates)
        if summary:
            ui.label(summary).style('white-space:pre-line').props('data-testid=dated-adopt-calendar')
        removed = tuple(event for event in reviewed.draft.operational_events if event not in events)
        if removed:
            ui.label(L('將移除的原有日程', 'Events removed from this draft')).classes('font-medium')
            ui.label(_plan_event_summary(reviewed.draft, removed)).classes('whitespace-pre-line break-words')
        with ui.column().classes("w-full max-h-64 overflow-y-auto"):
            for days, old, new in groups:
                ui.label(f'v{old.revision} → v{new.revision}').classes('font-semibold')
                ui.label(date_selection_text(days)).style('white-space:pre-line')
                before, after = policy_form_values(old.policy), policy_form_values(new.policy)
                from nicegui_app.services.policy_form import eligibility_form_values
                for policy, values in ((old.policy, before), (new.policy, after)):
                    for post in policy.businesses:
                        if post.business.value != 'assist_in_charge':
                            values[post.business.value].update(eligibility_form_values(post.eligibility))
                for identity, value in after.items():
                    previous = before.get(identity, {})
                    changes = [name for name in value if value[name] != previous.get(name)]
                    if changes:
                        ui.label(business_label(identity, value.get('display_name'), value.get('display_name_zh'))).classes("font-semibold")
                        for name in changes:
                            old_value = field_value(name, previous[name], people=people) if name in previous else L('新增', 'New')
                            ui.label(f"{L(*FIELD_LABELS[name])}: {old_value} → {field_value(name, value[name], people=people)}").classes("w-full break-words text-sm")
        command, busy = f"dated-adopt:{uuid4().hex}", [False]
        async def submit():
            if busy[0] or editor.dirty or editor.generation != generation or editor.snapshot != reviewed:
                return
            busy[0] = True
            editor.saving = True
            refresh()
            submit_button.disable()
            def settled(result):
                editor.finish(None if result is _OPERATION_FAILED else result)
                busy[0] = False
                if receipt.is_deleted:
                    return
                refresh()
                if result is not _OPERATION_FAILED:
                    _receipt(receipt, result)
                    if not modal.is_deleted:
                        modal.close()
                elif not submit_button.is_deleted:
                    submit_button.enable()
            await _run(lambda: workflow.adopt_dated_draft_policy(reviewed.schedule_id, current.revision,
                expected_version=reviewed.version, command_id=command, calendar_revisions=calendar_versions), on_settled=settled, progress="generate")
        submit_button = ui.button(L("確認重新生成", "Regenerate"), on_click=submit).props("data-testid=dated-confirm-adopt")
        ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
    modal.on("hide", modal.delete)
    modal.open()


async def render_rebuild(workflow, publication, entry, receipt, *, from_task='', page=1):
    calendars, calendar_versions = (), ()
    policy_revision = publication.plan.policy_ref.revision
    if draft_kind(publication.plan) == 'weekly' and publication.plan.custom is None:
        def capture():
            from nicegui_app.services.policy_calendars import calendar_years
            current = workflow.policy_current(publication.plan.policy_ref.year_start)
            choices = tuple(workflow.policy_calendar(year) for year in calendar_years(publication.plan.schedule.dates[0]))
            return current.revision, choices
        captured = await _run(capture)
        if captured is _OPERATION_FAILED:
            return
        policy_revision, calendars = captured
        calendar_versions = tuple((item.year_start, item.revision) for item in calendars)
    plan = publication.plan
    if plan.custom is not None:
        description = L("按已儲存的自訂設定重新排更。", "Use the saved custom settings to reschedule duties.")
    elif isinstance(plan, CpDraft):
        description = L("按這次 CP 的設定重新排更。", "Use this CP activity’s saved settings to reschedule duties.")
    else:
        description = L("按現行學年規則重新排更。", "Use the current school-year rules to reschedule duties.")
    with dialog(title=L("確認重建草稿", "Confirm draft rebuild"), description=description,
                presentation="alert", test_id="dated-rebuild-confirm") as modal:
        render_snapshot_identity(publication, test_id='roster-rebuild-source')
        if plan.locks:
            count = len(plan.locks)
            ui.label(L(f"重建後會解除 {count} 個席位的鎖定。",
                       "Rebuilding clears the lock on one seat." if count == 1 else f"Rebuilding clears locks on {count} seats.")).style("margin-top:0.75rem")
        if plan.exceptions.reopened:
            from nicegui_app.ui.publication_transfer import adjustment_label
            ui.label(L("曾重開的席位", "Reopened seats")).classes('font-semibold').style(
                "margin-top:0.875rem").props("data-testid=dated-rebuild-openings")
            ui.label(L("新草稿會按原有停開設定及適用規則排更，請再核對以下席位。",
                       "Check these seats in the new draft. The original closures and scheduling rules will apply."))
            with ui.element('ul').classes('w-full').style('list-style:disc;padding-inline-start:1.25rem;margin:0.375rem 0 0'):
                for key in plan.exceptions.reopened:
                    with ui.element('li'):
                        ui.label(adjustment_label(plan.schedule, key)).style('overflow-wrap:anywhere')
        summary = _calendar_summary(calendars, publication.plan.schedule.dates)
        if summary:
            ui.label(summary).style('white-space:pre-line').props('data-testid=dated-rebuild-calendar')
        command, busy = f"dated-rebuild:{uuid4().hex}", [False]
        def work():
            return workflow.rebuild_withdrawn_publication(publication.identity,
                expected_version=publication.version, expected_draft_version=entry.draft_version,
                policy_revision=policy_revision, command_id=command, calendar_revisions=calendar_versions)
        async def submit():
            if busy[0]:
                return
            busy[0] = True
            submit_button.disable()
            result = await _run(work, progress="generate")
            if result is not _OPERATION_FAILED:
                _receipt(receipt, result)
                modal.close()
                with receipt.parent_slot:
                    ui.button(L("核對重建草稿", "Review rebuilt draft"),
                              on_click=lambda: navigate_to(detail_destination(result.snapshot.schedule_id, from_task=from_task, page=page))).props("data-testid=dated-open-rebuilt")
            else:
                busy[0] = False
                submit_button.enable()
        with ui.row().classes('items-center gap-2').style('margin-top:1rem'):
            submit_button = ui.button(L("確認重建", "Rebuild"), on_click=submit).props("data-testid=dated-confirm-rebuild")
            ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
    modal.on("hide", modal.delete)
    modal.open()


async def _read_publish_reviews(workflow, reviewed, entry, *, reconcile=True, on_denied=None):
    return_review = {"items": [], "ready": True}
    review_returns = getattr(workflow, "reconcile_draft_return_publication", None) if reconcile else None
    if review_returns is None:
        review_returns = getattr(workflow, "draft_return_publication_review", None)
    if review_returns is not None:
        return_review = await _run(lambda: review_returns(reviewed.schedule_id, expected_draft_version=reviewed.version),
                                   on_denied=on_denied)
        if return_review is _OPERATION_FAILED:
            return None
    initial_review = None
    review_exception = getattr(workflow, "initial_publication_exception_review", None)
    if (review_exception is not None and getattr(workflow, "can_review_initial_publication_exception", False)
            and not entry.publication_id and return_review["ready"] and not return_review.get("schedulingBlockers")
            and return_review.get("routingBackupStatus") != "pending"):
        initial_review = await _run(lambda: review_exception(reviewed.schedule_id, expected_draft_version=reviewed.version),
                                    on_denied=on_denied)
        if initial_review is _OPERATION_FAILED:
            return None
    return return_review, initial_review


async def render_publish(workflow, editor, entry, receipt, refresh, *, on_vacancies=None, from_task='', page=1, export_owner=None):
    client = ui.context.client
    if editor.dirty or editor.saving or editor.recovery_pending:
        return
    if entry.publication_id and not callable(getattr(workflow, "republish_dated_draft", None)):
        receipt.set_text(L("重新發布已撤回並重建的更表，請使用原維護流程。",
            "Use the existing maintenance workflow to republish a withdrawn and rebuilt roster."))
        return
    reviewed, generation = editor.snapshot, editor.generation
    reviews = await _read_publish_reviews(workflow, reviewed, entry,
                                          on_denied=export_owner.deny if export_owner else None)
    if (reviews is None or receipt.is_deleted or editor.dirty or editor.saving or editor.recovery_pending
            or editor.generation != generation or editor.snapshot != reviewed):
        return
    with client:
        _render_publish_dialog(workflow, editor, entry, receipt, reviewed, generation, reviews[0], refresh,
                               on_vacancies=on_vacancies, from_task=from_task, page=page, initial_review=reviews[1], export_owner=export_owner)

def _render_publish_dialog(workflow, editor, entry, receipt, reviewed, generation, return_review, refresh, *,
                           on_vacancies=None, from_task='', page=1, initial_review=None, export_owner=None):
    receipt.props(remove='data-publish-blocked')
    vacancies = sum(cell.state == "vacant" for cell in reviewed.draft.cells)
    if vacancies and initial_review is None:
        if on_vacancies is not None:
            on_vacancies()
            return
        receipt.props('data-publish-blocked=vacancy')
        receipt.set_text(L(f"仍有 {vacancies} 個空缺。請補上合資格風紀，或先核准並儲存停開安排，再發布。",
                          f"{vacancies} {'duty is' if vacancies == 1 else 'duties are'} unfilled. Assign eligible prefects or approve and save the closures before publishing."))
        return
    exceptional = tuple(cell for cell in reviewed.draft.cells if cell.state == "unavailable")
    closure_reason_optional = getattr(workflow, "closure_reason_optional", False)
    unavailable = {item.seat: item.approval_reference for item in reviewed.draft.exceptions.unavailable}
    is_head = getattr(workflow, "access_mode", None) is AccessMode.MEMBER
    can_recover_publication = is_head and not entry.publication_id
    consequence = L("發布後才會計入已編排服務時數。", "Only published assignments count toward scheduled service time.")
    if is_head:
        consequence = L("發布後，獲編排的風紀可在「我的當值」查看安排。這些當值會計入已編排服務時數。",
                        "Once published, assignments appear in My duties for the Study Prefects on duty and count towards their scheduled service hours.")
    with dialog(title=L("確認發布", "Confirm publication"), description=consequence,
                presentation="alert", test_id="dated-publish-confirm") as modal:
        render_snapshot_identity(reviewed, test_id='roster-publication-source')
        request = ui.context.client.request
        if is_head and request is not None and request.url.path.startswith('/members/head/rosters/'):
            from nicegui_app.ui.picture_guide import picture_guide_button
            with ui.row().classes("items-center gap-2"):
                ui.button(L('發布操作導覽', 'Publication tour')).props(
                    'flat type=button data-workflow-tour-open=dated-publish-confirm data-testid=publish-tour-open')
                picture_guide_button("head-rosters", only="guide-head-publish")
        requirements = ui.column().classes("w-full gap-2")
        decisions = ui.column().classes("w-full gap-2")
        owners = []
        active_owner = None
        active_panel = None
        active_actions = None
        refresh_after_decision = None
        checking = loading_decision = decision_in_flight = refresh_needed = draft_invalid = False
        routing_pending = False
        review_error = ""
        selected_returns = []
        hard_blockers = []
        return_consent = override = override_reason = None
        prior_bases = None

        def deny_review():
            if modal.is_deleted:
                return
            modal.delete()
            for owner in owners:
                owner.dispose()
            if export_owner is not None:
                export_owner.deny()
            elif not receipt.is_deleted:
                receipt.set_text(L("目前無權核對這份草稿，請重新登入。", "Access changed. Please sign in again."))

        def decision_locked():
            return (checking or loading_decision or decision_in_flight
                    or any(owner.navigation_locked() for owner in owners))

        def sync_dialog():
            if modal.is_deleted:
                return
            locked = decision_locked() or busy[0]
            if locked:
                modal.props("persistent")
            else:
                modal.props(remove="persistent")
            cancel.set_enabled(not locked and not busy[0])
            if checking or refresh_needed or draft_invalid:
                requirements.props("inert")
            else:
                requirements.props(remove="inert")
            recheck_button.set_enabled(not locked and not busy[0] and not source_changed()
                and (active_owner is None or active_owner.settled_receipt is not None or active_owner.denied or refresh_needed))
            if active_actions is not None and not active_actions.is_deleted:
                if source_changed() or refresh_needed or locked:
                    active_actions.props("inert")
                else:
                    active_actions.props(remove="inert")
            ready()

        def activity_changed(active):
            nonlocal decision_in_flight
            decision_in_flight = active
            if not active and active_owner and active_owner.attempt and active_owner.attempt["state"] == "not_committed":
                require_refresh()
            else:
                sync_dialog()

        async def decision_idle():
            nonlocal refresh_after_decision
            owner, refresh_after_decision = refresh_after_decision, None
            if (owner is not None and owner is active_owner and owner.alive()
                    and not modal.is_deleted and not decision_locked()):
                await recheck(automatic=True)

        async def open_decision(waiting):
            nonlocal loading_decision, active_owner, active_panel, active_actions
            if (source_changed() or checking or loading_decision or decision_in_flight or refresh_needed
                    or active_owner is not None or routing_pending or busy[0]):
                return
            loading_decision = True
            sync_dialog()
            portal = workflow.portal
            try:
                request_data = await run.io_bound(lambda: portal.exchange_request(waiting["id"], head=True))
                current = await run.io_bound(lambda: workflow.dated_draft_snapshot(reviewed.schedule_id))
            except PermissionError:
                deny_review()
                return
            except Exception:
                if not modal.is_deleted:
                    require_refresh()
                return
            finally:
                loading_decision = False
                sync_dialog()
            if modal.is_deleted or source_changed():
                return
            if current != reviewed:
                invalidate_draft()
                return
            proposal = request_data["proposal"]
            if (request_data["id"] != waiting["id"] or request_data["version"] != waiting["version"]
                    or request_data["proposalDigest"] != waiting["proposalDigest"]
                    or request_data["status"] != "WAITING_HEAD" or proposal.get("kind") != "DRAFT_RECIPROCAL_RETURN"
                    or proposal.get("draftId") != reviewed.schedule_id):
                require_refresh()
                return
            from nicegui_app.services.member_exchanges import ExchangeRequestVersionConflict
            from nicegui_app.services.member_exchange_validation import same_assignment, seat, seat_value
            from roster_core.draft_returns import intended_assignment
            from nicegui_app.ui.member_mutation import MemberMutation
            from nicegui_app.ui.page_routes.member_exchanges import (proposal_view, render_request_actions,
                render_request_deadlines, request_actions, request_state_label, status_label)
            before = proposal["before"][0]
            try:
                source_matches = same_assignment(before,
                    intended_assignment(reviewed.draft, seat(seat_value(before))))
            except ValueError:
                source_matches = False
            if not source_matches:
                require_refresh()
                return

            class InlineDecision(MemberMutation):
                def _retry_conflict_is_definitive(self, error):
                    # The service found no receipt for the exact command before
                    # rejecting the reviewed request version and rolling back.
                    return isinstance(error, ExchangeRequestVersionConflict)

                async def retry_original(self):
                    activity_changed(True)
                    try:
                        await super().retry_original()
                    finally:
                        activity_changed(False)
                    await decision_idle()

            with decisions, ui.column().classes("w-full gap-2") as panel:
                active_panel = panel
                ui.label(L("在這裏核對補當值申請", "Review the return request here")).classes("font-semibold")
                render_request_deadlines(request_data)
                if request_data["policyRevision"] != proposal["policyRevision"]:
                    ui.label(L("目前審核規則", "Current review policy")
                        + f" v{request_data['policyRevision']} · " + L("原同意保留。", "Original consent remains."))
                consented = tuple(scope for event in request_data["events"] if event["action"] in {"SUBMITTED", "ACCEPTED"}
                    for scope in event["evidence"].get("oneOffConsent", ()))
                choices = request_actions(request_data, head=True)
                if request_data.get("recheck"):
                    ui.label(request_state_label(request_data, choices)).props("role=status")
                proposal_view(proposal, consented_scopes=consented, status=request_data["status"], compact=True,
                              reply_closed=bool(request_data.get("recheck")))
                ui.label(proposal["reason"]).style("overflow-wrap:anywhere")
                outcome = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=inline-return-receipt")
                owner = InlineDecision(panel, outcome,
                    describe=lambda result: status_label(result["status"], "DRAFT_RECIPROCAL_RETURN"),
                    test_id="inline-return", concise=True, retry_backup=True, receipt_feedback=True,
                    on_terminal=lambda: deny_review() if owner.denied else None)
                owners.append(owner)
                active_owner = owner
                actions = active_actions = ui.column().classes("w-full")

                def close_review():
                    nonlocal active_owner, active_panel, active_actions
                    if owner.navigation_locked() or decision_locked():
                        return
                    if active_owner is not owner:
                        if active_owner is None and not recheck_button.is_deleted:
                            recheck_button.run_method("focus")
                        return
                    active_owner = active_panel = active_actions = None
                    if owner.settled_receipt is None:
                        owner.dispose()
                        owners.remove(owner)
                        panel.delete()
                    else:
                        actions.clear()
                    sync_dialog()
                    recheck_button.run_method("focus")

                back_to_review = ui.button(L("返回發布核對", "Return to publication review"),
                    on_click=close_review).props("flat")

                async def settled(result):
                    nonlocal refresh_after_decision
                    if modal.is_deleted or not owner.alive():
                        return
                    actions.clear()
                    if not back_to_review.is_deleted:
                        back_to_review.delete()
                    require_refresh()
                    if result["backupStatus"] != "pending" and result["status"] in {"AWAITING_PUBLICATION", "DECLINED", "INVALIDATED"}:
                        refresh_after_decision = owner
                    outcome.run_method("focus")

                render_request_actions(portal, request_data, choices, actions, owner, outcome,
                    head=True, after=settled, result_path=None, draft_review=(reviewed.schedule_id, reviewed.version),
                    can_submit=lambda: not (source_changed() or checking or refresh_needed or busy[0]),
                    activity_changed=activity_changed, on_idle=decision_idle)
            sync_dialog()

        def require_refresh():
            nonlocal refresh_needed, review_error
            refresh_needed = True
            review_error = ""
            sync_dialog()

        def invalidate_draft():
            nonlocal draft_invalid
            draft_invalid = True
            confirmed.set_value(False)
            for check in (return_consent, override):
                if check is not None:
                    check.set_value(False)
            sync_dialog()

        async def recheck(*, automatic=False):
            nonlocal return_review, initial_review, checking, refresh_needed, review_error, active_owner, active_panel, active_actions
            if (modal.is_deleted or busy[0] or decision_locked()
                    or active_owner is not None and active_owner.settled_receipt is None
                    and not active_owner.denied and not refresh_needed):
                return
            if source_changed():
                invalidate_draft()
                return
            checking = True
            sync_dialog()
            message = ""
            try:
                latest, pending = await run.io_bound(lambda: (
                    workflow.dated_draft_snapshot(reviewed.schedule_id), workflow.pending_backup_obligation_count()))
                if modal.is_deleted:
                    return
                if latest != reviewed or source_changed():
                    invalidate_draft()
                    return
                if pending:
                    message = L("仍有備份待修復。請完成原復原程序再重新核對。",
                                "Backup repair is pending. Settle the original recovery before reviewing again.")
                    return
                # Automatic refreshes only read. Explicit review retains
                # the operator-owned routing reconciliation when it is due.
                reviews = await _read_publish_reviews(workflow, reviewed, entry, reconcile=not automatic,
                                                      on_denied=deny_review)
                if modal.is_deleted:
                    return
                if source_changed():
                    invalidate_draft()
                    return
                if reviews is None:
                    message = L("重新核對未能完成；已填內容保留。", "Review could not refresh; your input is retained.")
                    return
                if active_owner is not None and active_owner.settled_receipt is None:
                    abandoned_owner = active_owner
                    active_owner = None
                    if abandoned_owner.alive():
                        abandoned_owner.dispose()
                    owners.remove(abandoned_owner)
                    active_panel.delete()
                active_owner = active_panel = active_actions = None
                return_review, initial_review = reviews
                refresh_needed = False
                draw_requirements()
            except PermissionError:
                deny_review()
            except Exception:
                message = L("未能確認目前草稿及審核資料；已填內容保留。",
                            "Could not verify the current draft or review data. Your input is retained.")
            finally:
                checking = False
                if message and not modal.is_deleted:
                    refresh_needed = True
                    review_error = message
                sync_dialog()

        if exceptional:
            ui.label(L(f"需核對的停開安排：{len(exceptional)} 項", f"Closures to review: {len(exceptional)}")).props('data-testid=dated-publish-unavailable-count')
            with ui.scroll_area().classes("w-full").style(f"height:{min(144, len(exceptional) * 48)}px"):
                weekly = draft_kind(reviewed.draft) == "weekly"
                for cell in exceptional:
                    row = row_for_seat(reviewed.draft.schedule, cell.key)
                    title = draft_post_title(row, weekly=weekly)
                    ui.label(f"{date_range_text(cell.key.duty_date, cell.key.duty_date)} · {title} #{cell.key.seat_index} · {unavailable[cell.key]}")
            reason = ui.input(L("停開原因（選填）", "Closure reason (optional)") if closure_reason_optional
                else L("停開原因（必填）", "Closure reason (required)")).classes("w-full").props("data-testid=dated-approval-reason")
            source = ui.input(L("批准來源", "Approval source")).classes("w-full").props("data-testid=dated-approval-source")
        def draw_requirements():
            nonlocal routing_pending, selected_returns, return_consent, override, override_reason, hard_blockers, prior_bases
            warnings = initial_review["warnings"] if initial_review else []
            blockers = initial_review["blockers"] if initial_review else return_review.get("schedulingBlockers", [])
            external = initial_review["externalOverlaps"] if initial_review else []
            hard_blockers = [row for row in blockers if row["rules"] != ["pending_return"] or warnings]
            routing_pending = return_review.get("routingBackupStatus") == "pending"
            items = return_review["items"]
            selected_returns = [{key: item[key] for key in ("id", "version", "proposalDigest")} for item in items]
            return_basis = tuple((item["id"], item["version"], item["proposalDigest"]) for item in items)
            admin_basis = (warnings, blockers, external, initial_review["fingerprint"] if initial_review else None)
            returns_ready = return_review["ready"] and not routing_pending
            whole_basis = (return_basis, tuple(item["status"] for item in items), returns_ready,
                           return_review.get("blockerCode"), admin_basis)
            same_whole = prior_bases is not None and prior_bases[0] == whole_basis
            same_returns = prior_bases is not None and prior_bases[1] == return_basis
            same_admin = prior_bases is not None and prior_bases[2] == admin_basis
            keep_return = bool(same_returns and return_consent is not None and return_consent.value)
            keep_admin = bool(same_admin and override is not None and override.value)
            admin_reason = override_reason.value if same_admin and override_reason is not None else ""
            prior_bases = whole_basis, return_basis, admin_basis
            return_consent = override = override_reason = None
            if not same_whole:
                confirmed.set_value(False)
            requirements.clear()
            with requirements:
                if routing_pending:
                    ui.label(L("補當值審核已儲存。請先修復備份，再發布更表。",
                        "The return-cover review was updated. Repair its backup before publishing.")).props("data-testid=dated-routing-backup-pending")
                    from nicegui_app.ui.reference_details import reference_details
                    reference_details((L("操作參考編號", "Command reference"), return_review["routingCommandId"])).props(
                        "data-testid=dated-routing-command")
                    if getattr(workflow, 'access_mode', None) is AccessMode.MEMBER:
                        ui.label(L("請聯絡獲授權的維護人員修復備份，毋須重複儲存。",
                            "Ask the authorised maintenance operator to repair the original backup before making further changes.")).props("data-testid=dated-routing-repair-owner")
                    else:
                        ui.link(L("前往設定／恢復保障", "Open settings / recovery protection"), "/settings")
                if items:
                    from nicegui_app.ui.member_exchange_workbench import duty_change, proposal_people
                    ui.label(L("一併套用雙方已同意的補當值安排", "Include consented return cover in this publication")
                        if return_review["ready"] else L("待核對的補當值安排", "Return-cover replacements awaiting review")).classes("font-semibold")
                    names = proposal_people({"before": [item["before"] for item in items],
                                             "after": [item["after"] for item in items]})
                    for item in items:
                        old, new = item["before"], item["after"]
                        duty_change(old, new, names=names, original=L("草稿原定", "Draft assignment"),
                                    proposed=L("隨表發布後", "If published"), test_id="dated-return-change")
                    if returns_ready:
                        return_consent = ui.checkbox(L("我已核對以上替換，確認與本份週表一起發布",
                            "I reviewed these replacements and confirm publishing them with this roster"), value=keep_return).classes(
                                "w-full").props("data-testid=dated-return-consent")
                        return_consent.on_value_change(lambda _: ready())
                if not return_review["ready"]:
                    messages = {
                        "WAITING_HEAD": L("等待 Head 審核；如已跨截止時間，請核對緊急處理要求。",
                                          "Head review is pending. Check the emergency requirements if the ordinary cutoff has passed."),
                        "WAITING_RECIPIENT": L("等待對方親自同意。", "Waiting for the counterpart to consent in person."),
                        "NOT_CONFIGURED": L("尚缺協作設定，完成設定後再核對。", "Collaboration settings are missing. Configure them before reviewing again."),
                    }
                    ui.label(messages.get(return_review.get("blockerCode"), L("申請或時間條件已變，請重新核對。",
                        "The request or timing conditions changed. Review again."))).props("data-testid=dated-return-blocker")
                    if return_review.get("missingConfiguration"):
                        ui.label(L("尚待設定：", "Settings to complete: ")
                                 + missing_policy_settings(return_review["missingConfiguration"]))
                    if not routing_pending and getattr(workflow, "access_mode", None) is AccessMode.MEMBER:
                        for waiting in items:
                            if waiting["status"] != "WAITING_HEAD":
                                continue
                            target = waiting["before"]
                            label = f"{date_range_text(target['date'], target['date'])} · {business_label(target['post'], target.get('postLabel'), target.get('postLabelZh'))} #{target['seatIndex']}"
                            with ui.row().classes("items-center"):
                                ui.button(L(f"核對補當值安排 · {label}", f"Review return cover here · {label}"),
                                    on_click=lambda waiting=waiting: open_decision(waiting)).props("outline type=button data-testid=dated-inline-return")
                                ui.link(L("開啟完整申請（新分頁）", "Open the full request (new tab)"),
                                    f"/members/head/exchanges/{waiting['id']}", new_tab=True).classes("min-h-11")
                if warnings or hard_blockers:
                    _initial_publication_findings(warnings, hard_blockers, draft=reviewed.draft)
                if external:
                    from nicegui_app.ui.external_overlap import render_overlaps
                    render_overlaps(external)
                    if any(row["hard"] for row in external):
                        ui.label(L("行政確認只適用於所列正式重疊。外隊原安排保持原狀。",
                            "Administrative confirmation covers these exact hard overlaps. The external assignments keep their existing values."))
                if warnings and not blockers:
                    override = ui.checkbox(L("我確認上述例外並發布首版更表",
                        "I accept these exceptions and confirm the first publication"), value=keep_admin).classes("w-full")
                    override.on_value_change(lambda _: ready())
                    override_reason = ui.textarea(L("行政例外原因（選填）", "Administrative reason (optional)"),
                        value=admin_reason).props("autogrow rows=2 maxlength=2000").classes("w-full")
            submit_button.set_text(L("以行政例外發布", "Publish with administrative exceptions") if override is not None
                else L("確認發布", "Publish"))

        review_label = (L("我已核對整份更表及停開安排", "I have checked the whole roster and the closures") if exceptional
                        else L("我已核對整份更表", "I have checked the whole roster"))
        confirmed = ui.checkbox(review_label).classes("w-full").props('data-testid=dated-publish-reviewed')
        busy = [False]

        async def submit():
            if externally_blocked() or busy[0] or missing_items():
                ready()
                return
            command = f"dated-publish:{uuid4().hex}"
            evidence = ()
            if exceptional:
                evidence = tuple(ApprovalAttestation(cell.key, unavailable[cell.key], (reason.value or "").strip(), (source.value or "").strip())
                                 for cell in exceptional)
            options = {"expected_draft_version": reviewed.version, "command_id": command, "approvals": evidence}
            if selected_returns:
                options["draft_returns"] = selected_returns
            administrative = override is not None
            if administrative:
                options["administrative_exception"] = {"fingerprint": initial_review["fingerprint"], "confirmed": True,
                    "reason": str(override_reason.value or "")}
            if entry.publication_id:
                writer = workflow.republish_dated_draft
                args = (PublicationId(entry.publication_id),)
                options["expected_version"] = entry.publication_version
            else:
                writer = workflow.publish_dated_draft
                args = (reviewed.schedule_id,)

            def finish(result):
                busy[0] = editor.saving = False
                editor.recovery_pending = result.backup_status == "pending"
                editor._published_source_readonly = True
                refresh()
                modal.close()
                with receipt.parent_slot:
                    if administrative:
                        ui.label(L("已以行政例外建立正式 v1。", "Official v1 was created with administrative exceptions."))
                    ui.button(L("查看已發布更表／下載", "View published roster / download"),
                        on_click=lambda: navigate_to(detail_destination(result.snapshot.identity.value,
                            from_task=from_task, page=page))).props("data-testid=dated-open-publication")
                    if export_owner is not None and not editor.recovery_pending:
                        from nicegui_app.ui.head_sharing import published_sharing
                        with ui.row().classes('sy-published-sharing'):
                            published_sharing(workflow.portal, export_owner, result.snapshot)

            def release():
                busy[0] = editor.saving = False
                if not modal.is_deleted:
                    modal.close()
                refresh()

            def review_after_no_commit():
                busy[0] = editor.saving = False
                refresh()
                require_refresh()
                recovery_status.set_text(L("原指令已確認未發布。輸入保留，請重新核對後再決定。",
                    "The original command did not publish. Inputs are retained. Review again before deciding."))

            busy[0] = True
            sync_dialog()
            if can_recover_publication:
                attempt = PublicationDialogAttempt(receipt, reviewed, command=command, operation="published",
                    writer=writer, args=args, kwargs=options,
                    runner=partial(_run, conflict_receipt=recovery_status, progress="publish"), show_receipt=_show_roster_result,
                    after=finish, close=release, retry_slot=recovery, feedback=recovery_status,
                    on_not_committed=review_after_no_commit, reader=workflow.publication_command_result,
                    on_denied=export_owner.deny if export_owner else None)
                editor.saving = True
                refresh()
                await attempt.dispatch()
                return
            result = await _run(lambda: writer(*args, **options), progress="publish")
            if result is not _OPERATION_FAILED:
                _show_roster_result(receipt, result)
                finish(result)
            else:
                busy[0] = False
                sync_dialog()

        def missing_items():
            items = []
            if exceptional:
                if not closure_reason_optional and not (reason.value or "").strip():
                    items.append((reason, L("停開原因", "closure reason")))
                if not (source.value or "").strip():
                    items.append((source, L("批准來源", "approval source")))
            if return_consent is not None and not return_consent.value:
                items.append((return_consent, L('確認一併發布補當值安排', 'confirmation of return cover')))
            if override is not None and not override.value:
                items.append((override, L('明示接受行政例外', 'explicit acceptance of the administrative exception')))
            if not confirmed.value:
                items.append((confirmed, L('核對整份更表', 'review of the whole roster')))
            return items

        def source_changed():
            return (draft_invalid or editor.dirty or editor.saving or editor.recovery_pending
                    or editor.generation != generation or editor.snapshot != reviewed)

        def externally_blocked():
            return (routing_pending or not return_review["ready"] or source_changed() or bool(hard_blockers)
                    or checking or loading_decision or decision_in_flight or refresh_needed or active_owner is not None
                    or any(owner.navigation_locked() for owner in owners))

        def focus_first():
            if busy[0] or externally_blocked():
                return
            items = missing_items()
            if items:
                field, _ = items[0]
                ui.run_javascript(f'{{const el=document.getElementById("{field.html_id}");'
                                  'const target=el?.matches("input,textarea,[role=checkbox]") ? el : el?.querySelector("input,textarea"); target?.focus();}')

        progress = ui.label().classes("text-sm").props("role=status data-testid=dated-publish-progress")
        locate = ui.button(L('前往首個待補項目', 'Go to first missing item'), on_click=focus_first).props('flat type=button')
        submit_button = ui.button(L("確認發布", "Publish"), on_click=submit).classes("w-full").props("data-testid=dated-confirm-publish")
        def ready():
            missing = missing_items()
            blocked = externally_blocked()
            actionable = not busy[0] and not blocked
            submit_button.set_enabled(actionable and not missing)
            fields = (confirmed, return_consent, override, override_reason)
            if exceptional:
                fields += (reason, source)
            for field in fields:
                if field is not None and not field.is_deleted:
                    field.set_enabled(not busy[0])
            earlier_fields = any(field is not confirmed for field, _ in missing)
            locate.set_visibility(actionable and earlier_fields)
            if busy[0]:
                # The signed-in initial publication owns a single recovery status.
                message = "" if can_recover_publication else L('正在發布…', 'Publishing…')
            elif source_changed():
                message = L('草稿狀態已變，請返回草稿重新核對。', 'The draft has changed. Return to it and review again.')
            elif checking:
                message = L("正在重新核對發布。", "Refreshing publication review.")
            elif any(owner.pending_backup() for owner in owners):
                message = L("請先修復補當值審核的備份，再發布更表。",
                            "Publication is on hold pending backup repair for the return-cover decision.")
            elif refresh_needed:
                message = review_error or L("已保留輸入，請按「重新核對草稿」。",
                                           "Your entries have been kept. Select Review draft again.")
            elif routing_pending or not return_review["ready"] or hard_blockers:
                reasons = []
                if routing_pending:
                    reasons.append(L("補當值審核的備份待修復", "the return-cover review backup needs repair"))
                if not return_review["ready"]:
                    # Read the current review, not the last command's status.
                    code = return_review.get("blockerCode")
                    statuses = {item["status"] for item in return_review["items"]}
                    if code == "WAITING_HEAD" or "WAITING_HEAD" in statuses:
                        reasons.append(L("等待 Head 審核", "Head review"))
                    if code == "WAITING_RECIPIENT" or "WAITING_RECIPIENT" in statuses:
                        reasons.append(L("等待對方同意", "counterpart consent"))
                    if code == "NOT_CONFIGURED":
                        reasons.append(L("尚缺協作設定", "collaboration settings are incomplete"))
                    elif code not in {"WAITING_HEAD", "WAITING_RECIPIENT"}:
                        reasons.append(L("請重新核對補當值條件", "return-cover conditions need review"))
                if hard_blockers:
                    reasons.append(L("上方所列的其他要求須處理", "other requirements listed above need attention"))
                message = L("發布暫停：", "Publication is on hold: ") + L("、", ", ").join(reasons)
            elif blocked:
                message = ''
            elif missing and not earlier_fields:
                message = ''
            elif missing:
                message = L('尚欠：', 'Still needed: ') + L('、', ', ').join(label for _, label in missing)
            else:
                message = L('可發布。', 'Ready to publish.')
            items = return_review["items"]
            has_return_context = bool(items) or any(owner.settled_receipt is not None for owner in owners)
            return_review_current = not (busy[0] or source_changed() or refresh_needed or checking
                                         or decision_in_flight or any(owner.navigation_locked() for owner in owners))
            if has_return_context and return_review_current:
                pending_heads = sum(item["status"] == "WAITING_HEAD" for item in items)
                count = L(f"待 Head 審核的補當值安排：{pending_heads} 宗", f"Return cover awaiting Head review: {pending_heads}")
                message = count + (" · " + message if message else "")
            if progress.text != message:
                progress.set_text(message)
            progress.set_visibility(bool(message))
        confirmed.on_value_change(lambda _: ready())
        if exceptional:
            for field in (reason, source):
                field.on_value_change(lambda _: ready())
        with ui.column().classes("w-full gap-2") as recovery:
            recovery_status = ui.label().props("role=status aria-live=polite data-testid=dated-publish-recovery")
        def cancel_review():
            if not busy[0] and not decision_locked():
                modal.close()

        with ui.row().classes("w-full items-center gap-2"):
            recheck_button = ui.button(L("重新核對草稿", "Review draft again"),
                on_click=lambda: recheck()).props("outline type=button")
            cancel = ui.button(L("取消", "Cancel"), on_click=cancel_review).props("flat data-testid=dated-cancel-publish")
        draw_requirements()
        sync_dialog()

    def close_dialog():
        # A close already in transit must not discard an active or unresolved decision.
        if decision_locked() or busy[0]:
            modal.open()
            return
        for owner in owners:
            owner.dispose()
        modal.delete()

    modal.on("hide", close_dialog)
    modal.open()


def _initial_publication_findings(warnings, blockers, *, draft):
    labels = {
        "vacancy": L("仍有崗位尚欠人手", "A required duty is still unfilled"),
        "scheduling_paused": L("已暫停編更。請改派其他風紀，或先恢復編更。", "Scheduling paused. Choose another prefect or resume scheduling first."),
        "membership_or_questionnaire": L("當日隊籍或可當值日登記未符合要求", "Membership or the availability form does not meet the requirements for this date"),
        "person_changed": L("姓名紀錄已變，須重新核對草稿", "The recorded name changed; review the draft again"),
        "external_overlap": L("與外隊正式當值重疊", "Overlaps an external hard duty"),
        "outside_scope": L("涉及所選學年以外的更表", "The other roster is outside the selected school year"),
        "pending_return": L("行政例外和待安排的補當值須分開處理", "Resolve pending return arrangements separately"),
        "qualification": L("崗位資格不符", "The person does not meet the duty requirements"),
        "training": L("當值日未有有效培訓紀錄", "No valid training record on this duty date"),
        "availability": L("本日不可當值", "Unavailable on this date"),
        "leave": L("本日有請假", "Leave on this date"),
        "same_day": L("同日另有當值", "Another duty on the same date"),
        "time_overlap": L("時段重疊", "Overlapping times"),
        "consecutive_day": L("連日常規模式當值", "Consecutive dates under weekly rules"),
    }

    def clock(minutes):
        return f"{minutes // 60:02}:{minutes % 60:02}"

    weekly = draft_kind(draft) == "weekly"
    titles = {
        (key.duty_date.isoformat(), key.business.value, key.seat_index): draft_post_title(row, weekly=weekly)
        for key, row in rows_by_seat(draft.schedule).items()
    }

    def location(raw, *, other_roster=False):
        day, post, number = raw
        # An overlap can reference a different publication with the same seat key.
        title = None if other_roster else titles.get(tuple(raw))
        if title is None:
            title = SERVICE_NAMES.get(post) or L("其他更表的當值", "Duty on another roster")
        return f"{date_range_text(day, day)} · {title} #{number}"

    with ui.column().classes("w-full gap-2"):
        if warnings:
            ui.label(L("首次發布的行政例外", "Administrative exceptions for first publication")).classes("font-semibold")
            ui.label(L("確認後，以草稿原班格建立正式 v1，計入當值及佔用，並送出站內通知。其他更表、人員資格、可當值及請假紀錄保持原狀。系統會記錄由你確認的例外。",
                       "Confirmation creates official v1 from these draft seats, counts the assignments and occupancy, and records in-app notices. Other rosters and personnel records keep their existing values. The exception is recorded as your decision."))
        for row in [*warnings, *blockers]:
            with ui.column().classes("gap-1"):
                ui.label(" · ".join(labels[rule] for rule in row["rules"])).classes("font-medium")
                references = []
                if "seat" in row:
                    detail = f" · {row['name']}" if "name" in row else ""
                    if row.get("room"):
                        detail += f" · {row['room']}"
                    ui.label(location(row["seat"]) + detail).style("overflow-wrap:anywhere")
                    if "personId" in row:
                        references.append((L("人員參考編號", "Person reference"), row["personId"]))
                for index, (identity, seat, _, _, start, end) in enumerate(row.get("assignments", ())):
                    version = f" · v{row['otherVersion']}" if index and "otherVersion" in row else ""
                    seat_label = location(seat, other_roster=bool(version))
                    ui.label(f"{seat_label} · {clock(start)}–{clock(end)}{version}").style("overflow-wrap:anywhere")
                    references.append((L("更表參考編號", "Roster reference") + f" · {seat_label}{version}", identity))
                if references:
                    reference_details(*references)


def render_withdraw(workflow, publication, receipt, *, on_commit=None, receipt_actions=None):
    if PublicationDialogAttempt.blocked(receipt, publication):
        return
    with dialog(title=L("撤回週表", "Withdraw roster"), description=L("撤回後此版本停止生效，需重建及重新核對才能發布。", "Withdrawal makes this version inactive. Rebuild and review before republishing."),
                presentation="alert", test_id="dated-withdraw-confirm") as modal:
        reason = ui.input(L("撤回原因（必填）", "Reason for withdrawal (required)")).classes("w-full")
        command = f"dated-withdraw:{uuid4().hex}"
        busy = [False]
        def accepted(result):
            if not modal.is_deleted:
                modal.close()
            if result.replayed:
                # A historical receipt must not replace a newer page projection.
                with receipt.parent_slot:
                    ui.button(L("重新載入核對目前週表", "Reload and review current roster"),
                        on_click=lambda: navigate_to(f"/rosters/{publication.identity.value}"))
                return
            if receipt_actions is not None:
                receipt_actions.clear()
            if on_commit is not None:
                on_commit(result)
            else:
                with receipt.parent_slot:
                    ui.button(L("查看撤回狀態／重建", "View withdrawal / rebuild"),
                              on_click=lambda: navigate_to(f"/rosters/{publication.identity.value}"))
        async def submit():
            note = (reason.value or "").strip()
            if busy[0] or PublicationDialogAttempt.blocked(receipt, publication) or not note:
                return
            busy[0] = True
            submit_button.disable()
            reason.disable()
            attempt = PublicationDialogAttempt(receipt, publication, command=command, operation="withdrawn",
                writer=workflow.withdraw_publication, args=(publication.identity,),
                kwargs=dict(expected_version=publication.version, command_id=command, reason=note),
                runner=partial(_run, progress="withdraw"), show_receipt=_receipt, after=accepted,
                close=lambda: modal.close() if not modal.is_deleted else None)
            await attempt.dispatch()
        submit_button = ui.button(L("確認撤回", "Withdraw"), on_click=submit).props("data-testid=dated-confirm-withdraw")
        submit_button.disable()
        reason.on_value_change(lambda _: submit_button.set_enabled(not busy[0] and bool((reason.value or "").strip())))
        ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
    modal.on("hide", modal.delete)
    modal.open()


def render_adjustment(workflow, publication, key, receipt, *, on_close=None, on_commit=None, receipt_actions=None, return_focus=None, from_task='', page=1):
    from nicegui_app.ui.publication_transfer import adjustment_label, adjustment_request, confirm_restore
    before = next(cell for cell in publication.plan.cells if cell.key == key)
    if before.state not in {"assigned", "vacant"} or PublicationDialogAttempt.blocked(receipt, publication):
        if on_close is not None:
            on_close()
        return
    seat_label = adjustment_label(publication.plan.schedule, key)
    next_panel = [None]
    with dialog(title=L("調整這項當值", "Adjust this duty"), description=L("主動選擇替補或空缺，核對摘要後提交。", "Choose a replacement or vacancy, then review the change."),
                presentation="sheet", test_id="dated-adjustment") as modal:
        ui.label(seat_label)
        if before.state == "assigned" and on_commit is not None and receipt_actions is not None:
            def transfer():
                from nicegui_app.ui.publication_transfer import open_publication_transfer
                next_panel[0] = lambda: open_publication_transfer(workflow, publication, key, receipt,
                    on_commit=on_commit, receipt_actions=receipt_actions, return_focus=return_focus)
                modal.close()
            ui.button(L("移動／互調安排", "Move / swap assignments"), icon="swap_horiz", on_click=transfer).props("flat data-testid=dated-transfer")
        from nicegui_app.ui.reference_search_select import ReferenceSearchSelect
        selection = ReferenceSearchSelect({}, label=L("替補或空缺", "Replacement or vacancy")).classes("w-full").props("data-testid=dated-replacement")
        selection.disable()
        explanation_host = ui.column().classes("w-full gap-1")
        reason = ui.input(L("調整原因（選填）", "Reason for change (optional)")).classes("w-full").props("data-testid=dated-adjust-reason")
        summary = ui.label().classes("sy-dated-receipt")
        command = f"dated-correct:{uuid4().hex}"
        candidates, busy = {}, [False]
        def valid():
            return selection.value in candidates and not busy[0]
        def changed():
            submit_button.set_enabled(valid())
            summary.set_text(f"{before.prefect_name or L('空缺', 'Vacant')} → {candidates.get(selection.value, L('尚未選擇', 'Not selected'))}")
        def accepted(result):
            chosen = next(cell.prefect_id for cell in result.snapshot.plan.cells if cell.key == key)
            if not modal.is_deleted:
                modal.close()
            if result.replayed:
                with receipt.parent_slot:
                    ui.button(L("重新載入核對目前週表", "Reload and review current roster"),
                        on_click=lambda: navigate_to(detail_destination(publication.identity.value, from_task=from_task, page=page)))
                return
            if receipt_actions is not None:
                receipt_actions.clear()
            if on_commit is not None:
                on_commit(result)
            else:
                with receipt.parent_slot:
                    ui.button(L("查看新版本／重新下載", "View new version / download"), on_click=lambda: navigate_to(detail_destination(publication.identity.value, from_task=from_task, page=page)))
            def restore():
                vacant = before.state == "vacant"
                request = adjustment_request(workflow, result.snapshot, {key: before.prefect_id},
                    command=command + ":restore", restore_from=None if vacant else publication.version,
                    reason="Operator confirmed recovery of the previous reviewed " + ("vacancy" if vacant else "assignment"))
                labels = [f"{seat_label} · {candidates.get(chosen, L('空缺', 'Vacant'))} → {before.prefect_name or L('空缺', 'Vacant')}"]
                confirm_restore(workflow, result.snapshot, receipt, request, labels,
                                on_commit=on_commit, receipt_actions=receipt_actions, return_focus=return_focus)
            with receipt_actions if receipt_actions is not None else receipt.parent_slot:
                restore_label = L("恢復原空缺", "Restore previous vacancy") if before.state == "vacant" else L("恢復原安排", "Restore previous assignment")
                restore_action = ui.button(restore_label, on_click=restore).props("outline")
                restore_action.set_enabled(result.backup_status != "pending")
        async def submit():
            if not valid() or PublicationDialogAttempt.blocked(receipt, publication):
                return
            chosen = None if selection.value == "__vacant__" else selection.value
            note = (reason.value or "").strip() or "Operator confirmed the reviewed duty change"
            busy[0] = True
            changed()
            selection.disable()
            reason.disable()
            attempt = PublicationDialogAttempt(receipt, publication, command=command, operation="corrected",
                writer=workflow.correct_publication, args=(publication.identity, {key: chosen}),
                kwargs=dict(expected_version=publication.version, command_id=command, reason=note),
                runner=partial(_run, progress="publish"), show_receipt=_receipt, after=accepted,
                close=lambda: modal.close() if not modal.is_deleted else None, changes={key: chosen})
            await attempt.dispatch()
        submit_button = ui.button(L("確認調整", "Confirm change"), on_click=submit).props("data-testid=dated-confirm-adjust")
        submit_button.disable()
        selection.on_value_change(lambda _: changed())
        reason.on_value_change(lambda _: changed())
        ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
        async def load():
            review = await _run(lambda: workflow.publication_candidate_review(publication.identity, key,
                expected_version=publication.version))
            if modal.is_deleted or review is _OPERATION_FAILED:
                return
            from nicegui_app.ui.person_labels import person_label
            from nicegui_app.ui.roster_workspace import candidate_details
            from nicegui_app.ui.roster_rule_details import render_duty_rule_details
            excluded = tuple(item for item in review.excluded if item.person.id != before.prefect_id)
            reviewed_people = (*review.eligible, *(item.person for item in review.excluded))
            person_details = candidate_details(reviewed_people)
            with explanation_host:
                render_duty_rule_details(publication.plan, key, people=reviewed_people, test_id='dated-adjust-rules')
            candidates.update({person.id: person_label(person.name, person_details[person.id])
                               for person in review.eligible if person.id != before.prefect_id})
            if excluded:
                from nicegui_app.ui.candidate_labels import duty_limit_note, render_excluded_people
                with explanation_host:
                    if not candidates and (note := duty_limit_note(excluded)):
                        ui.label(note)
                    render_excluded_people(excluded, person_details, test_id="dated-excluded",
                        require_access=lambda: workflow.publication_snapshot(publication.identity),
                        on_denied=modal.close)
            if before.prefect_id is not None:
                candidates["__vacant__"] = L("明確設為空缺", "Leave vacant")
            selection.set_options(candidates)
            selection.enable()
            changed()
        ui.timer(.05, load, once=True)
    def closed():
        if on_close is not None:
            on_close()
        modal.delete()
        if next_panel[0] is not None:
            next_panel[0]()
    modal.on("hide", closed)
    modal.open()
