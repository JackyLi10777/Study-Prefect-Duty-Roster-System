"""Explicit synthetic delivery diagnostics under separate global authority."""
import logging
import re

from nicegui import ui, run
from nicegui.elements.mixins.text_element import TextElement
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import surface, L
from .member_availability import _history_time, _pager


@ui.page("/members/security/delivery")
async def delivery():
    with surface(L("通知傳送紀錄", "Notification delivery records")) as protected:
        ui.label(L("通知傳送紀錄", "Notification delivery records")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        if not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L("系統管理", "System administration"), "/members/security/manage").classes("min-h-11")
        try:
            service = get_member_portal().notification_delivery()
            initial = await run.io_bound(service.page)
        except PermissionError:
            if protected.is_deleted:
                return
            ui.label(L("需要目前有效的 System Administrator 權限。", "Current System Administrator authority is required.")).props("role=alert data-testid=delivery-denied")
            return
        except Exception:
            if not protected.is_deleted:
                ui.label(L("未能讀取傳送紀錄。", "Could not load delivery records.")).props("role=alert")
                ui.link(L("重新載入", "Retry"), "/members/security/delivery")
            return
        if protected.is_deleted:
            return
        state = {"busy": False, "page": initial["page"], "turn": 0, "historyTurn": 0,
                 "expanded": None, "denied": False}
        def alive():
            return not protected.is_deleted and not state["denied"]

        def deny():
            if alive():
                state["denied"] = True
                protected.clear()
                with protected:
                    ui.label(L("登入或系統管理權限已失效。", "Sign-in or system administrator access is no longer valid.")).props("role=alert data-testid=delivery-denied")
                    ui.link(L("重新登入", "Sign in again"), "/auth/member")

        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=delivery-status").style("overflow-wrap:anywhere")
        labels = {"pending":L("尚未嘗試", "No attempts yet"), "leased":L("正在嘗試／等待回覆", "Attempt leased / acknowledgement pending"),
            "retry":L("上次未獲接受", "Last attempt not accepted"), "accepted":L("已接受（並非送達）", "Accepted (not delivery)"),
            "unknown":L("結果不明，已停止重寄", "Result unknown; resend held"),
            "rejected":L("未接受，須核對設定或身份", "Rejected; configuration or identity review required")}

        blockers = {
            "smtp_result_review_required": L("伺服器可能已接受；自動及一般手動重試均已停止。", "The server may have accepted this message; automatic and ordinary manual retry are blocked."),
            "smtp_rejection_review_required": L("未接受；須先核對設定、身份及傳送紀錄。", "Not accepted; review configuration, identity and attempt evidence."),
            "smtp_configuration_required": L("SMTP 須以獨立設定及授權入口處理；本頁不會外送。", "SMTP requires its separate configured and authorized entrypoint; this page will not send it."),
            "no_authorized_verified_mailbox": L("沒有符合目前授權及驗證紀錄的電郵地址；不會使用其他聯絡電郵代替。", "No mailbox matches current authority and verification; contact addresses are not substituted."),
            "durably_excluded": L("已停止外送，無法重試。", "Dispatch has stopped. Retry is unavailable."),
            "historical_policy_review_required": L("歷史外送尚待核對；不會嘗試或重試。站內通知保留。", "Historical delivery policy needs review; attempts and retries are blocked. The in-app notice is retained."),
            "no_active_verified_account": L("未有可用的已驗證帳戶；通知保留，不會自動建立帳戶。", "No active verified account; notice retained without creating an account."),
        }

        outcomes = {"leased": L("已開始，尚未記錄結果", "Started; no result recorded yet"),
                    "lease_expired": L("嘗試租約已到期", "Attempt lease expired"),
                    "retry": L("此次未獲接受", "Not accepted on this attempt"),
                    "accepted": labels["accepted"], "rejected": L("此次被拒絕", "Attempt rejected"),
                    "unknown": labels["unknown"]}
        def clear_results():
            state["turn"] += 1
            state["historyTurn"] += 1
            state["expanded"] = None
            body.clear()

        def filters_changed():
            if not alive():
                return
            clear_results()
            state["page"] = 1
            exact = bool((command_filter.value or "").strip() or (recipient_filter.value or "").strip())
            advanced.set_text(L("按編號篩選（已填寫）", "Filter by ID (in use)") if exact else L("按編號篩選", "Filter by ID"))
            with body:
                ui.label(L("按「套用篩選」查看結果。", "Apply the filters to view results."))

        async def read_attempts(identity, page, box, expansion, list_turn, *, through_attempt=None):
            def history_open():
                return (alive() and list_turn == state["turn"] and state["expanded"] is expansion
                        and not box.is_deleted and expansion.value)
            if not history_open():
                return
            state["historyTurn"] += 1
            turn = state["historyTurn"]

            def current():
                return history_open() and turn == state["historyTurn"]
            box.clear()
            with box:
                ui.label(L("正在讀取嘗試歷程…", "Loading attempt history…"))
            try:
                history = await run.io_bound(lambda: service.attempts_page(
                    identity, page=page, through_attempt=through_attempt))
                if not current():
                    return
                if history["outboxId"] != identity:
                    raise ValueError("Attempt history belongs to another notification.")
            except PermissionError:
                deny()
                return
            except Exception:
                if current():
                    box.clear()
                    with box:
                        ui.label(L("未能讀取嘗試歷程。", "Could not load attempt history."))
                        ui.button(L("重新讀取歷程", "Reload history"), on_click=lambda: read_attempts(
                            identity, page, box, expansion, list_turn, through_attempt=through_attempt)).props("flat")
                return
            async def view_latest():
                if not current():
                    return
                await read_attempts(identity, 1, box, expansion, list_turn)
                if history_open():
                    box.run_method("focus")

            box.clear()
            with box:
                ui.button(L("查看最新嘗試", "View latest attempts"), on_click=view_latest).props("flat type=button")
                if history["latestAttempt"] > history["throughAttempt"]:
                    ui.label(L("有較新的嘗試。按「查看最新嘗試」更新這份歷程。",
                               "Newer attempts are available. Select View latest attempts to update this history."))
                if not history["items"]:
                    ui.label(L("這項通知尚無已記錄的傳送嘗試。", "No delivery attempts have been recorded for this notification."))
                    return
                for item in history["items"]:
                    with ui.column().classes("w-full gap-1 border-b py-2"):
                        ui.label(L(f"第 {item['attempt']} 次", f"Attempt {item['attempt']}") + " · " + outcomes[item["outcome"]]).classes("font-semibold")
                        ui.label(L("開始 ", "Started ") + _history_time(item["startedAt"]))
                        if item["finishedAt"]:
                            ui.label(L("結束 ", "Finished ") + _history_time(item["finishedAt"]))
                        if item["failureCode"]:
                            ui.label(L("失敗代碼 ", "Failure code ") + item["failureCode"]).style("overflow-wrap:anywhere")
                if history["pages"] > 1:
                    _pager(history, lambda p: read_attempts(identity, p, box, expansion, list_turn,
                        through_attempt=history["throughAttempt"]), prefix="delivery-attempts", alive=history_open)

        def toggle_history(event, identity, box, expansion, list_turn):
            if not alive() or list_turn != state["turn"]:
                return
            previous = state["expanded"]
            if not event.value:
                box.clear()
                if previous is expansion:
                    state["expanded"] = None
                    state["historyTurn"] += 1
                return
            state["expanded"] = expansion
            if previous is not None and previous is not expansion:
                previous.close()
            return read_attempts(identity, 1, box, expansion, list_turn)

        async def load(page=1, data=None):
            if not alive():
                return
            clear_results()
            turn = state["turn"]
            def current():
                return alive() and turn == state["turn"]
            selected_status = state_filter.value
            command = (command_filter.value or "").strip()
            with body:
                ui.label(L("正在讀取通知…", "Loading notifications…"))
            try:
                if data is None:
                    options = {}
                    if selected_status != "all":
                        options["status"] = selected_status
                    if command:
                        options["source_command"] = command
                    recipient = (recipient_filter.value or "").strip()
                    if recipient:
                        options["recipient_id"] = recipient
                    data = await run.io_bound(lambda: service.page(page=page, **options))
                if not current():
                    return
            except PermissionError:
                deny()
                return
            except Exception:
                if current():
                    body.clear()
                    with body:
                        ui.label(L("未能讀取這組篩選結果。", "Could not load these filtered results."))
                        ui.button(L("重新讀取清單", "Reload list"), on_click=lambda: load(page) if current() else None).props("flat")
                    return False
                return
            state["page"] = data["page"]
            body.clear()
            with body:
                if not data["items"]:
                    ui.label(L("沒有符合條件的通知。", "No notifications match these filters.") if command or recipient_filter.value or selected_status != "all"
                             else L("暫時沒有通知傳送紀錄。", "There are no delivery records yet.")).props("role=status")
                    return True
                if data["pages"] == 1:
                    _pager(data, load, prefix="delivery-list", alive=current)
                records = body
                in_app_only = all(row["blocker"] == "durably_excluded" and not row["attempts"] for row in data["items"])
                if any(row["status"] == "accepted" for row in data["items"]):
                    ui.label(L("「已接受」不代表收件人已收到、閱讀或同意。",
                               "Acceptance does not confirm receipt, reading or consent.")).classes("text-sm")
                if in_app_only:
                    count = len(data["items"])
                    ui.label(L(f"本頁 {count} 項只限站內，不會寄出電郵。",
                               f"All {count} notices on this page are in-app only. No emails will be sent."
                               if count > 1 else "This notice is in-app only. No email will be sent.")).props("role=status data-testid=delivery-in-app")
                    records = ui.element("details").classes("w-full")
                    with records:
                        TextElement(tag="summary", text=L("查看個別紀錄", "View individual records")).props("data-testid=delivery-open-records")
            with records:
                for index, row in enumerate(data["items"], start=1):
                    with ui.column().classes("w-full gap-1 border-b py-2").props("data-testid=delivery-item"):
                        label = labels[row["status"]]
                        if row["blocker"] == "durably_excluded":
                            label = (L("只限站內", "In-app only") if not row["attempts"]
                                     else label + L(" · 已停止外送", " · Further dispatch stopped"))
                        elif row["blocker"] == "historical_policy_review_required":
                            label += L(" · 待核對", " · Review required")
                        channel = L("模擬傳送", "Simulation") if row.get("channel", "synthetic") == "synthetic" else L("SMTP 渠道", "SMTP channel")
                        attempts = L(f"嘗試 {row['attempts']} 次", f"{row['attempts']} attempts")
                        if not in_app_only:
                            with ui.row().classes("items-baseline gap-2"):
                                ui.label(label).classes("font-semibold").props("data-testid=delivery-state")
                                ui.label(channel).classes("text-sm")
                                ui.label(attempts).classes("text-sm")
                            if row["blocker"] and row["blocker"] != "durably_excluded":
                                ui.label(blockers.get(row["blocker"], L("暫時無法傳送，請核對紀錄。", "Delivery is unavailable. Check the record.")))
                        number = (data["page"] - 1) * 20 + index
                        details = L(f"第 {number} 項通知詳情", f"Notice {number} details")
                        with ui.expansion(details).classes("w-full") as expansion:
                            if in_app_only:
                                ui.label(label).props("data-testid=delivery-state")
                                ui.label(channel + " · " + attempts)
                            if row["blocker"] == "durably_excluded":
                                ui.label(blockers["durably_excluded"])
                            ui.label(L("收件人識別碼 ", "Recipient ID ") + row["personId"]).style("overflow-wrap:anywhere")
                            # Legacy commands accept arbitrary text. The original receipt still
                            # supports exact lookup without echoing it into the page.
                            if re.fullmatch(r"(?:dated-(?:publish|correct|withdraw|republish):[0-9a-f]{32}|"
                                            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", row["eventId"]):
                                ui.label(L("來源指令 ", "Source command ") + row["eventId"]).style("overflow-wrap:anywhere")
                            else:
                                ui.label(L("如要核對來源，請以原收據的指令編號搜尋。", "To check the source, search with the command ID from the original receipt."))
                            ui.label(L("通知識別 ", "Notification ID ") + row["id"]).style("overflow-wrap:anywhere")
                            if row["status"] in ("pending", "retry") and not row["blocker"]:
                                ui.label(L("下次可嘗試時間 ", "Next eligible attempt ") + _history_time(row["nextAttemptAt"]))
                            box = ui.column().classes("w-full gap-2").props("aria-live=polite tabindex=-1")
                        expansion.on_value_change(lambda e, identity=row["id"], b=box, exp=expansion:
                            toggle_history(e, identity, b, exp, turn))
                        if row["status"] == "retry" and not row["blocker"]:
                            async def retry(item=row):
                                if state["busy"] or not current():
                                    return
                                state["busy"] = True
                                dispatch.disable()
                                try:
                                    result = await run.io_bound(lambda: service.retry(item["id"], expected_attempts=item["attempts"]))
                                    if (result["id"] != item["id"] or result["retryQueued"] is not True
                                            or result["businessOperationRepeated"] is not False):
                                        raise ValueError("The retry result does not confirm the selected notification.")
                                except PermissionError:
                                    deny()
                                except Exception:
                                    if alive():
                                        status.set_text(L("重試未確認。請重新載入目前嘗試紀錄。", "Retry unconfirmed. Reload the current attempt record."))
                                else:
                                    await show_delivery_result(L("已排入重試；業務操作沒有重做。",
                                        "Retry queued; business operation not repeated."), turn)
                                finally:
                                    state["busy"] = False
                                    if alive():
                                        dispatch.set_enabled(bool(confirm.value))
                            ui.button(L("重試此通知", "Retry this notification"), on_click=retry).props("outline data-testid=delivery-retry").classes("min-h-11")
            if data["pages"] > 1:
                with body:
                    _pager(data, load, prefix="delivery-list", alive=current)
            return True

        async def show_delivery_result(message, turn, *, focus=False):
            if not alive():
                return
            status.set_text(message)
            if turn != state["turn"]:
                return
            try:
                refreshed = await load(state["page"])
            except PermissionError:
                deny()
                return
            except Exception as error:
                logging.getLogger(__name__).warning("Delivery view refresh failed (%s)", type(error).__name__)
                refreshed = False
            if not alive():
                return
            if refreshed is False:
                status.set_text(message + " " + L("清單未能更新。請重新載入紀錄，毋須重做這項操作。",
                    "The list could not refresh. Reload the records without repeating this action."))
            if focus and refreshed is not None:
                status.run_method("focus", {"preventScroll": True})

        async def simulate():
            if not alive() or state["busy"] or not confirm.value:
                return
            state["busy"] = True
            dispatch.disable()
            confirm.disable()
            turn = state["turn"]
            try:
                result = await run.io_bound(service.dispatch)
                if result["adapter"] != "synthetic" or result["delivered"] is not False or result["businessOperationRepeated"] is not False:
                    raise ValueError("The result does not confirm a synthetic delivery attempt.")
                accepted = sum(item["status"] == "accepted" for item in result["items"])
            except PermissionError:
                deny()
            except Exception:
                if alive():
                    status.set_text(L("嘗試未確認；請重新載入紀錄。已提交的業務結果不受影響。",
                        "Attempt unconfirmed; reload records. Committed business results are unaffected."))
            else:
                await show_delivery_result(L(f"合成嘗試完成：{accepted} 項接受；沒有發送郵件或重做業務操作。",
                    f"Synthetic attempt completed: {accepted} accepted; no email sent or business operation repeated."), turn, focus=True)
            finally:
                state["busy"] = False
                if alive():
                    confirm.set_value(False)
                    confirm.enable()
                    dispatch.disable()

        with ui.row().classes("w-full items-center gap-3"):
            state_filter = ui.select({"all": L("全部狀態", "All states"), **labels}, value="all",
                                     label=L("傳送狀態", "Delivery state")).classes("grow min-w-0")
            ui.button(L("套用篩選", "Apply filters"), on_click=lambda: load()).props("outline data-testid=delivery-filter")
        with ui.element("details").classes("w-full"):
            advanced = TextElement(tag="summary", text=L("按編號篩選", "Filter by ID")).props("data-testid=delivery-filter-ids")
            with ui.row().classes("w-full flex-wrap gap-3 pt-3"):
                command_filter = ui.input(L("完整來源指令編號", "Exact source command ID")).props("maxlength=64").classes("grow min-w-0")
                recipient_filter = ui.input(L("完整收件人編號", "Exact recipient ID")).props("maxlength=64").classes("grow min-w-0")
        with ui.element("details").classes("w-full"):
            TextElement(tag="summary", text=L("模擬傳送（不寄出電郵）", "Simulate delivery without sending email")).props("data-testid=delivery-simulation")
            with ui.column().classes("w-full gap-2 pt-2"):
                ui.label(L("不發送真實郵件。從全部到期通知中模擬傳送最多 20 項，不限於篩選結果。",
                           "Simulate up to 20 due notices without sending email. The filters do not limit the simulation.")).props("data-testid=delivery-boundary")
                confirm = ui.checkbox(L("我已核對模擬範圍", "I have checked the scope of the simulation")).props("data-testid=delivery-confirm")
                dispatch = ui.button(L("模擬傳送最多 20 項", "Simulate up to 20 notices"), on_click=simulate).classes("min-h-11").props("data-testid=delivery-dispatch")
                dispatch.disable()
                confirm.on_value_change(lambda _:dispatch.set_enabled(bool(confirm.value) and not state["busy"]))
        with ui.row().classes("w-full items-center gap-2"):
            ui.label(L("傳送紀錄", "Records")).classes("font-semibold grow").props("role=heading aria-level=2")
            ui.button(L("重新載入", "Reload"), on_click=lambda:load(state["page"])).props("flat data-testid=delivery-refresh").classes("min-h-11")
        body = ui.column().classes("w-full gap-2").props("aria-live=polite")
        state_filter.on_value_change(lambda _: filters_changed())
        command_filter.on_value_change(lambda _: filters_changed())
        recipient_filter.on_value_change(lambda _: filters_changed())
        await load(data=initial)
