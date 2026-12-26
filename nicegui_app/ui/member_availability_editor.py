"""One domain-specific weekday editor for members and explicit Head maintenance.

Only selection, reviewed intent and recovery preview live here. Authority and
transactions remain in MemberPortal; conflict recovery stages, never saves.
"""
from nicegui_app.ui.date_display import date_range_text, weekday_selection_text as days_label
from uuid import uuid4

from nicegui import run, ui
from roster_core.member_availability import rebase_weekday_intent
from roster_policy import SchoolDay

from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.i18n import day_label
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_availability_outcomes import (
    availability_receipt_matches, availability_receipt_summary, availability_receipt_details,
)
from nicegui_app.ui.member_availability_coordination import CoordinationEditor, affected_duty_label


def restriction_label(record):
    rule = record["scope"]["restriction"]
    parts = []
    if rule.get("post"):
        parts.append(L(record.get("postLabelZh") or record["postLabel"], record["postLabel"]))
    if rule.get("start"):
        parts.append(f"{rule['start']}–{rule['end']}")
    return "\n".join(parts)


def render_dated_impact(preview, *, member=False):
    scope, calendar = preview["scope"], preview["calendar"]
    if scope.get("restriction"):
        if member:
            ui.label(restriction_label(preview)).classes("text-base font-semibold whitespace-pre-line")
            ui.label(f"{date_range_text(calendar[0]['date'], calendar[-1]['date'])} · {days_label(scope['weekdays'])}")
        if not preview["affected"]:
            ui.label(L("其他時段及崗位不受影響。", "Other times and duties are unaffected."))
    else:
        def dates(items):
            for item in items:
                before = L("可當值", "Available") if item["before"] else L("不可當值", "Unavailable")
                after = L("可當值", "Available") if item["after"] else L("不可當值", "Unavailable")
                if before == after:
                    change = L(f"維持{after}", f"Unchanged · {after}")
                else:
                    change = f"{before} → {after}"
                if item.get("restrictionCount") and preview.get("allowed"):
                    count = item["restrictionCount"]
                    change += L(f"\n保留 {count} 項限制",
                        "\n1 restriction remains" if count == 1 else f"\n{count} restrictions remain")
                if windows := item.get("schoolActivities"):
                    change += "\n" + L("學校活動", "School activity") + " · " + ", ".join(windows)
                ui.label(f"{date_range_text(item['date'], item['date'])} · {change}").classes("whitespace-pre-line")
        dates(calendar[:5])
        if len(calendar) > 5:
            remaining = len(calendar) - 5
            with ui.expansion(L(f"查看其餘 {remaining} 日", f"Show {remaining} more dates")).classes("w-full"):
                dates(calendar[5:])
        if any(item.get("schoolActivities") for item in calendar):
            ui.label(L("活動時段如有更改，請聯絡 Head。", "Contact the Head if the activity changes."))
        if any(item.get("restrictionCount", 0) > len(item.get("schoolActivities", ())) for item in calendar):
            retained = L("已批准的個別時段或崗位限制仍然生效。", "Existing time and duty restrictions still apply.")
            if member and preview["allowed"]:
                retained = L("如要恢復個別時段或崗位，請到「申請及調整紀錄」按「解除這項限制」。",
                    "To restore a time or duty, choose Lift this restriction in Requests and adjustments.")
            ui.label(retained).classes("font-medium").props("data-testid=availability-restrictions-retained")
    if not preview.get("allowed"):
        render_affected(preview["affected"], passive=False)


def render_affected(rows, *, passive=True):
    if not rows:
        ui.label(L("沒有已發布的當值受影響。", "No published duties affected."))
    else:
        ui.label(L(f"涉及 {len(rows)} 項已發布的當值",
                   f"Published duties affected · {len(rows)}")).classes("font-medium")
        for row in rows:
            ui.label(affected_duty_label(row)).classes("whitespace-pre-line").style("overflow-wrap:anywhere")
    if passive:
        ui.label(L("此操作不會自行取消、移動或重新發布當值。", "This action does not cancel, move or republish duties."))


def member_weekday_action(added, removed):
    return (L("儲存並提交申請", "Save and submit") if added and removed else
            L("提交申請", "Request reduction") if removed else L("確認儲存", "Confirm and save"))


def render_member_weekday_review(result):
    if result["added"]:
        ui.label(L("新增可當值日：", "Available after saving: ") + days_label(result["added"]))
    if result["removals"]:
        ui.label(L("申請改為不可當值：", "Request to remove: ") + days_label(result["removals"]))
        ui.label(L("Head 批准前，原有的可當值日仍然有效。",
                   "These days stay available until the Head approves.")).classes("text-sm")
        if result["affected"]:
            render_affected(result["affected"])


class AvailabilityEditor:
    def __init__(self, portal, snapshot, *, protected, parent=None, person_id=None, refresh_history=None):
        self.portal, self.person_id, self.refresh_history = portal, person_id, refresh_history
        self.client = ui.context.client
        self.base, self.pending = snapshot, None
        self.head = person_id is not None
        self.prefix = "head-maintenance" if self.head else "availability"
        self.busy = self.disposed = False
        self.coordination = None
        self.coordinating = False
        self.head_preview = None
        self.selection_id = 0
        self.remote = None
        self.waiting = ()
        self.client.run_javascript('''
            if (!window.__syMemberAvailabilityGuard) {
              const guard = event => {
                if (window.__syMemberAvailabilityDirty) { event.preventDefault(); event.returnValue = ''; }
              };
              window.__syMemberAvailabilityGuard = guard;
              window.addEventListener('beforeunload', guard);
              window.addEventListener('pagehide', () => window.removeEventListener('beforeunload', guard), {once:true});
            }
            window.__syMemberAvailabilityDirty = false;
        ''')
        with ui.row().classes("w-full items-center justify-between gap-1 availability-summary"):
            self.effective = ui.label(L("目前生效：", "Currently effective: ") + days_label(snapshot["days"])).props(
                f"data-testid={self.prefix}-effective")
            self.edit_status = ui.label().classes("availability-edit-status").props(
                f"role=status aria-live=polite data-testid={self.prefix}-edit-status")
        if not self.head:
            self.waiting_label = ui.label().classes("availability-waiting").props("data-testid=availability-waiting")
        self.checks = {}
        with ui.column().classes("w-full gap-1 availability-weekdays").props(L("lang=zh-HK", "lang=en")):
            for day in SchoolDay:
                name = day_label(day.name)
                control = ui.checkbox(value=day.name in snapshot["days"]).classes("min-h-11").props(
                    f'aria-label="{attr(name)}" data-testid={self.prefix}-{day.name}')
                with control:
                    ui.label(name).classes("weekday-full")
                    ui.label(L("週" + name[-1], name[:3])).classes("weekday-short")
                self.checks[day.name] = control
        self.reason = ui.textarea(L("更改原因（選填）", "Reason for change (optional)") if self.head else
            L("申請原因（必填）", "Reason for reducing availability (required)")).classes("w-full").props(f"autogrow maxlength=1000 data-testid={self.prefix}-reason")
        self.preview = ui.column().classes("w-full gap-2").props(f"data-testid={self.prefix}-preview")
        self.keep = ui.checkbox(L("保留已發布的當值安排", "Keep published duties unchanged"), value=False).classes("min-h-11") if self.head else None
        self.coordinate_button = ui.button(L("逐項處理受影響當值", "Review affected duties individually"),
            on_click=self.start_coordination).props(f"outline data-testid={self.prefix}-coordinate").classes("min-h-11") if self.head else None
        if self.coordinate_button:
            self.coordinate_button.set_visibility(False)
            self.keep.set_visibility(False)
        self.coordination_holder = ui.column().classes("w-full gap-2") if self.head else None
        self.receipt = ui.label().props(f"role=status tabindex=-1 aria-live=polite data-testid={self.prefix}-receipt")
        self.mutation = MemberMutation(protected, self.receipt, parent=parent,
            describe=availability_receipt_summary, concise=True, describe_details=availability_receipt_details,
            validator=availability_receipt_matches,
            test_id=self.prefix, on_terminal=self.dispose, retry_backup=True)
        with ui.row().classes("w-full items-center gap-2 availability-actions") as self.actions:
            self.save_button = ui.button(L("確認儲存", "Confirm and save"), on_click=self.save).props(f"data-testid={self.prefix}-save")
            self.reconcile_button = ui.button(L("重新核對", "Check again"), on_click=self.retry_review).props(f"flat data-testid={self.prefix}-compare")
            self.reset_button = ui.button(L("還原變更", "Undo changes"), on_click=self.undo).props(f"flat data-testid={self.prefix}-undo")
            self.reconcile_button.set_visibility(False)
            self.reset_button.set_visibility(False)
            self.save_button.set_visibility(False)
            self.save_button.set_enabled(False)
        self.recovery = ui.column().classes("w-full gap-2").props(f"data-testid={self.prefix}-recovery")
        for control in self.checks.values():
            control.on_value_change(self.weekdays_changed)
        self.reason.on_value_change(self.reason_changed)
        if self.keep:
            self.keep.on_value_change(self.choose_keep)
        self.reason.set_visibility(False)

    def dispose(self):
        self.disposed = True
        if self.coordination is not None:
            self.coordination.dispose()
        if hasattr(self, "mutation"):
            self.mutation.dispose()

    def alive(self):
        return not self.disposed and self.mutation.alive()

    def choose_keep(self):
        if not self.alive() or self.busy or self.mutation.blocked():
            return
        if self.keep.value:
            self.show_result(False)
            self.coordinating = False
            self.coordination_holder.set_visibility(False)
            self.save_button.set_text(L("確認儲存可當值日", "Save available days"))
        self.update_dirty()

    def coordination_changed(self):
        if hasattr(self, "save_button") and self.alive() and not self.mutation.blocked() and self.coordinating:
            self.save_button.set_text(L("核對可當值日及更表變更", "Review availability and roster changes"))
            self.update_dirty()

    def bind_coordination(self):
        desired, _, version = self.pending[0]
        command_id = self.pending[1]
        return (lambda assignment: self.portal.head_availability_resolution_candidates(
                    self.person_id, desired, assignment, expected_version=version),
                lambda resolutions: self.portal.preview_head_availability_coordination(
                    self.person_id, desired, resolutions, expected_version=version, command_id=command_id))

    def start_coordination(self):
        if self.busy or not self.alive() or self.mutation.blocked() or not self.pending or not self.head_preview:
            return
        if self.pending[0] != (self.desired(), self.reason_text(), self.base["version"]):
            self.mutation.note(L("輸入已變更；請先重新核對星期和原因。", "Input changed; review weekdays and reason again first."))
            return
        self.keep.set_value(False)
        self.show_result(False)
        self.coordinating = True
        self.coordination_holder.set_visibility(True)
        if self.coordination is None:
            candidate_loader, preview_loader = self.bind_coordination()
            with self.coordination_holder:
                self.coordination = CoordinationEditor(self.portal, None, self.head_preview,
                    changed=self.coordination_changed, owner=self.mutation, candidate_loader=candidate_loader, preview_loader=preview_loader)
        self.coordination_changed()

    def reset_coordination(self):
        if self.coordination is not None:
            self.coordination.dispose()
        self.coordinating = False
        self.coordination = None
        self.head_preview = None
        if self.coordination_holder:
            self.coordination_holder.clear()
        if self.coordinate_button:
            self.coordinate_button.set_visibility(False)

    def pending_days(self, days):
        self.waiting = tuple(days)
        self.waiting_label.set_text(L("已申請改為不可當值（等候 Head 批准）：", "Pending Head approval to remove: ") + days_label(days) if days else "")
        self.show_result(self.remote is None and self.desired() == tuple(self.base["days"]))

    def show_result(self, unchanged):
        last = self.mutation.settled_receipt
        requested = set(last.get("pendingRemovals", ())) if last else set()
        visible = unchanged and bool(last) and last["version"] == self.base["version"] and requested.issubset(self.waiting)
        if not self.head:
            self.waiting_label.set_visibility(bool(self.waiting) and (not visible or requested != set(self.waiting)))
        if not self.mutation.blocked():
            self.receipt.set_visibility(visible)
            if self.mutation.details:
                self.mutation.details.set_visibility(visible)

    def weekdays_changed(self):
        if self.alive() and not self.busy and not self.mutation.blocked():
            self.stage_weekdays()

    def reason_changed(self):
        if not self.alive() or self.busy or self.mutation.blocked():
            return
        # A change of reason does not affect the weekday comparison. Keep a
        # coordinated roster review bound to exactly the proposal being approved.
        if self.pending:
            intent = (self.desired(), self.reason_text(), self.base["version"])
            if self.pending[0] != intent:
                self.pending = (intent, *self.pending[1:])
                if self.coordination:
                    self.coordination.invalidate()
        self.update_dirty()

    def stage_weekdays(self):
        """A weekday change invalidates the old review immediately, never a write."""
        self.selection_id += 1
        ticket = self.selection_id
        self.pending = None
        self.preview.clear()
        self.recovery.clear()
        self.reconcile_button.set_visibility(False)
        unchanged = self.desired() == tuple(self.base["days"]) and self.remote is None
        self.show_result(unchanged)
        if self.mutation.attempt and self.mutation.attempt["state"] == "not_committed":
            self.mutation.note("")
        if self.head:
            self.head_preview = None
            self.keep.set_value(False)
            self.keep.set_visibility(False)
            self.coordinate_button.set_visibility(False)
            self.coordination_holder.set_visibility(False)
            if self.coordination:
                self.coordination.invalidate()
        if unchanged:
            self.edit_status.set_text("")
        else:
            self.edit_status.set_text(L("尚未提交 · 正在核對…", "Not submitted · Checking…"))
            with self.actions:
                ui.timer(0.18, lambda: self.review_weekdays(ticket), once=True)
        self.update_dirty()

    async def review_weekdays(self, ticket):
        def fresh():
            return self.alive() and not self.busy and not self.mutation.blocked() and ticket == self.selection_id

        if not fresh():
            return
        desired, version = self.desired(), self.base["version"]
        try:
            if self.head:
                result = await run.io_bound(lambda: self.portal.preview_head_availability(
                    self.person_id, desired, expected_version=version))
            else:
                result = await run.io_bound(lambda: self.portal.preview_availability(desired, expected_version=version))
        except PermissionError:
            if self.alive():
                self.mutation.deny()
            return
        except WorkflowConflictError:
            if fresh():
                await self.compare()
            return
        except Exception as error:
            if fresh():
                self.edit_status.set_text(L("未能核對，請檢查固定當值日或聯絡 Head。", "Check your fixed duty day or contact the Head.")
                    if isinstance(error, ValueError) else L("未能核對，已保留你的修改。", "Could not check your changes. Your edits are here."))
                self.reconcile_button.set_visibility(True)
            return
        if not fresh() or (desired, version) != (self.desired(), self.base["version"]):
            return
        self.remote = None
        added, removed = result["added"], result["removals"]
        self.edit_status.set_text(L("尚未提交", "Not submitted") if removed and not self.head else L("尚未儲存", "Not yet saved"))
        self.preview.clear()
        with self.preview:
            if self.head:
                if added:
                    ui.label(L("新增可當值日：", "Available after saving: ") + days_label(added))
                if removed:
                    ui.label(L("改為不可當值：", "Removed after saving: ") + days_label(removed))
                ui.label(L("儲存後可當值：", "Available after saving: ") + days_label(result["after"]))
                render_affected(result["affected"], passive=False)
            else:
                render_member_weekday_review(result)
        intent = (desired, self.reason_text(), version)
        self.pending = (intent, f"{self.prefix}:{uuid4().hex}", result.get("fingerprint"), result)
        if self.head:
            self.head_preview = result
            affected = bool(result["affected"])
            self.coordinate_button.set_visibility(affected)
            self.keep.set_visibility(True)
            self.save_button.set_text(L("確認儲存可當值日", "Save available days"))
            if self.coordination:
                self.coordinating = self.coordinating and affected
                self.coordination.candidate_loader, self.coordination.preview_loader = self.bind_coordination()
                self.coordination.refresh(result)
                self.coordination_holder.set_visibility(self.coordinating)
        else:
            self.save_button.set_text(member_weekday_action(added, removed))
        self.update_dirty()

    async def retry_review(self):
        if self.busy or not self.alive() or self.mutation.unresolved():
            return
        if not self.mutation.blocked():
            self.stage_weekdays()
            return
        if self.mutation.pending_backup():
            return
        # A committed write with a failed refresh needs only its presentation.
        self.set_busy(True)
        try:
            await self.mutation.attempt["after"](self.mutation.settled_receipt)
            if self.alive():
                self.mutation.note("")
        except PermissionError:
            self.mutation.deny()
        except Exception:
            self.mutation.note(L("仍未能更新畫面，已提交的結果保留。", "Could not refresh. Your submission is saved."))
        finally:
            self.set_busy(False)

    def undo(self):
        if self.busy or not self.alive() or self.mutation.blocked():
            return
        self.busy = True
        try:
            self.reset_coordination()
            if self.coordination_holder:
                self.coordination_holder.clear()
            if self.remote is not None:
                self.base, self.remote = self.remote, None
            self.effective.set_text(L("目前生效：", "Currently effective: ") + days_label(self.base["days"]))
            for day, checkbox in self.checks.items():
                checkbox.set_value(day in self.base["days"])
            self.reason.set_value("")
        finally:
            self.busy = False
        self.stage_weekdays()
        self.client.run_javascript(f'document.querySelector(\'[data-testid="{self.prefix}-{next(iter(self.checks))}"]\')?.focus({{preventScroll:true}});')

    def update_dirty(self):
        if not self.alive() or self.busy:
            return
        days_changed = self.desired() != tuple(self.base["days"])
        reason = self.reason_text()
        self.reason.set_visibility(days_changed if self.head else bool(set(self.base["days"]) - set(self.desired())))
        dirty = days_changed or bool(self.coordination and self.coordination.dirty())
        self.client.run_javascript(f"window.__syMemberAvailabilityDirty = {'true' if dirty else 'false'};")
        blocked = self.mutation.blocked()
        self.reset_button.set_visibility((dirty or self.remote is not None) and not blocked)
        self.reset_button.set_enabled(not blocked)
        if blocked:
            self.edit_status.set_text("")
            self.preview.clear()
            self.receipt.set_visibility(True)
            self.reconcile_button.set_visibility(not self.mutation.unresolved() and not self.mutation.pending_backup())
        ready = bool(self.pending and (self.head or not self.pending[3]["removals"] or reason) and len(reason) <= 1000)
        if ready and self.coordinating:
            try:
                self.coordination.intent()
                ready = not any(row["loading"] for row in self.coordination.rows)
            except ValueError:
                ready = False
        self.save_button.set_visibility(bool(self.pending) and not blocked)
        self.save_button.set_enabled(ready and not blocked)

    async def focus_save(self):
        target = "save" if self.pending else "receipt"
        await self.client.run_javascript(f'document.querySelector(\'[data-testid="{self.prefix}-{target}"]\')?.focus({{preventScroll:true}});')

    def reason_text(self):
        # A temporary change back to available keeps the draft reason private.
        if not self.head and not set(self.base["days"]) - set(self.desired()):
            return ""
        return (self.reason.value or "").strip()

    def desired(self):
        return tuple(day for day, checkbox in self.checks.items() if checkbox.value)

    def set_busy(self, busy):
        self.busy = busy
        if not self.alive():
            return
        for element in (*self.checks.values(), self.reason, self.save_button, self.reconcile_button, self.keep, self.coordinate_button):
            if element is not None and not element.is_deleted:
                element.set_enabled(not busy and (not self.mutation.blocked() or element not in (self.save_button, self.coordinate_button)))
        self.reset_button.set_enabled(not busy)
        if self.coordination:
            self.coordination.set_busy(busy or self.mutation.blocked())
        if not busy:
            self.update_dirty()

    async def current(self):
        return await run.io_bound(lambda: self.portal.head_person_availability(self.person_id)) if self.head else await run.io_bound(self.portal.my_availability)

    async def compare(self):
        if self.busy or not self.alive() or self.mutation.unresolved():
            return
        self.set_busy(True)
        original, local = self.base, self.desired()
        try:
            latest = await self.current()
            if not self.alive():
                return
            if self.mutation.settled_receipt and latest["version"] < self.mutation.settled_receipt["version"]:
                raise ValueError("Availability projection predates the receipt")
            if latest.get("questionnaire", {}).get("managed"):
                self.edit_status.set_text(L("請改用問卷更新可當值日。", "Use the questionnaire to update availability."))
                self.recovery.clear()
                with self.recovery:
                    ui.link(L("前往問卷", "Open questionnaire"),
                        "/members/availability-collections/" + latest["questionnaire"]["collectionId"])
                return
            if latest["version"] == original["version"]:
                self.edit_status.set_text(L("未能套用，請核對更表後再試。", "Could not apply. Check the roster and try again."))
                self.reconcile_button.set_visibility(True)
                return
            self.remote = latest
            if self.refresh_history:
                self.pending_days(())
                await self.refresh_history()
                if not self.alive():
                    return
            self.reconcile_button.set_visibility(False)
            self.edit_status.set_text(L("尚未提交", "Not submitted"))
            self.effective.set_text(L("目前生效：", "Currently effective: ") + days_label(latest["days"]))
            merged = rebase_weekday_intent(original["days"], local, latest["days"])
            self.recovery.clear()
            if not self.head and local == tuple(latest["days"]) and not self.reason_text():
                self.base, self.remote = latest, None
                self.show_result(True)
                self.edit_status.set_text(L("已是最新設定", "Up to date"))
                return
            with self.recovery:
                ui.label(L("編輯期間，設定已有更新。", "Availability changed while you were editing.")).classes("font-semibold")
                ui.label(L("保留你的修改後：", "With your edits: ") + days_label(merged))
                async def adopt():
                    if self.busy or not self.alive() or self.mutation.unresolved():
                        return
                    if self.base != original or self.desired() != local:
                        await self.compare()
                        return
                    self.busy = True
                    try:
                        self.base, self.remote = latest, None
                        for day, checkbox in self.checks.items():
                            checkbox.set_value(day in merged)
                    finally:
                        self.busy = False
                    self.stage_weekdays()
                ui.button(L("保留修改，繼續編輯", "Keep my edits"), on_click=adopt).props(f"outline data-testid={self.prefix}-adopt")
        except PermissionError:
            self.mutation.deny()
        except Exception:
            self.edit_status.set_text(L("無法核對 · 尚未提交", "Could not check · Not submitted"))
            self.reconcile_button.set_visibility(True)
            self.receipt.set_visibility(True)
            self.mutation.note(L("未能載入最新資料，已保留你的修改。請檢查登入狀態及網絡連線後再試。", "Latest version unavailable. No input was replaced; check identity or connection and retry."))
        finally:
            self.set_busy(False)

    async def save(self):
        if self.busy or not self.alive() or self.mutation.blocked():
            return
        desired, reason = self.desired(), self.reason_text()
        intent = (desired, reason, self.base["version"])
        if not self.pending or self.pending[0] != intent:
            return
        if not self.head and self.pending[3]["removals"] and not reason:
            return
        self.receipt.set_visibility(True)
        self.set_busy(True)
        projection_presented = False
        try:
            if len(reason) > 1000:
                self.mutation.note(L("請填寫不超過 1000 字的原因。", "Enter a reason of at most 1000 characters."))
                return
            if self.head and not self.coordinating and not self.keep.value:
                self.receipt.set_text(
                    L("請選擇保留已發布的當值安排，或逐項處理受影響當值。", "Choose whether to keep published duties or review each affected duty.")
                    if self.pending[3]["affected"] else
                    L("請先勾選「保留已發布的當值安排」。", "Select “Keep published duties unchanged” first."))
                return
            resolutions, reviewed = None, self.pending[3]
            if self.coordinating:
                resolutions = self.coordination.intent()
                if self.coordination.reviewed is None:
                    await self.coordination.review()
                    if self.alive():
                        self.save_button.set_text(L("確認儲存及更新更表", "Save and update the roster"))
                    return
                reviewed = self.coordination.reviewed
            kwargs = dict(expected_version=intent[2], reason=reason, command_id=self.pending[1])
            if self.head:
                kwargs.update(published_action="COORDINATE" if self.coordinating else "KEEP_EXISTING",
                    preview_fingerprint=reviewed["fingerprint"], resolutions=resolutions)

            self.edit_status.set_text(L("正在提交…", "Submitting…"))

            async def presented(receipt):
                nonlocal projection_presented
                if self.mutation.pending_backup():
                    return
                latest = await self.current()
                if not self.alive():
                    return
                if latest["version"] < receipt["version"]:
                    raise ValueError("Availability projection predates the receipt")
                original_input = intent == (self.desired(), self.reason_text(), self.base["version"])
                self.base, self.pending = latest, None
                self.reset_coordination()
                self.effective.set_text(L("目前生效：", "Currently effective: ") + days_label(latest["days"]))
                if original_input:
                    self.reason.set_value("")
                    for day, checkbox in self.checks.items():
                        checkbox.set_value(day in latest["days"])
                if self.keep:
                    self.keep.set_value(False)
                    self.keep.set_visibility(False)
                self.preview.clear()
                self.recovery.clear()
                self.selection_id += 1
                self.edit_status.set_text("")
                if self.refresh_history:
                    await self.refresh_history(1)
                if self.alive():
                    self.mutation.projection_loaded()
                    projection_presented = True

            await self.mutation.submit(self.portal.save_head_availability if self.head else self.portal.save_availability,
                (self.person_id, desired) if self.head else (desired,), kwargs,
                expected={"kind": "maintenance" if self.head else "recurring", "review": reviewed},
                after=presented, after_retry=self.resume_after_save, result_path=None)
        except PermissionError:
            self.mutation.deny()
        except Exception:
            self.mutation.note(L("未能完成核對，已保留你的修改。請重新載入。", "Review unavailable; input retained. Read the latest state."))
        finally:
            self.set_busy(False)
        if self.alive() and self.mutation.attempt and self.mutation.attempt["state"] == "not_committed":
            self.pending = None
            self.preview.clear()
            self.update_dirty()
            await self.compare()
        if projection_presented:
            await self.resume_after_save()

    async def resume_after_save(self):
        if self.busy or self.mutation.blocked() or not self.alive():
            return
        try:
            if self.desired() != tuple(self.base["days"]):
                self.stage_weekdays()
            else:
                self.update_dirty()
            await self.focus_save()
        except Exception:
            if self.alive():
                self.mutation.note(L("畫面未能更新；已儲存的結果仍保留。", "The view could not update; the saved result is retained."))
