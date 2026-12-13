"""One domain-specific weekday editor for members and explicit Head maintenance.

Only selection, reviewed intent and recovery preview live here. Authority and
transactions remain in MemberPortal; conflict recovery stages, never saves.
"""
from nicegui_app.ui.date_display import date_range_text, weekday_selection_text as days_label
from uuid import uuid4
from copy import deepcopy

from nicegui import run, ui
from roster_core.member_availability import rebase_weekday_intent
from roster_policy import SchoolDay

from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.ui.i18n import day_label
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


class AvailabilityEditor:
    def __init__(self, portal, snapshot, *, protected, parent=None, person_id=None, on_saved=None):
        self.portal, self.person_id, self.on_saved = portal, person_id, on_saved
        self.client = ui.context.client
        self.base, self.pending = snapshot, None
        self.head = person_id is not None
        self.prefix = "head-maintenance" if self.head else "availability"
        self.busy = self.disposed = False
        self.coordination = None
        self.coordinating = False
        self.head_preview = None
        self.saved_reason = ""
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
        self.effective = ui.label(L("目前生效：", "Currently effective: ") + days_label(snapshot["days"])).props(f"data-testid={self.prefix}-effective")
        ui.label(L("選擇每週可當值日", "Select weekly availability")).classes("font-semibold")
        if not self.head:
            ui.label(L("少選日子不代表減少當值。新增星期儲存後生效；減少須經 Head 批准，等候期間原安排仍然有效。",
                "Choosing fewer days does not guarantee fewer duties. Added weekdays take effect when saved; reductions need Head approval. Existing duties remain in effect while you wait.")).classes("text-sm")
        with ui.column().classes("w-full gap-1 availability-weekdays"):
            self.checks = {day.name: ui.checkbox(day_label(day.name), value=day.name in snapshot["days"])
                .classes("min-h-11").props(f"data-testid={self.prefix}-{day.name}") for day in SchoolDay}
        self.reason = ui.textarea(L("更改原因（選填）", "Reason for change (optional)") if self.head else
            L("減少原因（減少時必填）", "Reason (required for reductions)")).classes("w-full").props(f"autogrow maxlength=1000 data-testid={self.prefix}-reason")
        self.preview = ui.column().classes("w-full gap-2").props(f"data-testid={self.prefix}-preview")
        self.keep = ui.checkbox(L("保留已發布的當值安排", "Keep published duties unchanged"), value=False).classes("min-h-11") if self.head else None
        self.coordinate_button = ui.button(L("逐項處理受影響當值", "Review affected duties individually"),
            on_click=self.start_coordination).props(f"outline data-testid={self.prefix}-coordinate").classes("min-h-11") if self.head else None
        if self.coordinate_button:
            self.coordinate_button.set_visibility(False)
        self.coordination_holder = ui.column().classes("w-full gap-2") if self.head else None
        self.receipt = ui.label().props(f"role=status aria-live=polite data-testid={self.prefix}-receipt")
        self.mutation = MemberMutation(protected, self.receipt, parent=parent,
            describe=availability_receipt_summary, concise=True, describe_details=availability_receipt_details,
            validator=availability_receipt_matches,
            test_id=self.prefix, on_terminal=self.dispose, retry_backup=True)
        self.save_button = ui.button(L("預覽變更", "Preview changes"), on_click=self.save).props(f"data-testid={self.prefix}-save")
        self.reconcile_button = ui.button(L("比較最新設定", "Compare latest settings"),
            on_click=self.compare).props(f"flat data-testid={self.prefix}-compare")
        self.recovery = ui.column().classes("w-full gap-2").props(f"data-testid={self.prefix}-recovery")
        for control in (*self.checks.values(), self.reason):
            control.on_value_change(lambda _: self.update_dirty())
        if self.keep:
            self.keep.on_value_change(self.choose_keep)
        self.reason.set_visibility(self.head or bool(self.reason.value))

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
        if self.pending[0] != (self.desired(), (self.reason.value or "").strip(), self.base["version"]):
            self.mutation.note(L("輸入已變更；請先重新核對星期和原因。", "Input changed; review weekdays and reason again first."))
            return
        self.keep.set_value(False)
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

    def update_dirty(self):
        if self.alive() and not self.busy:
            self.reason.set_visibility(self.head or bool(self.reason.value)
                or bool(set(self.base["days"]) - set(self.desired())))
            if self.pending and self.pending[0] != (self.desired(), (self.reason.value or "").strip(), self.base["version"]):
                self.pending = None
                self.head_preview = None
                self.preview.clear()
                if self.coordination:
                    self.coordination.invalidate()
                if self.coordinate_button:
                    self.coordinate_button.set_visibility(False)
                self.save_button.set_text(L("預覽變更", "Preview changes"))
            dirty = self.desired() != tuple(self.base["days"]) or (self.reason.value or "").strip() != self.saved_reason
            dirty = dirty or bool(self.coordination and self.coordination.dirty())
            self.client.run_javascript(f"window.__syMemberAvailabilityDirty = {'true' if dirty else 'false'};")
            complete = True
            if self.coordinating and self.coordination and self.pending and self.pending[0] == (
                    self.desired(), (self.reason.value or "").strip(), self.base["version"]):
                try:
                    self.coordination.intent()
                    complete = not any(row["loading"] for row in self.coordination.rows)
                except ValueError:
                    complete = False
            self.save_button.set_enabled(complete and not self.mutation.blocked())

    async def focus_save(self):
        await self.client.run_javascript(f"document.querySelector('[data-testid=\"{self.prefix}-save\"]')?.focus({{preventScroll:true}});")

    def desired(self):
        return tuple(day for day, checkbox in self.checks.items() if checkbox.value)

    def set_busy(self, busy):
        self.busy = busy
        if not self.alive():
            return
        for element in (*self.checks.values(), self.reason, self.save_button, self.reconcile_button, self.keep, self.coordinate_button):
            if element is not None and not element.is_deleted:
                element.set_enabled(not busy and (not self.mutation.blocked() or element not in (self.save_button, self.coordinate_button)))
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
            merged = rebase_weekday_intent(original["days"], local, latest["days"])
            self.recovery.clear()
            with self.recovery:
                ui.label(L("比較最新設定（尚未儲存）", "Compare latest settings (not yet saved)")).classes("font-semibold")
                ui.label(L("伺服器目前：", "Server now: ") + days_label(latest["days"]))
                ui.label(L("保留本頁變更後：", "With this page's changes: ") + days_label(merged))
                ui.label(L("只帶入本頁實際新增／減少，保留其他人在此之後的變更。", "Apply only this page's actual additions/removals; preserve other intervening changes."))
                async def adopt():
                    if self.busy or not self.alive() or self.mutation.unresolved():
                        return
                    if self.base != original or self.desired() != local:
                        await self.compare()
                        return
                    self.base, self.pending = latest, None
                    self.mutation.projection_loaded()
                    # Keep selected resolutions until the refreshed availability
                    # preview can rebind them; adopting is not a submission.
                    self.head_preview = None
                    if self.coordination:
                        self.coordination.invalidate()
                    if self.coordinate_button:
                        self.coordinate_button.set_visibility(False)
                    self.effective.set_text(L("目前生效：", "Currently effective: ") + days_label(latest["days"]))
                    for day, checkbox in self.checks.items():
                        checkbox.set_value(day in merged)
                    if self.keep is not None:
                        self.keep.set_value(False)
                    self.preview.clear()
                    self.save_button.set_text(L("預覽變更", "Preview changes"))
                    self.mutation.note(L("新版已核對；本頁變更及原因保留，尚未儲存。", "Latest version reviewed; your changes and reason are retained, not saved."))
                    self.update_dirty()
                    try:
                        await self.focus_save()
                    except Exception:
                        self.mutation.note(L("焦點未能更新；核對結果仍保留。", "Focus could not update; the reviewed result is retained."))
                    if self.alive():
                        self.recovery.clear()
                ui.button(L("採用核對結果，繼續編輯", "Use reviewed result and keep editing"), on_click=adopt).props(f"outline data-testid={self.prefix}-adopt")
        except PermissionError:
            self.mutation.deny()
        except Exception:
            self.mutation.note(L("無法取得新版；沒有替換任何輸入。請檢查身份或連線後重試。", "Latest version unavailable. No input was replaced; check identity or connection and retry."))
        finally:
            self.set_busy(False)

    async def save(self):
        if self.busy or not self.alive() or self.mutation.blocked():
            return
        self.set_busy(True)
        desired, reason = self.desired(), (self.reason.value or "").strip()
        intent = (desired, reason, self.base["version"])
        projection_presented = False
        try:
            if len(reason) > 1000:
                self.mutation.note(L("請填寫不超過 1000 字的原因。", "Enter a reason of at most 1000 characters."))
                return
            if self.pending is None or self.pending[0] != intent:
                result = await run.io_bound(lambda: self.portal.preview_head_availability(self.person_id, desired, expected_version=intent[2])) if self.head else await run.io_bound(lambda: self.portal.preview_availability(desired, expected_version=intent[2]))
                if not self.alive():
                    return
                if intent != (self.desired(), (self.reason.value or "").strip(), self.base["version"]):
                    self.mutation.note(L("輸入已改變，請重新核對。", "Input changed; review again."))
                    return
                if not self.head and result["removals"] and not reason:
                    self.mutation.note(L("請填寫減少原因；尚未提交。", "Enter a reduction reason; nothing submitted."))
                    return
                self.preview.clear()
                with self.preview:
                    ui.label(L("本次變更（尚未儲存）", "These changes (not yet saved)")).classes("font-semibold")
                    ui.label(L("新增：", "Add: ") + days_label(result["added"]))
                    ui.label((L("由 Head 明確批准減少：", "Explicit Head reduction: ") if self.head else
                        L("等待批准後減少：", "Remove only after approval: ")) + days_label(result["removals"]))
                    ui.label(L("儲存後有效星期：", "Effective after saving: ") + days_label(result["after"] if self.head else result["effective_while_pending"]))
                    render_affected(result["affected"], passive=not self.head)
                self.pending = (intent, f"{self.prefix}:{uuid4().hex}", result.get("fingerprint"), deepcopy(result))
                if self.head:
                    self.head_preview = result
                    self.coordinate_button.set_visibility(bool(result["affected"]))
                    if self.coordination:
                        self.coordination.candidate_loader, self.coordination.preview_loader = self.bind_coordination()
                        self.coordination.refresh(result)
                self.save_button.set_text(L("確認儲存可當值日", "Save available days") if self.head else L("確認儲存並提交申請", "Save and submit request") if result["removals"]
                    else L("確認儲存", "Confirm and save"))
                if self.coordinating:
                    self.coordination_changed()
                return
            if self.head and not self.coordinating and not self.keep.value:
                self.mutation.note(L("請選擇保留已發布的當值安排，或逐項處理受影響當值。", "Choose whether to keep published duties or review each affected duty."))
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

            async def presented(receipt):
                nonlocal projection_presented
                if self.mutation.pending_backup():
                    return
                latest = await self.current()
                if not self.alive():
                    return
                if latest["version"] < receipt["version"]:
                    raise ValueError("Availability projection predates the receipt")
                original_input = intent == (self.desired(), (self.reason.value or "").strip(), self.base["version"])
                self.saved_reason, self.base, self.pending = reason, latest, None
                self.reset_coordination()
                self.effective.set_text(L("目前生效：", "Currently effective: ") + days_label(latest["days"]))
                if original_input:
                    for day, checkbox in self.checks.items():
                        checkbox.set_value(day in latest["days"])
                if self.keep:
                    self.keep.set_value(False)
                self.preview.clear()
                self.recovery.clear()
                self.save_button.set_text(L("預覽變更", "Preview changes"))
                if self.on_saved:
                    await self.on_saved()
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
            self.mutation.note(L("未能完成核對；輸入保留，請重新讀取。", "Review unavailable; input retained. Read the latest state."))
        finally:
            self.set_busy(False)
        if projection_presented:
            await self.resume_after_save()

    async def resume_after_save(self):
        if self.busy or self.mutation.blocked() or not self.alive():
            return
        try:
            self.update_dirty()
            await self.focus_save()
        except Exception:
            if self.alive():
                self.mutation.note(L("畫面未能更新；已儲存的結果仍保留。", "The view could not update; the saved result is retained."))
