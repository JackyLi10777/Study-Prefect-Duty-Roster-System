"""Global waiver is visibly exceptional, never labelled as counterpart consent."""
from nicegui_app.ui.backup_presentation import backup_label
from uuid import uuid4
from nicegui import ui, run
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import surface, L
from nicegui_app.ui.waiver_attempt import WaiverAttempt, WaiverIntent
from .member_reciprocal import obligation_status
from .member_exchanges import duty_label
from nicegui_app.ui.date_display import date_range_text


@ui.page("/members/security/obligations")
async def system_obligations():
    with surface(L("System Administrator · 補當值豁免", "System Administrator · Obligation exceptions")) as protected:
        ui.label(L("補當值豁免審核", "Review an obligation exception")).classes("text-2xl font-semibold")
        if not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L("系統管理", "System administration"), "/members/security/manage").classes("min-h-11")
        try:
            service = get_member_portal().system_obligations()
            initial = await run.io_bound(service.page)
        except Exception:
            ui.label(L("需要獨立授予的 System Administrator 權限。", "A separate System Administrator grant is required.")).props("role=alert data-testid=global-waiver-denied")
            return
        year = initial["scope"]["yearStart"]
        ui.label(L(f"導學風紀 · {year}–{year + 1} 學年", f"Study Prefects · {year}–{year + 1} school year"))
        ui.label(L("這項行政豁免只結束一次補當值，不代表 Head 或對方同意。當值、出席及時數維持不變。",
            "This is a global administrative waiver, not Head approval or counterpart consent. It closes one repayment obligation without changing duties, attendance or minutes."))
        state = {"items": initial["items"], "page": 1, "review": None, "command": None, "busy": False,
                 "generation": 0, "attempts": {}, "impact_heading": None}
        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=global-waiver-status").style("overflow-wrap:anywhere")

        def deny():
            state["generation"] += 1
            state["attempts"].clear()
            state.update(items=[], review=None, command=None)
            protected.clear()
            with protected:
                ui.label(L("已失去此作用範圍的查閱權限。", "Access to this workspace is no longer available.")).props("role=alert")
                ui.link(L("返回系統管理", "Return to system administration"), "/members/security/manage")

        def changed():
            state.update(review=None, command=None, impact_heading=None)
            state["generation"] += 1
            confirm.set_value(False)
            submit.disable()
            impact.clear()

        def options(rows):
            return {row["id"]: f"{date_range_text(row['coverDate'], row['coverDate'])} · "
                    f"{row['applicant']['name']} → {row['recipient']['name']} · {obligation_status(row['status'])}"
                    for row in rows}

        async def load(page):
            if state["busy"]:
                return
            try:
                data = await run.io_bound(lambda: service.page(page=page))
                state.update(items=data["items"], page=page)
                choice.set_options(options(data["items"]), value=None)
                changed()
                previous.set_enabled(page > 1)
                following.set_enabled(len(data["items"]) == 20)
            except PermissionError:
                deny()
            except Exception:
                status.set_text(L("未能載入，輸入保留。", "Could not load; input retained."))

        async def review():
            if state["busy"] or not choice.value:
                return
            selected = next(row for row in state["items"] if row["id"] == choice.value)
            changed()
            generation = state["generation"]
            try:
                result = await run.io_bound(lambda: service.preview(selected["id"], expected_version=selected["version"]))
                if generation != state["generation"]:
                    return
                state.update(review=result, command="global-waiver:"+uuid4().hex)
                impact.clear()
                with impact:
                    state["impact_heading"] = ui.label().classes("font-semibold").props("data-testid=global-waiver-impact-heading")
                    state["impact_heading"].set_visibility(False)
                    ui.label(obligation_status(result["state"]["status"]))
                    first = result["state"]["firstCover"]
                    ui.label(L("原代崗安排", "Original cover") + f" · v{first['version']}").classes("font-medium")
                    ui.label(duty_label(first["assignment"])).style("overflow-wrap:anywhere")
                    ui.label(L("確認後會記錄豁免及結束列出的待處理提案，正式更表維持原有安排。",
                               "Confirmation records the waiver and closes the listed pending proposals. Published duties stay as scheduled."))
                    ui.label(L("原申請人", "Original applicant") + " · " + selected["applicant"]["name"])
                    ui.label(L("原代崗人", "Original covering member") + " · " + selected["recipient"]["name"])
                    ui.label(L("一併終止待處理提案：", "Pending proposals to close: ")+str(len(result["pendingRequests"])))
                    if result["blockers"]:
                        ui.label(L("這次補當值已結束，毋須再次豁免。", "This obligation is closed and cannot be waived again.")).props("role=alert")
                status.set_text(L("影響已核對，尚未提交。", "Impact reviewed; not committed."))
            except PermissionError:
                deny()
            except Exception:
                status.set_text(L("內容或權限已變更，請重新載入再核對。", "State or authority changed; reload and review."))

        def can_submit():
            reviewed = state["review"]
            attempt = state["attempts"].get(state["command"])
            return bool(not state["busy"] and reviewed and not reviewed["blockers"] and confirm.value
                        and (attempt is None or attempt.outcome == "not_committed"))

        def render_recovery():
            recovery.clear()
            with recovery:
                for attempt in state["attempts"].values():
                    if attempt.outcome != "unknown":
                        continue
                    with ui.column().classes("w-full gap-2 border p-3").props("data-testid=global-waiver-unresolved"):
                        ui.label(L("原操作結果未確認", "Original outcome unconfirmed")).classes("font-semibold")
                        ui.label(attempt.intent.identity + " · " + attempt.intent.command_id).style("overflow-wrap:anywhere")
                        ui.label(L("原原因：", "Original reason: ") + (attempt.intent.reason or L("未填寫", "None provided")))
                        ui.label(L("這裡保留原操作，不會套用目前編輯的內容。重試可能完成原豁免或修復其備份；不會自動重試。",
                            "This retains the original action, not the currently edited proposal. Retrying may complete that waiver or repair its backup; retries are never automatic."))
                        consent = ui.checkbox(L("我確認重試上述原操作", "I confirm retrying the original action above"))
                        retry = ui.button(L("重試原豁免", "Retry original waiver"),
                            on_click=lambda a=attempt, c=consent: retry_original(a, c)).props("outline data-testid=global-waiver-retry")
                        retry.bind_enabled_from(consent, "value")

        async def retry_original(attempt, consent):
            if consent.value and attempt.outcome == "unknown":
                consent.set_value(False)
                await execute_attempt(attempt)

        async def execute_attempt(attempt):
            if state["busy"]:
                return
            state["busy"] = True
            controls = (choice, reason, confirm, submit, review_button, previous, following, refresh)
            for control in controls:
                control.disable()
            try:
                try:
                    result = await run.io_bound(lambda: attempt.intent.submit(service))
                except PermissionError:
                    deny()
                    return
                except Exception as error:
                    attempt.failed(error)
                else:
                    # Latch the business result before any rendering or focus work.
                    attempt.completed(result)
                if attempt.outcome == "committed":
                    result = attempt.receipt
                    for item in state["items"]:
                        if item["id"] == attempt.intent.identity:
                            item.update(status=result["status"], version=result["version"])
                    choice.set_options(options(state["items"]))
                    status.set_text(L("行政豁免已記錄，已發布當值維持原狀。", "Administrative waiver recorded. Published duties stay as scheduled.")+
                        f" v{result['version']} · "+(backup_label(result, L("備份已核對", "Backup verified"), L("備份待修復", "Backup repair pending"))))
                    if state["command"] == attempt.intent.command_id:
                        if state["impact_heading"] is not None:
                            state["impact_heading"].set_text(L("豁免前的影響預覽（歷史資料）", "Pre-waiver impact preview (historical)"))
                            state["impact_heading"].set_visibility(True)
                            with impact:
                                ui.label(L("以上待處理／未履行狀態屬豁免前的核對資料；目前結果以完成回執為準。",
                                    "The review above shows the earlier arrangement. The receipt shows the current decision.")).props("data-testid=global-waiver-historical")
                        state.update(review=None, command=None)
                        confirm.set_value(False)
                elif attempt.outcome == "not_committed":
                    status.set_text(L("操作已拒絕或完整回滾；本次指令沒有提交變更。輸入保留，請核對後再處理。",
                        "The action was rejected or fully rolled back; this command committed no change. Input retained; review before proceeding."))
                else:
                    status.set_text(L("操作結果未確認；原內容及指令編號保留。請核對目前狀態，或明確選擇重試原操作。",
                        "Outcome unconfirmed; original details and command identity retained. Review current state, or explicitly choose to retry the original action."))
                status.props("data-outcome=" + attempt.outcome)
                render_recovery()
            finally:
                state["busy"] = False
                if not submit.is_deleted:
                    for control in controls:
                        control.enable()
                    previous.set_enabled(state["page"] > 1)
                    following.set_enabled(len(state["items"]) == 20)
                    submit.set_enabled(can_submit())
            try:
                await ui.run_javascript("document.querySelector('[data-testid=global-waiver-status]')?.focus()")
            except Exception as error:
                import logging
                logging.getLogger(__name__).warning("Waiver receipt focus unavailable (%s); outcome preserved.", type(error).__name__)

        async def apply():
            if not can_submit():
                return
            reviewed = state["review"]
            attempt = state["attempts"].setdefault(state["command"], WaiverAttempt(WaiverIntent(
                reviewed["id"], reviewed["version"], reviewed["fingerprint"], state["command"], reason.value or "")))
            await execute_attempt(attempt)

        choice = ui.select(options(initial["items"]), label=L("選擇補當值安排", "Choose a return duty"), with_input=True, on_change=changed).classes("w-full sy-choice-wrap").props("data-testid=global-waiver-choice data-sy-browse-only", remove="hide-selected fill-input")
        with ui.row().classes("gap-2"):
            previous = ui.button(L("上一頁", "Previous"), on_click=lambda: load(state["page"]-1)).props("flat")
            previous.disable()
            following = ui.button(L("下一頁", "Next"), on_click=lambda: load(state["page"]+1)).props("flat")
            following.set_enabled(len(initial["items"]) == 20)
            refresh = ui.button(L("重新載入", "Reload"), on_click=lambda: load(state["page"])).props("outline")
        reason = ui.textarea(L("原因（選填）", "Reason (optional)"), on_change=changed).props("autogrow rows=2 maxlength=2000").classes("w-full")
        review_button = ui.button(L("核對影響", "Review impact"), on_click=review).props("outline data-testid=global-waiver-review")
        impact = ui.column().classes("w-full gap-2")
        confirm = ui.checkbox(L("我確認以管理員身分豁免這次補當值。此決定不代表對方同意。", "I am waiving this return duty as an administrator. This does not record consent from the other member."),
            on_change=lambda: submit.set_enabled(can_submit())).props("data-testid=global-waiver-confirm")
        submit = ui.button(L("確認行政豁免", "Confirm administrative waiver"), on_click=apply).props("data-testid=global-waiver-submit")
        submit.disable()
        recovery = ui.column().classes("w-full gap-3")
