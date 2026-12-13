"""A deadline-only global exception: an explicit expiry, no implied review or consent."""
from nicegui_app.ui.backup_presentation import backup_label
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from copy import deepcopy
from nicegui_app.ui.account_mutation import AccountMutation
from nicegui_app.ui.reviewed_mutation_receipts import deadline_receipt_matches
from nicegui import ui, run
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import surface, L
from nicegui_app.ui.date_display import history_time_text
from nicegui_app.ui.reference_details import reference_details
from .member_exchanges import status_label, duty_label


def _expiry_input(value):
    """Accept school wall time to the minute or second, plus the original explicit UTC syntax."""
    value = (value or "").strip()
    if value.endswith("Z"):
        return value  # The service validates a canonical UTC instant.
    pattern = "%Y-%m-%d %H:%M" if value.count(":") == 1 else "%Y-%m-%d %H:%M:%S"
    local = datetime.strptime(value, pattern).replace(tzinfo=timezone(timedelta(hours=8)))
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@ui.page("/members/security/deadlines")
async def system_deadlines():
    with surface(L("System Administrator · 期限例外", "System Administrator · Deadline exceptions")) as protected:
        ui.label(L("核對一筆期限延長", "Review one deadline extension")).classes("text-2xl font-semibold")
        if not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L("系統管理", "System administration"), "/members/security/manage").classes("min-h-11")
        try:
            service = get_member_portal().system_deadlines()
            data = await run.io_bound(service.page)
        except Exception:
            if protected.is_deleted:
                return
            ui.label(L("需要獨立授予的 System Administrator 權限。", "A separate System Administrator grant is required.")).props("role=alert data-testid=deadline-denied")
            return
        if protected.is_deleted:
            return
        year = data["scope"]["yearStart"]
        ui.label(L(f"導學風紀 · {year}–{year + 1} 學年", f"Study Prefects · {year}–{year + 1} school year"))
        ui.label(L("只延長已取得同意、仍有效提案的最後套用期限；不是 Head 批准、重新同意或發布。已失效提案不能復活。",
            "Extend only the final application deadline of an agreed, active request. This is not Head approval, renewed consent or publication. Invalidated requests cannot be revived."))
        state = {"page": 1, "items": data["items"], "review": None, "command": None, "busy": False, "generation": 0}
        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=deadline-status").style("overflow-wrap:anywhere")

        def terminal():
            state["generation"] += 1

        def page_controls():
            return (choice, until, reason, confirm, submit, review_button, previous, following, refresh,)

        def sync():
            if not mutation.alive():
                return
            locked = state["busy"] or mutation.busy or mutation.unresolved()
            for control in page_controls():
                if not control.is_deleted:
                    control.set_enabled(not locked)
            previous.set_enabled(not locked and state["page"] > 1)
            following.set_enabled(not locked and len(state["items"]) == 20)
            submit.set_enabled(bool(not locked and not mutation.blocked() and state["review"] and not state["review"]["blockers"] and confirm.value))

        mutation = AccountMutation(protected, status, test_id="deadline",
            concise=True, describe=lambda result: L("期限例外已提交；當值及核准階段未改動。", "Deadline exception committed; duties and approval stage unchanged.")+f" v{result['version']} · "+backup_label(result,L("備份已核對","Backup verified"),L("備份待修復","Backup repair pending")),
            describe_details=lambda result: L("指令編號 ", "Command ID ") + result["commandId"],
            validator=deadline_receipt_matches, on_terminal=terminal, on_idle=sync)

        def changed():
            if not mutation.alive() or mutation.busy or mutation.unresolved():
                return
            state.update(review=None, command=None)
            state["generation"] += 1
            confirm.set_value(False)
            submit.disable()
            impact.clear()
        def options(rows):
            from collections import Counter
            kinds = {"DIRECT": L("互調", "Swap"), "RECIPROCAL_COVER": L("代崗", "Cover"),
                     "RECIPROCAL_RETURN": L("補當值", "Return duty"),
                     "DRAFT_RECIPROCAL_RETURN": L("補當值草稿", "Draft return duty")}
            labels = {row["id"]: " · ".join((kinds.get(row["kind"], kinds["DIRECT"]),
                history_time_text(row["finalDeadline"], seconds=True), status_label(row["status"], row["kind"]))) for row in rows}
            counts = Counter(labels.values())
            return {key: f"{index}. {label}" if counts[label] > 1 else label
                    for index, (key, label) in enumerate(labels.items(), 1)}
        async def load(page):
            if not mutation.alive() or mutation.busy or mutation.unresolved() or state["busy"]:
                return
            try:
                result = await run.io_bound(lambda: service.page(page=page))
                if not mutation.alive():
                    return
                mutation.projection_loaded()
                state.update(items=result["items"], page=page)
                choice.set_options(options(result["items"]), value=None)
                changed()
                previous.set_enabled(page > 1)
                following.set_enabled(len(result["items"]) == 20)
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("未能載入；輸入保留。", "Could not load; input retained."))
        async def review():
            if not mutation.alive() or mutation.busy or mutation.unresolved() or state["busy"] or not choice.value:
                return
            changed()
            generation = state["generation"]
            selected = next(row for row in state["items"] if row["id"] == choice.value)
            try:
                selected_until = _expiry_input(until.value)
                result = await run.io_bound(lambda: service.preview(selected["id"], expected_version=selected["version"], until=selected_until))
                if not mutation.alive() or generation != state["generation"]:
                    return
                state.update(review=result, command="deadline:"+uuid4().hex)
                with impact:
                    with ui.column().classes("w-full gap-1").props("data-testid=deadline-impact"):
                        ui.label(L("原期限", "Current deadline") + " · " + history_time_text(result["previousDeadline"], seconds=True))
                        ui.label(L("新期限", "New deadline") + " · " + history_time_text(result["until"], seconds=True)).classes("font-semibold")
                    for item in result["proposal"]["before"]:
                        ui.label(duty_label(item)).style("overflow-wrap:anywhere")
                    ui.label(L("涉及人員", "People involved") + " · " + L("、", ", ").join(item["name"] for item in result["people"]))
                    reference_details((L("申請", "Request"), result["id"]),
                                      *((item["name"], item["id"]) for item in result["people"]))
                    ui.label(L("延長期限會記入申請歷程。現有安排及雙方同意維持原狀。", "The extension is recorded in the request history. Assignments and existing bilateral consent stay unchanged."))
                    ui.label(L("下一步負責人：", "Next responsible actor: ")+{
                        "team_head": L("Head 審核", "Head review"), "operator": L("操作者發布", "Operator publication"),
                        "request_party": L("申請雙方套用", "Request party applies")}[result["nextActor"]])
                    if result["blockers"]:
                        ui.label(L("政策要求重新提案及同意，不能以延長期限略過。", "The policy requires a new proposal and consent; an extension cannot bypass it.")).props("role=alert")
                mutation.note(L("期限影響已核對，尚未提交。", "Deadline impact reviewed, not committed."))
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("請核對日期、時間和申請狀態。新期限須晚於現在及原期限，已保留輸入。",
                    "Check the date, time and request status. Choose a deadline later than now and the current deadline. Your entries are retained."))
        async def apply():
            reviewed = state["review"]
            if not mutation.alive() or state["busy"] or mutation.blocked() or not reviewed or reviewed["blockers"] or not confirm.value:
                return
            captured = deepcopy(reviewed)
            command, selected_reason, generation = state["command"], reason.value or "", state["generation"]
            state["busy"] = True
            sync()
            async def presented(result):
                if not mutation.alive() or generation != state["generation"]:
                    return
                state.update(review=None, command=None)
                confirm.set_value(False)
                await ui.run_javascript("document.querySelector('[data-testid=deadline-status]')?.focus()")
            try:
                await mutation.submit(service.extend, (captured["id"],),
                    dict(expected_version=captured["version"], until=captured["until"], fingerprint=captured["fingerprint"],
                        confirmed=True, command_id=command, reason=selected_reason),
                    expected={"kind":"deadline", "review":captured}, after=presented, result_path=None)
            finally:
                state["busy"] = False
                sync()
        choice = ui.select(options(data["items"]), label=L("選擇已同意提案", "Choose an agreed request"), with_input=True,
            on_change=changed).classes("sy-choice-wrap w-full").props("data-testid=deadline-choice data-sy-browse-only", remove="hide-selected fill-input")
        with ui.row().classes("gap-2"):
            previous = ui.button(L("上一頁", "Previous"), on_click=lambda: load(state["page"]-1)).props("flat")
            previous.disable()
            following = ui.button(L("下一頁", "Next"), on_click=lambda: load(state["page"]+1)).props("flat")
            following.set_enabled(len(data["items"]) == 20)
            refresh = ui.button(L("重新載入", "Reload"), on_click=lambda: load(state["page"])).props("outline")
        until = ui.input(L("新期限", "New deadline"), placeholder="YYYY-MM-DD HH:MM",
            on_change=changed).classes("w-full").props("data-testid=deadline-until autocomplete=off")
        reason = ui.textarea(L("原因（選填）", "Reason (optional)"), on_change=changed).classes("w-full").props("maxlength=2000")
        impact = ui.column().classes("w-full gap-2")
        review_button = ui.button(L("核對期限影響", "Review deadline impact"), on_click=review).props("outline data-testid=deadline-review")
        confirm = ui.checkbox(L("我確認只延長這筆提案的期限，不代替同意或批准", "I confirm only this deadline extension, not consent or approval"),
            on_change=sync).props("data-testid=deadline-confirm")
        submit = ui.button(L("確認期限例外", "Confirm deadline exception"), on_click=apply).props("data-testid=deadline-submit")
        submit.disable()
