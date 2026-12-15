"""Small date-bound member form; permanent settings remain a separate editor."""
from roster_core.command_backup_policy import receipt_backup_valid
from datetime import date
from copy import deepcopy
from uuid import uuid4
from nicegui import run, ui

from nicegui_app.services.member_dated_availability import DAY_CODES, TimeOffPeriodError
from nicegui_app.services.command_outcome import failure_outcome
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.date_display import applicable_weekdays
from nicegui_app.ui.member_availability_editor import days_label, render_dated_impact
from nicegui_app.ui.member_availability_outcomes import availability_receipt_details


class DatedAvailabilityEditor:
    def __init__(self, portal, *, on_saved, post_options, owner=None):
        self.post_options = post_options
        self.portal, self.on_saved = portal, on_saved
        self.owner = owner
        self.pending = None
        self.attempt = None
        self.settled_receipt = None
        self.busy = self.disposed = False
        self.client = ui.context.client
        self.client.on_delete(self.dispose)
        self.kind = ui.radio({"remove": L("請假", "Request time off"), "add": L("新增可當值日", "Add available dates")},
            value=None).props("inline data-testid=dated-availability-kind").classes("sy-member-review-choice")
        self.profile = ui.radio({"weekly": L("常規週表", "Regular roster"), "cp": "CP Test Revision"},
            value="weekly").props("inline data-testid=dated-availability-profile").classes("sy-member-review-choice")
        with ui.row().classes("w-full gap-2 flex-wrap"):
            self.start = ui.input(L("日期", "Date")).props("type=date stack-label data-testid=dated-availability-start").classes("w-full sm:flex-1 min-w-0")
            self.end = ui.input(L("至（多日才填）", "Until (for multiple days)")).props("type=date stack-label clearable data-testid=dated-availability-end").classes("w-full sm:flex-1 min-w-0")
        self.checks = {}
        with ui.row().classes("w-full gap-1 flex-wrap") as self.weekdays:
            for day in DAY_CODES:
                self.checks[day] = ui.checkbox(days_label((day,))).classes("min-h-11").props(f"data-testid=dated-availability-{day}")
        with ui.column().classes("w-full gap-2") as self.limits:
            self.extent = ui.select({"day": L("整日", "Whole day"), "time": L("指定時段", "Specific time"),
                "post": L("指定崗位", "Specific duty"), "both": L("指定崗位及時段", "Specific duty and time")},
                value="day", label=L("請假範圍", "Time off")).classes("w-full").props("data-testid=dated-availability-extent")
            self.post = ui.select(self.titles(), label=L("崗位", "Duty")).classes("w-full").props("data-testid=dated-availability-post")
            with ui.row().classes("w-full gap-2") as self.times:
                self.begin = ui.input(L("開始時間", "From")).props("type=time stack-label data-testid=dated-availability-from").classes("flex-1 min-w-0")
                self.finish = ui.input(L("結束時間", "Until")).props("type=time stack-label data-testid=dated-availability-until").classes("flex-1 min-w-0")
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
        self.profile.on_value_change(self.change_profile)
        for control in (self.start, self.end, self.kind, self.reason, self.extent, self.post, self.begin,
                        self.finish, *self.checks.values()):
            control.on_value_change(self.invalidate)
        self.invalidate()

    def titles(self):
        return {key: L(value.get("postLabelZh") or value["postLabel"], value["postLabel"])
                for key, value in self.post_options[self.profile.value].items()}

    def change_profile(self):
        if self.alive():
            self.post.set_options(self.titles(), value=None)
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
        reducing = self.kind.value == "remove"
        self.reason.set_visibility(reducing or bool(self.reason.value))
        self.reason.set_enabled(reducing)
        self.reason.label = (L("請假原因（必填）", "Reason for time off (required)") if reducing
                             else L("原請假原因（不會提交）", "Previous reason (not submitted)"))
        self.limits.set_visibility(self.kind.value == "remove")
        self.post.set_visibility(self.extent.value in ("post", "both"))
        self.times.set_visibility(self.extent.value in ("time", "both"))
        offered = applicable_weekdays(self.start.value, self.end.value, self.profile.value)
        self.weekdays.set_visibility(bool(offered and self.end.value and self.end.value != self.start.value))
        for day, check in self.checks.items():
            check.set_visibility(day in offered)
        if self.busy:
            return
        self.pending = None
        self.preview.clear()
        self.confirm.set_visibility(False)
        self.review.set_visibility(True)
        if not self.unresolved():
            self.feedback.set_text("")

    def intent(self):
        if self.kind.value not in {"add", "remove"}:
            raise ValueError("Choose an action.")
        start = date.fromisoformat(self.start.value)
        end = date.fromisoformat(self.end.value) if self.end.value else start
        days = applicable_weekdays(start, end, self.profile.value)
        weekdays = days if start == end else tuple(day for day in days if self.checks[day].value)
        result = {"start": start, "end": end, "weekdays": weekdays, "allowed": self.kind.value == "add",
                  "rule_profile": self.profile.value, "reason": ""}
        if not result["allowed"]:
            result["reason"] = self.reason.value or ""
            rule = {}
            if self.extent.value in ("post", "both"):
                rule["post"] = self.post.value
            if self.extent.value in ("time", "both"):
                rule.update(start=self.begin.value, end=self.finish.value)
            if rule:
                result["restriction"] = rule
        return result

    def input_hint(self):
        if not self.kind.value:
            return L("請選擇請假或新增可當值日。", "Choose time off or add available dates.")
        if not self.start.value or self.end.value and self.end.value < self.start.value:
            return L("請核對開始及結束日期。", "Check the start and end dates.")
        if not applicable_weekdays(self.start.value, self.end.value, self.profile.value):
            return L("常規週表只適用於星期一至五。", "Regular rosters run Monday to Friday.")
        if self.kind.value == "remove":
            if self.extent.value in ("post", "both") and not self.post.value:
                return L("請選擇請假的崗位。", "Choose a duty.")
            if self.extent.value in ("time", "both") and (not self.begin.value or not self.finish.value or self.finish.value <= self.begin.value):
                return L("請填寫同一天的起止時間，結束時間須較後。", "Enter both times. The end must be later on the same day.")
            if not (self.reason.value or "").strip():
                return L("請填寫請假原因。", "Enter a reason for time off.")
        return L("請選擇日期範圍內適用的星期，最多 366 日。", "Choose weekdays in the selected date range, up to 366 days.")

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
                render_dated_impact(preview, member=True)
            self.pending = (deepcopy(intent), current["version"], f"dated-availability:{uuid4().hex}", deepcopy(preview["scope"]))
            self.feedback.set_text(L("只更改所選日期，恆常可當值日不變。", "Only the selected dates change. Recurring weekdays stay the same.") if intent["allowed"] else
                L("提交後須等候 Head 批准，原有當值安排仍然有效。", "After submitting, wait for Head approval. Your existing duties remain in effect."))
            self.confirm.set_text(L("儲存新增可當值日", "Save additional available dates") if intent["allowed"] else
                L("提交請假申請", "Submit time-off request"))
            self.review.set_visibility(False)
            self.confirm.set_visibility(True)
            self.confirm.enable()
        except PermissionError:
            self.deny()
        except TimeOffPeriodError:
            if self.alive():
                self.feedback.set_text(L("請選擇本學年的日期。跨學年的假期請分開申請。",
                                         "Choose dates in this school year. Request time off for each school year separately."))
        except (ValueError, TypeError):
            if not self.alive():
                return
            self.feedback.set_text(self.input_hint())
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
                    self.preview.clear()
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
