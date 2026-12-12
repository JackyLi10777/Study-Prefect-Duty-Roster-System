"""Small date-bound member form; permanent settings remain a separate editor."""
from nicegui_app.ui.date_display import date_range_text
from roster_core.command_backup_policy import receipt_backup_valid
from datetime import date
from copy import deepcopy
from uuid import uuid4
from nicegui import run, ui

from nicegui_app.services.member_dated_availability import DAY_CODES
from nicegui_app.services.command_outcome import failure_outcome
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.member_availability_editor import days_label, render_affected
from nicegui_app.ui.member_availability_outcomes import availability_receipt_details


class DatedAvailabilityEditor:
    def __init__(self, portal, *, on_saved, owner=None):
        self.portal, self.on_saved = portal, on_saved
        self.owner = owner
        self.pending = None
        self.attempt = None
        self.settled_receipt = None
        self.busy = self.disposed = False
        self.client = ui.context.client
        self.client.on_delete(self.dispose)
        ui.label(L("只更改所選日期，恆常可當值日不變。請假須經 Head 批准；已發布的當值須另行協調。",
            "Only the selected dates change; recurring weekdays stay the same. Time off needs Head approval. Published duties require separate arrangements."))
        self.profile = ui.radio({"weekly": L("常規週表", "Regular roster"), "cp": "CP Test Revision"}, value="weekly").props("inline data-testid=dated-availability-profile")
        with ui.row().classes("w-full gap-2 flex-wrap"):
            self.start = ui.input(L("開始日期（包括當日）", "Start date (inclusive)")).props("type=date data-testid=dated-availability-start").classes("w-full sm:flex-1 min-w-0")
            self.end = ui.input(L("結束日期（包括當日）", "End date (inclusive)")).props("type=date data-testid=dated-availability-end").classes("w-full sm:flex-1 min-w-0")
        self.checks = {}
        with ui.row().classes("w-full gap-1 flex-wrap"):
            for day in DAY_CODES:
                self.checks[day] = ui.checkbox(days_label((day,))).classes("min-h-11").props(f"data-testid=dated-availability-{day}")
        self.kind = ui.radio({"add": L("新增可當值日", "Add available dates"), "remove": L("申請指定日期請假", "Request time off on selected dates")}, value=None).props("data-testid=dated-availability-kind")
        self.reason = ui.textarea(L("請假原因（必填）", "Reason for time off (required)")).props("autogrow maxlength=1000 data-testid=dated-availability-reason").classes("w-full")
        self.preview = ui.column().classes("w-full gap-1").props("data-testid=dated-availability-preview")
        self.feedback = ui.label().props("role=status aria-live=polite data-testid=dated-availability-receipt").style("overflow-wrap:anywhere")
        with ui.expansion(L("操作詳情", "Action details"), value=False).classes("w-full").props(
                "data-testid=dated-availability-receipt-details") as self.details:
            self.detail_text = ui.label().classes("whitespace-pre-wrap text-sm").style(
                "overflow-wrap:anywhere").props("data-testid=dated-availability-receipt-detail-text")
        self.details.set_visibility(False)
        self.review = ui.button(L("查看日期及變更預覽", "Review dates and changes"), on_click=self.inspect).classes("min-h-11").props("data-testid=dated-availability-review")
        self.confirm = ui.button(L("確認提交", "Confirm submission"), on_click=self.save).classes("min-h-11").props("data-testid=dated-availability-confirm")
        self.confirm.set_visibility(False)
        self.retry = ui.button(L("重試原操作", "Retry original action"), on_click=self.retry_original).classes("min-h-11").props("data-testid=dated-availability-retry")
        self.retry.set_visibility(False)
        for control in (self.profile, self.start, self.end, self.kind, self.reason, *self.checks.values()):
            control.on_value_change(self.invalidate)
        self.invalidate()

    def dispose(self):
        self.disposed = True

    def alive(self):
        return not self.disposed and not self.feedback.is_deleted and (self.owner is None or self.owner.alive())

    def deny(self):
        if self.owner is not None:
            self.owner.deny()
        else:
            self.dispose()

    def unresolved(self):
        return self.attempt is not None and self.attempt["state"] in {"in_flight", "unknown"}

    def invalidate(self, _=None):
        if not self.alive():
            return
        self.reason.set_visibility(self.kind.value == "remove" or bool(self.reason.value))
        if self.busy:
            return
        self.pending = None
        self.preview.clear()
        self.confirm.set_visibility(False)
        self.review.set_visibility(True)
        for day in DAY_CODES[5:]:
            self.checks[day].set_visibility(self.profile.value == "cp")

    def intent(self):
        if self.kind.value not in {"add", "remove"}:
            raise ValueError("Choose an action.")
        days = DAY_CODES if self.profile.value == "cp" else DAY_CODES[:5]
        return {"start": date.fromisoformat(self.start.value), "end": date.fromisoformat(self.end.value),
            "weekdays": tuple(day for day in days if self.checks[day].value), "allowed": self.kind.value == "add",
            "rule_profile": self.profile.value, "reason": self.reason.value or ""}

    async def inspect(self):
        if self.busy or not self.alive():
            return
        if self.unresolved():
            self.feedback.set_text(L("先重試原操作；目前輸入仍保留，尚未提交。", "Explicitly retry the original command first; current input is retained and not submitted."))
            return
        self.busy = True
        self.review.disable()
        try:
            intent = self.intent()
            if not intent["allowed"] and not intent["reason"].strip():
                raise ValueError("Reason required.")
            current = await run.io_bound(self.portal.my_availability)
            if not self.alive():
                return
            preview = await run.io_bound(lambda: self.portal.preview_dated_availability(**{k: v for k, v in intent.items() if k != "reason"}, expected_version=current["version"]))
            if not self.alive():
                return
            if self.intent() != intent:
                self.feedback.set_text(L("輸入已改變，請重新預覽。", "Input changed; review again."))
                return
            self.preview.clear()
            with self.preview:
                ui.label(L("恆常設定保持不變", "Recurring availability stays unchanged")).classes("font-medium")
                for item in preview["calendar"]:
                    before = L("可值", "Available") if item["before"] else L("不可值", "Unavailable")
                    after = L("可值", "Available") if item["after"] else L("不可值", "Unavailable")
                    ui.label(f"{date_range_text(item['date'], item['date'])} · {before} → {after}").style("overflow-wrap:anywhere")
                render_affected(preview["affected"])
            self.pending = (deepcopy(intent), current["version"], f"dated-availability:{uuid4().hex}", deepcopy(preview["scope"]))
            self.feedback.set_text(L("儲存後，所選日期可安排當值。", "After saving, you can be assigned duties on these dates.") if intent["allowed"] else
                L("提交後須等候 Head 批准，原有當值安排仍然有效。", "After submitting, wait for Head approval. Your existing duties remain in effect."))
            self.confirm.set_text(L("儲存新增可當值日", "Save additional available dates") if intent["allowed"] else
                L("提交請假申請", "Submit time-off request"))
            self.review.set_visibility(False)
            self.confirm.set_visibility(True)
            self.confirm.enable()
        except PermissionError:
            self.deny()
        except (ValueError, TypeError):
            if not self.alive():
                return
            self.feedback.set_text(L("請選擇日期、適用星期及操作；減少時須填寫原因。", "Choose valid dates, weekdays and an action; reductions need a reason."))
        except Exception:
            if not self.alive():
                return
            self.feedback.set_text(L("無法取得目前資料。輸入已保留，請重試。", "Current data unavailable. Input retained; retry."))
        finally:
            self.busy = False
            if self.alive():
                self.review.enable()

    async def save(self):
        if self.busy or not self.alive() or self.pending is None or self.unresolved():
            return
        intent, version, command, scope = self.pending
        if self.intent() != intent:
            self.invalidate()
            return
        self.attempt = {"intent": deepcopy(intent), "version": version, "command": command,
                        "scope": deepcopy(scope), "state": "unsubmitted", "receipt": None}
        self.pending = None
        await self.dispatch(self.attempt)

    async def retry_original(self):
        if self.attempt is not None and self.attempt["state"] == "unknown":
            await self.dispatch(self.attempt)

    @staticmethod
    def receipt_matches(result, attempt):
        allowed = attempt["intent"]["allowed"]
        return (type(result) is dict and result.get("commandId") == attempt["command"]
            and type(result.get("version")) is int and result["version"] == attempt["version"] + 1
            and result.get("scope") == attempt["scope"] and result.get("baselineUnchanged") is True
            and result.get("status") == ("saved" if allowed else "pending_head")
            and receipt_backup_valid(result)
            and type(result.get("replayed")) is bool
            and type(result.get("sequences")) is list
            and (result.get("requestId") is None if allowed else
                 isinstance(result.get("requestId"), str) and bool(result["requestId"]))
            and (bool(result["sequences"]) and all(type(item) is int and item > 0 for item in result["sequences"])
                 and len(set(result["sequences"])) == len(result["sequences"]) if allowed
                 else result["sequences"] == []))

    def refresh_receipt_details(self):
        if not self.alive() or self.details.is_deleted or self.detail_text.is_deleted:
            return
        try:
            show = (self.settled_receipt is not None and self.attempt is not None
                and self.attempt["state"] == "committed")
            self.detail_text.set_text(availability_receipt_details(self.settled_receipt) if show else "")
            self.details.set_visibility(show)
        except Exception:
            # Do not expose old details beside a newly settled outcome.
            try:
                self.details.set_visibility(False)
            except Exception:
                pass

    async def dispatch(self, attempt):
        if self.busy or not self.alive() or self.attempt is not attempt:
            return
        recovering = attempt["state"] == "unknown"
        self.busy = True
        attempt["state"] = "in_flight"
        self.confirm.disable()
        self.retry.set_visibility(False)
        self.refresh_receipt_details()
        denied = False
        try:
            # Only this block determines the command outcome. Presentation is separate.
            try:
                result = await run.io_bound(lambda: self.portal.save_dated_availability(
                    **deepcopy(attempt["intent"]), expected_version=attempt["version"], command_id=attempt["command"]))
                if not self.receipt_matches(result, attempt):
                    raise ValueError("Dated availability receipt does not match captured command")
                attempt["receipt"] = deepcopy(result)
                attempt["state"] = "committed"
            except Exception as error:
                denied = isinstance(error, PermissionError)
                proof = failure_outcome(error)
                if proof.receipt is not None and self.receipt_matches(proof.receipt, attempt):
                    attempt["receipt"] = deepcopy(proof.receipt)
                    attempt["state"] = "committed"
                else:
                    attempt["state"] = ("not_committed" if not recovering and
                        proof.evidence in {"not_started", "not_committed"} else "unknown")
            if attempt["state"] == "committed":
                # Keep every authority/backup field, not merely the rendered projection.
                self.settled_receipt = deepcopy(attempt["receipt"])
            if denied:
                self.deny()
            if not self.alive() or self.attempt is not attempt:
                return
            if attempt["state"] == "committed":
                result = attempt["receipt"]
                message = ((L("指定日期新增已儲存。", "Date-specific addition saved.") if result["status"] == "saved"
                    else L("請假申請已提交，等候 Head 批准；原有當值仍然有效。", "Submitted to Head for approval. Your existing duties remain in effect."))
                    + (L(" 備份尚未完成；請勿重複提交。", " Backup pending; do not submit again.")
                        if result["backupStatus"] == "pending" else ""))
                try:
                    self.feedback.set_text(message)
                    self.refresh_receipt_details()
                    self.confirm.set_visibility(False)
                    self.review.set_visibility(True)
                    await self.on_saved()
                except PermissionError:
                    self.deny()
                except Exception:
                    if self.alive():
                        self.feedback.set_text(message + L("；畫面未能更新，請重新讀取，勿重複提交。",
                            "; the view could not refresh. Reload; do not submit again."))
            elif attempt["state"] == "not_committed":
                self.feedback.set_text(L("已確認此次未儲存；輸入保留，請重新核對。", "This attempt did not commit. Input retained; review again."))
                self.confirm.set_visibility(False)
                self.review.set_visibility(True)
            else:
                self.feedback.set_text(L("原指令結果未明。明確重試只沿用原內容，可能完成提交或回傳收據。離開本頁不保證保留指令。",
                    "Original outcome unknown. Explicit retry keeps the original input and may commit or return its receipt. Recovery is not retained across navigation."))
                self.confirm.set_visibility(False)
                self.retry.set_visibility(True)
        finally:
            self.busy = False
            if attempt["state"] == "in_flight":
                attempt["state"] = "unknown"
            if self.alive():
                self.review.set_enabled(not self.unresolved())
                self.retry.set_visibility(attempt["state"] == "unknown")
