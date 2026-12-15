"""CP activity entry and local downloads over the shared dated workflow."""
from datetime import date, timedelta
from uuid import uuid4

from nicegui import ui
from roster_core.cp_draft import CpDraft

from nicegui_app.ui.roster_context import get_roster_workflow as get_workflow
from nicegui_app.services.cp_form import cp_creation_values
from nicegui_app.services.dated_draft_types import draft_date_dependencies
from nicegui_app.services.policy_calendars import ActivityCalendarReview, frozen_activity_calendar
from nicegui_app.ui.components import dialog
from nicegui_app.ui.date_display import date_range_text, date_selection_text
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.roster_ui_common import (
    L, status_text, install_roster_styles as _styles, run_roster_action as _run, show_receipt as _receipt,
)
from nicegui_app.ui.roster_context import navigate_with_guard as navigate_to
from nicegui_app.ui.page_shared import _OPERATION_FAILED
from nicegui_app.ui.roster_context import roster_shell as page_shell
from nicegui_app.ui.business_labels import business_label, display_business_name
from nicegui_app.ui.roster_tasks import (
    render_hub_navigation, render_saved_heading, render_empty_history,
    render_summary_identity, detail_destination,
)


def render_cp_hub(*, history=False, page=1):
    _styles()
    workflow = get_workflow()
    with page_shell("/rosters", compact=True, workspace=True), ui.column().classes("sy-dated-work sy-weave-hub"):
        render_hub_navigation('cp', history=history)
        if not history:
            if not workflow.dashboard_summary(date.today() - timedelta(days=date.today().weekday()))["hasPrefects"]:
                ui.label(L("先建立名冊，再開始排班。", "Set up the directory before generating."))
                ui.button(L("建立名冊", "Set up directory"), on_click=lambda: navigate_to("/prefects"))
                return
            render_creation(workflow)
        render_saved_heading(history=history)
        entries = workflow.dated_roster_summaries(mode="cp", page=page)
        if history and not entries:
            render_empty_history('cp')
        for item in entries if history else entries[:1]:
            with ui.row().classes("w-full justify-between items-center border-b py-3"):
                render_summary_identity(item)
                ui.button(L("查看", "View"), on_click=lambda value=item: navigate_to(
                    detail_destination(value.route_id, from_task='history' if history else '', page=page))).props("outline")
        if history:
            with ui.row():
                if page > 1:
                    ui.button(L("上一頁", "Previous"), on_click=lambda: navigate_to(f"/rosters/history?mode=cp&page={page-1}")).props("flat")
                if len(entries) == 20:
                    ui.button(L("下一頁", "Next"), on_click=lambda: navigate_to(f"/rosters/history?mode=cp&page={page+1}")).props("flat")


def render_cp_settings(identity, expected_version):
    _styles()
    workflow = get_workflow()
    with page_shell("/rosters", compact=True), ui.column().classes("sy-dated-work"):
        render_hub_navigation('cp', settings=True)
        ui.label(L("修改 CP 活動設定", "Change CP activity settings")).classes("text-lg font-semibold").props('role=heading aria-level=2')
        ui.button(L("返回草稿", "Back to draft"), on_click=lambda: navigate_to(f"/rosters/{identity}")).props("flat")
        try:
            reviewed = workflow.dated_draft_snapshot(identity)
            if not isinstance(reviewed.draft, CpDraft) or reviewed.version != expected_version:
                raise ValueError()
        except ValueError:
            ui.label(L("版本已變更或無法讀取，請返回重新核對。", "The version changed or is unavailable; return and review again."))
            return
        ui.label(L(f"根據草稿 v{reviewed.version} 修改；確認後重新排人，舊發布版本不變。",
                   f"Editing draft v{reviewed.version}. Confirmation regenerates assignments; old publications remain unchanged."))
        render_creation(workflow, reviewed=reviewed)


def _creation_seed_leaves(seed, *, copy_source=False):
    """New settings copies exclude old personal leave; revisions retain it."""
    if seed is None or copy_source:
        return ()
    return seed.custom.unavailability if seed.custom is not None else seed.leaves


def _generation_intent(state, signature, prefix):
    """Keep an uncertain submission attached to its original idempotency key."""
    previous = state["intent"]
    if previous is not None and previous[0] == signature:
        return previous
    if state["dispatched"]:
        from nicegui_app.services.creation_field_error import CreationFieldError
        raise CreationFieldError("form", "unresolved", "Reconcile the previous generation before changing its settings.")
    return signature, f"{prefix}:{uuid4().hex}"


def _date_choice_groups(values):
    """Year headings provide context without repeating it on every date button."""
    groups = {}
    for value in sorted(values):
        day = date.fromisoformat(value)
        full = date_range_text(day, day)
        short = full.removeprefix(f'{day.year}年').removesuffix(f' {day.year}')
        groups.setdefault(day.year, []).append((value, short, full))
    return tuple(groups.items())


def _render_configuration_summary(args, schedule, exceptions, calendar=ActivityCalendarReview()):
    from roster_policy.configurable import SeatState

    dates = args[3]
    open_rows = [row for row in schedule.rows if any(seat.state is SeatState.REQUIRED for seat in row.seats)]
    post_count = len({row.business for row in open_rows})
    slot_count = sum(seat.state is SeatState.REQUIRED for row in open_rows for seat in row.seats)
    ui.label(L(f"{len(dates)} 個當值日期 · {post_count} 個開放崗位",
               f"{len(dates)} duty dates · {post_count} open posts")).classes("font-semibold")
    ui.label(L(f"所選日期合計須安排 {slot_count} 人次。全天停開的日期仍會顯示。",
               f"{slot_count} duties to fill across the selected dates. Dates closed all day are still shown."))
    ui.label(date_selection_text(dates)).classes("w-full").style('white-space: pre-line')
    if calendar.versions or calendar.events:
        from nicegui_app.ui.dated_rosters import _event_summary
        versions = ' · '.join(f'{year}/{year+1} v{version}' for year, version in calendar.versions if version)
        title = L('校務日程', 'School calendar') + (f' · {versions}' if versions else '')
        ui.label(title).classes('font-medium')
        summary = _event_summary(calendar.events, dates, schedule=schedule, activity=True)
        ui.label(summary or L('所選日期沒有校務日程。', 'No calendar events on the selected dates.')).classes(
            'w-full whitespace-pre-line break-words').props('data-testid=cp-reviewed-calendar')
    for post in schedule.policy.businesses:
        rows = [row for row in open_rows if row.business == post.business]
        state = (L("已停用", "Disabled") if not post.enabled else L("所選日期沒有開放當值", "No duties on the selected dates")
                 if not rows else L("有開放當值", "Open on selected dates"))
        label = business_label(post.business, post.display_name, post.display_name_zh)
        ui.label(L(
            f"{label} · {post.room or '無需房間'} · {state}（所需人數 {post.capacity}）",
            f"{label} · {post.room or 'No room required'} · {state} ({post.capacity} prefects required)"))
        for index, name, location in post.seat_display:
            detail = " · ".join(value for value in (name, location) if value)
            ui.label(L(f"第 {index} 項 · {detail}", f"Duty {index} · {detail}")).classes("text-sm")
        windows = L(f"服務 {post.times.service.start}–{post.times.service.end} · 開放 {post.times.opening.start}–{post.times.opening.end}",
                    f"Service {post.times.service.start}–{post.times.service.end} · Opening {post.times.opening.start}–{post.times.opening.end}")
        if post.open_weekdays is not None:
            names = (L("週一", "Mon"), L("週二", "Tue"), L("週三", "Wed"), L("週四", "Thu"), L("週五", "Fri"))
            weekdays = ", ".join(names[index] for index in post.open_weekdays) or L("沒有開放日", "No open weekdays")
            windows += " · " + weekdays
        ui.label(windows).classes("text-sm")
    ui.label(L(f"不可當值記錄 {len(args[4])} 項", f"Unavailability records: {len(args[4])}"))
    if exceptions.closed_dates:
        ui.label(L("全天停開", "Closed all day") + "\n" + date_selection_text(exceptions.closed_dates)).style('white-space: pre-line')
    if exceptions.unavailable:
        ui.label(L(f"已批准停開 {len(exceptions.unavailable)} 項當值", f"Approved closures: {len(exceptions.unavailable)}"))


def render_creation(workflow, *, reviewed=None, custom_profile=None, copy_source=None, template_settings=None,
                    source_label=None, on_change_source=None):
    old = reviewed.draft if reviewed else None
    seed = old or copy_source
    if template_settings is not None:
        from nicegui_app.services.custom_templates import template_form_seed
        if old or copy_source or custom_profile is None:
            raise ValueError("Templates only prefill a new Custom form.")
        seed = template_form_seed(template_settings)
    custom = custom_profile is not None or (seed is not None and seed.custom is not None)
    from roster_policy.configurable import WeeklyPolicy, default_weekly_policy
    baseline = seed.policy_ref.policy if seed else (default_weekly_policy() if custom_profile == "weekly" else None)
    if old is None and copy_source is not None and custom:
        from roster_core.custom_template import portable_custom_policy
        baseline = portable_custom_policy(baseline)
    from roster_policy import AssistAssignmentMode
    allocation = dict(assist_mode=getattr(seed, "assist_mode", AssistAssignmentMode.LEGACY_FIXED_WEEKDAY),
                      history_multiplier=getattr(seed, "history_multiplier", 1.0))
    businesses = baseline.businesses if baseline else (None, None, None)
    count = len(businesses)
    defaults = {"leave_date": "", "service_start": "08:55", "service_end": "12:00",
                **{f"room_{i}": "" for i in range(1, count + 1)}, **{f"capacity_{i}": "2" for i in range(1, count + 1)}}
    if baseline:
        for i, business in enumerate(businesses, 1):
            defaults.update({f"room_{i}": business.room or "", f"capacity_{i}": str(business.capacity)})
        defaults.update(service_start=businesses[0].times.service.start, service_end=businesses[0].times.service.end)
    from nicegui_app.services.custom_form import custom_rule_defaults
    defaults.update(custom_rule_defaults(baseline))
    initial_defaults = dict(defaults)
    saved_date_dependencies = {day.isoformat(): reasons for day, reasons in draft_date_dependencies(old).items()} if old else {}
    # Reusing settings creates a new roster: old people/date unavailability is
    # not a setting. Editing the existing draft must retain its reviewed leave.
    seed_leaves = _creation_seed_leaves(seed, copy_source=copy_source is not None)
    state = {"dates": {day.isoformat() for day in seed.schedule.dates} if seed else set(),
             "leaves": {(person, day.isoformat()) for person, day in seed_leaves},
             "closed": {day.isoformat() for day in seed.exceptions.closed_dates} if custom and seed else set(),
             "busy": False, "intent": None, "done": False, "dispatched": False,
             "reviewed": None, "invalid_target": None}
    original_dates, original_leaves, original_closed = (set(state[key]) for key in ("dates", "leaves", "closed"))
    existing_calendar = bool(old and (old.operational_events or old.operational_calendar_versions))
    original_calendar_mode = 'saved' if existing_calendar else 'own'
    initial_values = {}
    review_host, generate_control = [None], [None]
    with ui.column().classes("w-full gap-3").props("data-testid=cp-form") as root:
        ui.label(L("完成設定並核對摘要後，才會生成草稿；目前填寫不會發布。",
            "Complete the settings and review the summary before creating a draft. Filling this form does not publish.")).classes("text-sm")
        if source_label:
            ui.label(source_label).classes("font-semibold").props("data-testid=cp-source-summary")
        fields = {}
        def invalidate_review():
            if state["done"]:
                return
            state["reviewed"] = None
            if state["invalid_target"] is not None:
                ui.run_javascript(f"document.getElementById('c{root.id}')?.querySelectorAll('[data-creation-invalid]').forEach(node=>{{node.removeAttribute('aria-invalid');node.removeAttribute('data-creation-invalid');}})")
                state["invalid_target"] = None
            if review_host[0] is not None:
                review_host[0].clear()
            if generate_control[0] is not None:
                generate_control[0].disable()
        def field(key, label, value="", kind="text"):
            fields[key] = ui.input(label, value=value).props(f"type={kind} data-cp-field={key} data-testid=cp-{key}").classes("w-full")
            initial_values.setdefault(key, str(value))
            fields[key].on_value_change(lambda _event: invalidate_review())
            return fields[key]
        def has_form_edits(current):
            return (current != {**initial_defaults, **initial_values}
                or state['dates'] != original_dates or state['leaves'] != original_leaves
                or state['closed'] != original_closed or calendar_mode.value != original_calendar_mode)
        async def permit_page_leave():
            def blocked():
                return root.is_deleted or state['busy'] or (state['dispatched'] and not state['done'])
            if blocked():
                if not root.is_deleted:
                    status.set_text(L('生成仍在處理或結果未明；請先在本頁核對原結果，再切換工作。',
                        'Generation is in flight or unresolved. Reconcile its original result on this page before changing tasks.'))
                return False
            # A confirmed generation has consumed these settings. Opening its
            # draft must not ask to discard an operation already committed.
            if state['done']:
                return True
            try:
                current = await snapshot()
            except (ValueError, TypeError, TimeoutError):
                status.set_text(L('未能核對目前設定；原輸入保留，請先完成輸入。',
                    'Current settings could not be checked. Inputs remain; finish editing first.'))
                return False
            if blocked():
                return False
            if has_form_edits(current):
                from nicegui_app.ui.trial_navigation import confirm_page_discard
                accepted = await confirm_page_discard(L(
                    '此頁有尚未生成的設定。放棄這些修改並離開？取消會保留原內容。',
                    'Discard these unsubmitted settings and leave? Cancel keeps the current form.'))
                if accepted is not True:
                    return False
            return not blocked()
        from nicegui_app.ui.trial_navigation import register_page_leave_guard
        register_page_leave_guard(permit_page_leave)
        async def permit_source_change():
            if state["busy"] or state["done"] or state["dispatched"]:
                status.set_text(L("這份表已有進行中或已提交的生成操作；請先核對結果，不會替換設定來源。",
                    "This form has a running or submitted generation. Reconcile its result before replacing the settings source."))
                return False
            try:
                current = await snapshot()
            except (ValueError, TypeError, TimeoutError):
                status.set_text(L("請先完成輸入；目前設定保留。", "Finish the current input. Settings are retained."))
                return False
            if state["busy"] or state["done"] or state["dispatched"]:
                return False
            if has_form_edits(current):
                from nicegui_app.ui.trial_navigation import confirm_page_discard
                accepted = await confirm_page_discard(L(
                    "改用新來源會取代目前尚未生成的設定。要放棄這份表單的修改嗎？取消會完整保留目前內容。",
                    "Changing source replaces this unsubmitted form. Discard its edits? Cancel keeps the current form."))
                if not accepted:
                    return False
            return not (state["busy"] or state["done"] or state["dispatched"])
        if on_change_source is not None:
            def open_source():
                if not state["busy"] and not state["done"] and not state["dispatched"]:
                    on_change_source()
            ui.button(L("更改設定來源", "Change settings source"), on_click=open_source).props(
                "outline data-testid=cp-change-source")
        ui.label(L("1 日期與名稱", "1 Dates and name")).classes("text-lg font-semibold").props("role=heading aria-level=2")
        if custom:
            field("title", L("這份更表的名稱", "Roster name"), seed.custom.title if seed else "").props("maxlength=80")
            ui.label(L("沿用常規更表的開放星期及 Duty Supervisor 安排。", "Follows the regular roster’s open weekdays and Duty Supervisor settings.")
                if isinstance(baseline, WeeklyPolicy)
                else L("規則：CP Test Revision；以實際日期編排。", "Rules: CP Test Revision, scheduled on actual dates.")).classes("text-sm text-[var(--sy-muted)]")
        start_value = seed.custom.start if custom and seed else seed.start if seed else date.today()
        end_value = seed.custom.end if custom and seed else seed.end if seed else date.today()
        with ui.row().classes("w-full flex-wrap"):
            with ui.column().classes("grow basis-36 min-w-0"):
                field("start", L("期間開始", "Period start"), start_value.isoformat(), "date")
            with ui.column().classes("grow basis-36 min-w-0"):
                field("end", L("期間結束", "Period end"), end_value.isoformat(), "date")
        field("date", L("加入當值日期（可選週末）", "Add a duty date (weekends allowed)"), date.today().isoformat(), "date")
        dates_area = ui.row().classes("w-full flex-wrap")
        date_summary = ui.label().classes("text-sm").props("data-testid=cp-date-summary")
        status = ui.label().classes("sy-dated-receipt").props("role=status aria-live=polite tabindex=-1 data-testid=cp-status")

        async def snapshot():
            values = await ui.run_javascript(f"""(() => {{
              const root = document.getElementById('c{root.id}');
              if (!root || root.dataset.composing === 'true') return null;
              return Object.fromEntries([...root.querySelectorAll('[data-cp-field]')].map(node => {{
                const input = node.matches('input') ? node : node.querySelector('input');
                return [node.dataset.cpField, input.type === 'checkbox' ? String(input.checked) : input.value];
              }}));
            }})()""", timeout=5)
            if values is None:
                raise ValueError("Finish composition before continuing.")
            return {**defaults, **values}

        dependency_labels = {
            "locked": L("有鎖定的當值安排", "Locked assignments"),
            "closure": L("有全天停開設定", "Full-day closure"),
            "approval": L("有已批准停開或例外", "Approved closures or exceptions"),
            "leave": L("有請假或不可當值記錄", "Leave or unavailability"),
        }

        def date_reasons(value):
            reasons = set(saved_date_dependencies.get(value, ()))
            if value in state["closed"]:
                reasons.add("closure")
            if any(day == value for _, day in state["leaves"]):
                reasons.add("leave")
            return L("、", ", ").join(dependency_labels[key] for key in dependency_labels if key in reasons)

        def blocked_date_details(values):
            return " · ".join(f"{date_range_text(day, day)}（{reasons}）" for day in sorted(values) if (reasons := date_reasons(day)))

        def apply_dates(selected):
            if selected == state["dates"]:
                return
            blocked = blocked_date_details(state["dates"] - selected)
            if blocked:
                status.set_text(L("先處理下列日期的設定或記錄。原日期及草稿已保留。",
                                  "Resolve these settings or records first. The dates and draft are retained.") + " " + blocked)
                calendar.set_value(sorted(state["dates"]))
                return
            state["dates"] = selected
            calendar.set_value(sorted(selected))
            invalidate_review()
            show_dates()
            status.set_text("")

        def show_dates():
            dates_area.clear()
            with dates_area:
                for year, choices in _date_choice_groups(state['dates']):
                    ui.label(L(f'{year}年', str(year))).classes('w-full font-semibold')
                    for day, label, full in choices:
                        def remove(value=day):
                            if not state["busy"] and not state["done"]:
                                apply_dates(state["dates"] - {value})
                        reasons = date_reasons(day)
                        ui.button(label, icon="lock" if reasons else "close", on_click=remove).props(
                            f"outline aria-label=\"{L('核對保留原因', 'Review retention reason') if reasons else L('移除日期', 'Remove date')} {full}\"")
            date_summary.set_text(L(f"會顯示 {len(state['dates'])} 個實際日期（包括全天停開）。",
                f"{len(state['dates'])} actual dates will be displayed, including full-day closures."))
            show_closures()

        def calendar_changed(event):
            if state["busy"] or state["done"]:
                calendar.set_value(sorted(state["dates"]))
                return
            if event.value is not None and (type(event.value) is not list
                    or any(type(value) is not str for value in event.value)):
                status.set_text(L("日期選擇未能讀取；原有選擇保留。", "The calendar selection is unavailable. Previous selections remain."))
                calendar.set_value(sorted(state["dates"]))
                return
            apply_dates(set(event.value or ()))
        calendar = ui.date(sorted(state["dates"]), mask="YYYY-MM-DD", on_change=calendar_changed).props(
            'multiple data-testid=cp-calendar aria-label="' + L("選擇實際當值日期", "Choose actual duty dates") + '"').classes("w-full max-w-full")
        closures_body = None
        def show_closures():
            if closures_body is None:
                return
            closures_body.clear()
            with closures_body:
                if not state["dates"]:
                    ui.label(L("先加入當值日期。", "Add duty dates first."))
                for year, choices in _date_choice_groups(state['dates']):
                    ui.label(L(f'{year}年', str(year))).classes('w-full font-semibold')
                    for day, label, full in choices:
                        closed = day in state["closed"]
                        def toggle(value=day):
                            if state["busy"] or state["done"]:
                                return
                            if value in state["closed"]:
                                state["closed"].remove(value)
                            else:
                                state["closed"].add(value)
                            invalidate_review()
                            show_dates()
                        closed_label = L('全天停開', 'Closed all day') if closed else L('依崗位規則開放', 'Use post rules')
                        ui.button(f'{label} · {closed_label}', on_click=toggle).props(
                            f'outline aria-label="{attr(full + " · " + closed_label)}" aria-pressed={str(closed).lower()} data-testid=custom-closed-{day}')
        async def add_dates(mode):
            if state["busy"] or state["done"]:
                return
            try:
                values = await snapshot()
                if state["busy"] or state["done"] or root.is_deleted:
                    return
                start, end = (date.fromisoformat(values[key]) for key in ("start", "end"))
                if start > end:
                    raise ValueError()
                if mode == "one":
                    day = date.fromisoformat(values["date"])
                    if not start <= day <= end:
                        raise ValueError()
                    added = {day.isoformat()}
                else:
                    span = (end - start).days
                    if span > 365:
                        status.set_text(L("快速加入適用於最多 366 日的期間。可縮短期間或逐日選擇。",
                                          "Quick add supports periods of up to 366 days. Shorten the period or choose dates individually."))
                        return
                    period = (start + timedelta(days=offset) for offset in range(span + 1))
                    added = {day.isoformat() for day in period if mode == "all" or day.weekday() < 5}
                fresh = added - state["dates"]
                if not fresh:
                    status.set_text(L("這次沒有新日期可加入。", "There are no new dates to add."))
                    return
                apply_dates(state["dates"] | fresh)
                status.set_text(L(f"已加入 {len(fresh)} 個日期。", f"Dates added: {len(fresh)}."))
            except (ValueError, TypeError, TimeoutError):
                status.set_text(L("請核對開始及結束日期，並在期間內選日。", "Check the start and end dates and select dates inside that period."))

        async def add_one():
            await add_dates("one")

        async def add_weekdays():
            await add_dates("weekdays")

        async def add_period():
            await add_dates("all")

        with ui.row().classes("w-full flex-wrap"):
            ui.button(L("加入日期", "Add date"), on_click=add_one).props("outline data-testid=cp-add-date")
            ui.button(L("加入期間內星期一至五", "Add Monday to Friday within period"), on_click=add_weekdays).props("outline")
            ui.button(L("加入期間內全部日期", "Add all dates within period"), on_click=add_period).props("outline")
        show_dates()
        def profile_blocked():
            return root.is_deleted or state['busy'] or state['done'] or state['dispatched']

        async def profiles():
            if profile_blocked():
                return
            from nicegui_app.ui.creation_profiles import open_creation_profiles, creation_profile_values

            async def read_policy():
                if profile_blocked():
                    return None
                args, _exceptions, _schedule, _signature = await parsed_settings()
                return None if profile_blocked() else args[0].policy

            async def stage(policy):
                if profile_blocked():
                    return False
                current = await snapshot()
                if profile_blocked():
                    return False
                # Rebuild only post controls. Preserve dates, title, closures,
                # unavailability and the native values of local person choices.
                defaults.update(current)
                defaults.update(creation_profile_values(policy))
                rooms_body.clear()
                confirmed[0] = None
                mount_rooms()
                invalidate_review()
                status.set_text(L('崗位設定已載入；日期及人員例外保留，請重新核對後生成草稿。',
                    'Post settings loaded. Dates and personal exceptions remain; review before creating the draft.'))
                return True

            open_creation_profiles(baseline=baseline, snapshot=snapshot, read_policy=read_policy, stage=stage)

        with ui.element("section").classes("w-full gap-3").props("data-testid=cp-rooms") as rooms_panel:
            ui.label(L("2 崗位配置", "2 Post settings")).classes("text-lg font-semibold").props("role=heading aria-level=2")
            ui.button(L('匯入／匯出崗位設定', 'Import / export post settings'), on_click=profiles).props('outline data-testid=creation-profiles')
            rooms_body = ui.column().classes("w-full")
        confirmed = [None]
        def mount_rooms():
            if confirmed[0] is not None:
                return
            with rooms_body:
                with ui.row().classes("w-full flex-wrap"):
                    with ui.column().classes("grow basis-36 min-w-0"):
                        field("service_start", L("共同時段開始", "Common hours start"), defaults["service_start"], "time")
                    with ui.column().classes("grow basis-36 min-w-0"):
                        field("service_end", L("共同時段結束", "Common hours end"), defaults["service_end"], "time")
                from nicegui_app.ui.custom_rules import render_custom_rules
                render_custom_rules(baseline, businesses, defaults, field, workflow)
                confirmed[0] = ui.checkbox(L("已核對崗位、地點、所需人數及時段", "I reviewed the posts, locations, staffing and hours")).props("data-testid=cp-confirm-rooms")
                confirmed[0].on_value_change(lambda _event: invalidate_review())
        mount_rooms()
        ui.label(L("3 選填例外", "3 Optional exceptions")).classes("text-lg font-semibold").props("role=heading aria-level=2")
        if custom:
            with ui.expansion(L("全天停開（選填）", "Full-day closures (optional)")).classes("w-full").props("data-testid=custom-closures") as closures_panel:
                closures_host = ui.column().classes("w-full")
            def mount_closures(event):
                nonlocal closures_body
                if event.value and closures_body is None:
                    with closures_host:
                        ui.label(L("點按日期切換。停開日保留在表格中，但不安排人員或累計服務分鐘。", "Tap a date to toggle. Closed dates remain in the table without assignments or service minutes."))
                        closures_body = ui.column().classes("w-full")
                    show_closures()
            closures_panel.on_value_change(mount_closures)
        with ui.expansion(L("不可當值日期（選填）", "Unavailability (optional)")).classes("w-full").props("data-testid=cp-unavailability") as leave_panel:
            leave_body = ui.column().classes("w-full")
        leave_mounted = [False]
        async def mount_leaves(event):
            if not event.value or leave_mounted[0]:
                return
            leave_mounted[0] = True
            people = await _run(workflow.cp_people_choices)
            if people is _OPERATION_FAILED:
                leave_mounted[0] = False
                return
            if leave_body.is_deleted:
                return
            with leave_body:
                from nicegui_app.ui.person_labels import class_detail, person_options
                person = ui.select(person_options((item.person_id, item.name,
                    class_detail(item.class_name, item.form)) for item in people),
                    with_input=True, label=L("搜尋人員", "Search people")).classes("sy-choice-wrap w-full").props("data-testid=cp-leave-person", remove="hide-selected fill-input")
                field("leave_date", L("不可當值日期", "Unavailable date"), date.today().isoformat(), "date")
                entries = ui.column().classes("w-full")
                def show():
                    entries.clear()
                    with entries:
                        for pair in sorted(state["leaves"]):
                            def remove(value=pair):
                                if not state["busy"] and not state["done"]:
                                    state["leaves"].discard(value)
                                    invalidate_review()
                                    show()
                            name = person.options.get(pair[0], L("已停用人員（請移除記錄）", "Inactive person (remove record)"))
                            ui.button(f"{name} · {pair[1]}", icon="close", on_click=remove).props("flat")
                show()
                async def add():
                    if state["busy"] or state["done"]:
                        return
                    try:
                        values = await snapshot()
                        if state["busy"] or state["done"]:
                            return
                        if person.value not in person.options or values["leave_date"] not in state["dates"]:
                            raise ValueError()
                        state["leaves"].add((person.value, values["leave_date"]))
                        invalidate_review()
                        show()
                    except (ValueError, TypeError, TimeoutError):
                        status.set_text(L("請選人員及已加入的活動日期。", "Select a person and an already selected activity date."))
                ui.button(L("加入不可當值記錄", "Add unavailability"), on_click=add).props("outline data-testid=cp-add-leave")
        leave_panel.on_value_change(mount_leaves)

        async def parsed_settings(*, preview=False):
            from roster_core.activity_scenarios import compile_activity
            from roster_policy.configurable import ScheduleExceptions
            from nicegui_app.services.creation_field_error import CreationFieldError, form_date

            values = await snapshot()
            rules = {key: value for key, value in values.items() if key.startswith("rule_")}
            values = {key: value for key, value in values.items() if not key.startswith("rule_")}
            start, end = (form_date(values[key], key) for key in ("start", "end"))
            if start <= end:
                protected_outside = blocked_date_details(
                    day for day in state["dates"] if not start <= form_date(day, "dates") <= end)
                if protected_outside:
                    raise CreationFieldError("dates", "date_dependencies", protected_outside)
            options = dict(confirmed=preview or bool(confirmed[0] and confirmed[0].value), baseline=baseline, rules=rules)
            if custom:
                from nicegui_app.services.custom_form import custom_creation_values, custom_creation_exceptions
                args = custom_creation_values(values, state["dates"], state["leaves"], **options)
                exceptions = custom_creation_exceptions(state["dates"], state["closed"], previous=old.exceptions if old else None)
            else:
                args = cp_creation_values(values, state["dates"], state["leaves"], **options)
                exceptions = old.exceptions if old else ScheduleExceptions()
            mode = calendar_mode.value
            revisions = None
            if mode == 'latest':
                if state['dispatched'] and state['intent'] is not None:
                    binding = state['intent'][0][-1]
                else:
                    binding = await _run(lambda: workflow.activity_calendar_review(args[3]))
                if binding is _OPERATION_FAILED:
                    raise CreationFieldError('dates', 'calendar')
                revisions = binding.versions
            elif mode == 'saved':
                binding = frozen_activity_calendar(old, args[3])
            else:
                binding = ActivityCalendarReview()
                if existing_calendar:
                    revisions = ()
            schedule = compile_activity(*args[:4], exceptions, custom=args[5] if custom else None,
                                        operational_events=binding.events)
            return args, exceptions, schedule, binding, revisions, (args, exceptions, mode, binding)

        async def show_form_error(error):
            from nicegui_app.services.creation_field_error import CreationFieldError
            field_name = error.field if isinstance(error, CreationFieldError) else "form"
            code = error.code if isinstance(error, CreationFieldError) else "business"
            copy = {
                "snapshot": L("請完成輸入，並核對連線後再試。", "Finish input and check the connection."),
                "date": L("請輸入有效日期。", "Enter a valid date."),
                "period": L("期間結束不可早於開始；已選日期保留，請修正期間。", "The end precedes the start. Selected dates remain; correct the period."),
                "selected_dates": L("請選至少一個期間內的實際當值日期。已選日期未被刪除。", "Choose actual duty dates within the period. Existing selections are retained."),
                "room": L("請填寫這個房間，長度不可超過 80 字。", "Complete this room (maximum 80 characters)."),
                "capacity": L("請填寫有效的整數人數；仍會按原規則核對總人數。", "Enter a valid integer seat count. The existing total limit still applies."),
                "hours": L("請核對開始及結束時段，結束須晚於開始。", "Review the start and end times; the end must be later."),
                "eligibility": L("請核對當值資格；同一人不能同時加入及排除。原有選擇已保留。", "Review duty eligibility; a member cannot be both included and excluded. Selections are retained."),
                "workload_weight": L("每次當值分值須為 0.25 至 4，並以 0.25 遞增；留空可沿用預設。", "Duty points must be 0.25–4 in steps of 0.25; leave blank for the default."),
                "title": L("請填寫單行排表名稱，長度不可超過 80 字。", "Enter a single-line roster name (maximum 80 characters)."),
                "confirmation": L("請核對崗位、地點、所需人數及時段，然後勾選確認。", "Review the posts, locations, staffing and hours, then tick the checkbox."),
                "unavailability": L("不可當值記錄必須使用已選的當值日期；記錄及輸入已保留。", "Unavailability must use a selected duty date. Records and input are retained."),
                "closures": L("停開日期必須仍在已選當值日期內。", "A closed date must remain selected."),
                "calendar": L("未能讀取校務日曆。請核對日期後再試，已填設定保留。",
                              "The school calendar could not be read. Check the dates and try again. Your settings are retained."),
                "date_dependencies": L("下列日期在新期間之外，請先處理依賴或擴闊期間。原日期及草稿已保留。",
                                       "These dates fall outside the new period. Resolve dependencies or extend the period. The dates and draft are retained.") + " " + str(error),
                "unresolved": L("前次生成結果尚未確認；請先核對結果，不能用不同設定建立新命令。", "The previous generation is not confirmed. Reconcile it before submitting different settings."),
            }.get(code, L("設定未能通過原有規則核對；尚未生成，輸入已保留。", "The settings do not satisfy the existing rules. Nothing generated; input retained.") + "\n" + str(error))
            status.set_text(copy)
            target = fields.get(field_name)
            if field_name == "confirmed":
                target = confirmed[0]
            if field_name == "dates":
                target = calendar
            target = target or status
            state["invalid_target"] = target.id
            await ui.run_javascript(f"""(() => {{
              const node = document.getElementById('c{target.id}');
              if (!node) return;
              node.scrollIntoView({{block:'center'}});
              const input = node.matches('input,textarea,button,[tabindex]') ? node
                : node.querySelector('input,textarea,button,[tabindex]');
              if (input) {{input.setAttribute('aria-invalid','true'); input.dataset.creationInvalid='true'; input.setAttribute('aria-describedby','c{status.id}'); input.focus({{preventScroll:true}});}}
            }})()""")

        ui.label(L("4 核對並生成", "4 Review and create")).classes("text-lg font-semibold").props("role=heading aria-level=2")
        ui.label(L("先核對設定摘要。生成只建立草稿，不會發布或傳送。",
            "Review the summary first. Creating a draft does not publish or send it.")).classes("text-sm")
        calendar_options = {'own': L('使用本表停開設定', 'Use this roster’s closure settings'),
                            'latest': L('套用校務日曆', 'Apply the school calendar')}
        if existing_calendar:
            calendar_options = {'saved': L('保留草稿的校務日程', 'Keep this draft’s calendar events'), **calendar_options}
        calendar_mode = ui.select(calendar_options, label=L('校務日程', 'School calendar'), value=original_calendar_mode,
                                  on_change=lambda _: invalidate_review()).props('outlined data-testid=cp-calendar-mode').classes('w-full')
        review_host[0] = ui.column().classes("w-full gap-2").props("data-testid=cp-review-summary")
        async def review_settings():
            if state["busy"] or state["done"]:
                return
            try:
                args, exceptions, schedule, calendar, _, signature = await parsed_settings()
                if root.is_deleted:
                    return
                review_host[0].clear()
                with review_host[0]:
                    ui.label(source_label or L("自訂規則" if custom else "CP Test Revision", "Custom rules" if custom else "CP Test Revision")).classes("font-semibold")
                    if custom:
                        ui.label(L("名稱：", "Name: ") + args[5].title)
                    _render_configuration_summary(args, schedule, exceptions, calendar)
                state["reviewed"] = signature
                generate_button.enable()
                status.set_text(L("設定核對完成；您可明確生成草稿。修改設定後須重新核對。", "Settings reviewed. You may explicitly create the draft. Review again after changes."))
            except (ValueError, TypeError, TimeoutError) as error:
                invalidate_review()
                await show_form_error(error)
        ui.button(L("核對設定摘要", "Review settings summary"), on_click=review_settings).props("outline data-testid=cp-review-settings")

        async def compare_scenarios():
            if profile_blocked():
                return
            try:
                args, exceptions, _, calendar, _, _ = await parsed_settings(preview=True)
            except (ValueError, TypeError, TimeoutError) as error:
                await show_form_error(error)
                return
            if profile_blocked():
                return
            from nicegui_app.ui.activity_scenarios import activity_specs, open_activity_scenarios
            initial, proposed = activity_specs(args, exceptions, baseline=baseline,
                operational_events=calendar.events, operational_calendar_versions=calendar.versions, **allocation)
            await open_activity_scenarios(workflow, initial, proposed, run_action=_run,
                source_id=reviewed.schedule_id if reviewed else None,
                expected_version=reviewed.version if reviewed else None,
                default_rooms=baseline is None, return_focus_id=scenarios_button.id)
        scenarios_button = ui.button(L('比較排更方案', 'Compare scheduling scenarios'), icon='compare_arrows',
                  on_click=compare_scenarios).props('outline data-testid=cp-scenarios-open')

        async def generate():
            if state["busy"] or state["done"]:
                return
            state["busy"] = True
            generate_button.disable()
            try:
                args, exceptions, schedule, calendar, revisions, signature = await parsed_settings()
                if state["reviewed"] != signature:
                    invalidate_review()
                    status.set_text(L("設定已更改；請先重新核對摘要，尚未生成。", "Settings changed. Review the summary again; nothing generated."))
                    return
                state["intent"] = _generation_intent(state, signature, f"cp-{'revise' if old else 'create'}")
                if old:
                    with dialog(title=L("確認設定並重新排人？", "Confirm settings and regenerate?"),
                                description=L("未鎖定的當值會重新編排。若新設定與鎖定安排衝突，會保留原草稿。",
                                    "Unlocked seats are regenerated. Locked assignments are checked and kept, and conflicts block the update. Earlier publications are retained."),
                                presentation="alert", test_id="cp-settings-confirm") as confirmation:
                        ui.label(f"v{reviewed.version} → v{reviewed.version + 1}")
                        ui.label(L(f"須保留 {len(old.locks)} 項鎖定的當值安排。", f"Locked assignments to retain: {len(old.locks)}."))
                        before = {(row.business, row.seat_index): (display_business_name(row.business, row.business_name, custom_display=row.custom_display), row.room) for row in old.schedule.rows}
                        after = {(row.business, row.seat_index): (display_business_name(row.business, row.business_name, custom_display=row.custom_display), row.room) for row in schedule.rows}
                        for key in old.locks:
                            row_id = (key.business, key.seat_index)
                            if row_id not in after:
                                ui.label(L(f"{date_range_text(key.duty_date, key.duty_date)} · {before[row_id][0]} #{key.seat_index}：新設定沒有這項鎖定的當值。",
                                           f"{date_range_text(key.duty_date, key.duty_date)} · {before[row_id][0]} #{key.seat_index}: this locked seat is missing from the new settings."))
                            elif before[row_id] != after[row_id]:
                                prior_label = " · ".join(value for value in before[row_id] if value)
                                updated_label = " · ".join(value for value in after[row_id] if value)
                                ui.label(f"{date_range_text(key.duty_date, key.duty_date)} · #{key.seat_index} · {prior_label} → {updated_label}")
                        _render_configuration_summary(args, schedule, exceptions, calendar)
                        ui.button(L("確認更新並重新生成", "Confirm update and regenerate"), on_click=lambda: confirmation.submit(True)).props("data-testid=cp-settings-submit")
                        ui.button(L("取消", "Cancel"), on_click=lambda: confirmation.submit(False)).props("flat data-testid=cp-settings-cancel")
                    accepted = await confirmation
                    confirmation.delete()
                    if not accepted:
                        return
                root.props("inert")
                state["dispatched"] = True
                if custom:
                    options = dict(command_id=state["intent"][1], leaves=args[4],
                                   exceptions=exceptions, calendar_revisions=revisions, **allocation)
                    result = await _run(lambda: workflow.revise_custom_draft(reviewed.schedule_id, args[0], args[5],
                        expected_version=reviewed.version, **options) if old else workflow.create_custom_draft(args[0], args[5], **options),
                        progress="generate")
                else:
                    result = await _run(lambda: workflow.revise_cp_draft(reviewed.schedule_id, args[0].policy, *args[1:4],
                        leaves=args[4], rooms_confirmed=True, expected_version=reviewed.version,
                        exceptions=old.exceptions, command_id=state["intent"][1], calendar_revisions=revisions) if old else workflow.create_cp_draft(
                        *args[:4], leaves=args[4], rooms_confirmed=True, command_id=state["intent"][1], calendar_revisions=revisions),
                        progress="generate")
                if result is _OPERATION_FAILED:
                    status.set_text(L("未能確認生成；輸入已保留，相同選擇可重試。", "Generation not confirmed; inputs remain and unchanged choices can be retried."))
                else:
                    state["done"] = True
                    for control in fields.values():
                        control.disable()
                    calendar_mode.disable()
                    _receipt(status, result)
                    with root:
                        ui.button(L("核對草稿", "Review draft"), on_click=lambda: navigate_to(f"/rosters/{result.snapshot.schedule_id}")).props("data-testid=cp-open-draft")
            except (ValueError, TypeError, TimeoutError) as error:
                if state["done"]:
                    from nicegui_app.observability import record_operator_failure
                    reference = record_operator_failure(error, action="creation_committed_refresh")
                    status.set_text(L(f"草稿已生成，但畫面更新未完成；請勿重送。參考：{reference}",
                        f"The draft was created, but the display could not finish updating. Do not resend. Reference: {reference}"))
                elif state["dispatched"]:
                    status.set_text(L("未能確認生成結果；輸入及原命令保留，請先核對結果，不要改用新來源重送。",
                        "The generation result is not confirmed. Input and the original command remain; reconcile before changing source or resending."))
                else:
                    await show_form_error(error)
            finally:
                root.props(remove="inert")
                state["busy"] = False
                generate_button.set_enabled(not state["done"] and state["reviewed"] is not None)
        from nicegui_app.ui.roster_themes import roster_theme_select
        roster_theme_select()
        generate_button = ui.button(L("核對設定並重新生成", "Review settings and regenerate") if old else L("生成自訂草稿", "Generate custom draft") if custom else L("生成 CP 草稿", "Generate CP draft"), icon="calendar_month", on_click=generate).props("data-testid=cp-generate")
        generate_control[0] = generate_button
        generate_button.disable()
        # Native rule checkboxes and the confirmation remain owned by their
        # original controls; their changes invalidate only this UI review.
        root.on("change", lambda _event: invalidate_review())
        ui.run_javascript(f"""(() => {{ const root = document.getElementById('c{root.id}');
            root.addEventListener('compositionstart', () => root.dataset.composing = 'true');
            root.addEventListener('compositionend', () => root.dataset.composing = 'false');
        }})()""")
    return permit_source_change


def render_cp_regeneration(workflow, editor, receipt, refresh):
    def edit_settings():
        if editor.dirty or editor.saving or editor.recovery_pending:
            ui.notify(L("請先儲存草稿修改，並修復待處理的備份。", "Save pending edits and resolve backup recovery first."))
            return
        return navigate_to(f"/rosters?mode=cp&cp_edit={editor.snapshot.schedule_id}&cp_version={editor.snapshot.version}")
    ui.button(L("修改活動設定／不可當值日期", "Edit activity settings / unavailability"), on_click=edit_settings).props("outline data-testid=cp-edit-settings")
    ui.label(L("按原活動日期、房間及不可當值記錄重新排人；發布版本不變。", "Regenerate with the frozen dates, rooms and unavailability; publications stay unchanged."))
    def confirm():
        if editor.dirty or editor.saving or editor.recovery_pending:
            return
        reviewed = editor.snapshot
        with dialog(title=L("重新生成 CP？", "Regenerate CP?"), description=L("保留鎖定安排，其餘重新計算。鎖定衝突時停止，不覆寫原草稿。", "Keep locked assignments and regenerate the rest. Conflicting locks stop the operation without overwriting the draft."),
                    presentation="alert", test_id="cp-regenerate-confirm") as modal:
            command = f"cp-regenerate:{uuid4().hex}"
            async def submit():
                if editor.snapshot != reviewed or editor.dirty or editor.saving:
                    return
                editor.saving = True
                refresh()
                def settled(result):
                    editor.finish(None if result is _OPERATION_FAILED else result)
                    if receipt.is_deleted:
                        return
                    if result is not _OPERATION_FAILED:
                        _receipt(receipt, result)
                        if not modal.is_deleted:
                            modal.close()
                    refresh()
                await _run(lambda: workflow.regenerate_dated_draft(reviewed.schedule_id,
                    expected_version=reviewed.version, command_id=command), on_settled=settled, progress="generate")
            ui.button(L("確認重新生成", "Regenerate"), on_click=submit)
            ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat")
        modal.on("hide", modal.delete)
        modal.open()
    ui.button(L("重新生成 CP", "Regenerate CP"), on_click=confirm).props("outline data-testid=cp-regenerate")


def open_cp_download(workflow, publication):
    from nicegui_app.ui.cp_downloads import open_cp_download as open_download
    open_download(workflow, publication)
