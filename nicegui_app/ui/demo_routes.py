"""Local-only Demo hub composed explicitly by the local-delivery launcher."""
from nicegui_app.ui.date_display import date_range_text, history_time_text, weekday_selection_text
import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import hashlib
import json
import logging
from uuid import uuid4

from starlette.responses import JSONResponse
from nicegui import ui, run
from nicegui_app.demo_contract import DEMO_TIMEZONE, DemoLease, DemoCleanupPending, DemoCapacityError, DemoTakeoverRequired, OWNER
from nicegui_app.services.demo_workspace import DemoRegistry
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_surface import L, workbench_theme
from nicegui_app.services.roster_presentation import DAY_TEXT, roster_location_label
from nicegui_app.ui.business_labels import business_label
from roster_policy.configurable import BusinessId
from roster_policy.configurable import parse_business_id

def _role_labels():
    return {"head": "Head Study Prefect", "member": L("成員甲", "Member A"),
            "member_counterpart": L("成員乙", "Member B"), "teacher": L("老師", "Teacher"),
            "workspace": L("演示設定", "Demo settings")}


def _week_label(monday):
    start = date.fromisoformat(monday)
    return date_range_text(start, start + timedelta(days=4))


def _opening_rules(policy):
    with ui.column().classes("w-full gap-1 sy-demo-rules").props("data-testid=demo-opening"):
        for post in policy.businesses:
            if post.archived:
                continue
            with ui.row().classes("w-full items-baseline justify-between gap-1"):
                label = roster_location_label(post.business, post.display_name, post.room,
                                              custom_display=bool(post.display_name), weekly=True)
                ui.label(label)
                if not post.enabled or not post.open_weekdays:
                    ui.label(L("停開", "Closed")).classes("sy-demo-muted")
                else:
                    days = (L("週一至五", "Mon–Fri") if len(post.open_weekdays) == 5 else
                            weekday_selection_text([DAY_TEXT[d][1] for d in post.open_weekdays]))
                    ui.label(days + L(f" · {post.capacity} 人", f" · {post.capacity}"))


def _read_only(_event):
    raise PermissionError("Demo previews remain read only.")


class DemoMutation(MemberMutation):
    def deny(self):
        if self.alive():
            self.on_denied()

    def refresh_details(self):
        # The local verifier needs the committed command binding, never the
        # submitted form, session, identity ticket or directory contents.
        if not self.alive():
            return
        if self.settled_receipt is None or self.unresolved():
            self.receipt.props.pop("data-demo-receipt", None)
        else:
            summary = {key: self.settled_receipt[key] for key in (
                "commandId", "demoBinding", "backupPolicyVersion", "backupStatus", "replayed")}
            self.receipt.props["data-demo-receipt"] = json.dumps(summary, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def receipt_matches(result, attempt):
        from roster_core.command_backup_policy import receipt_backup_valid
        lease, operation, _payload = attempt["args"]
        return (type(result) is dict and result.get("commandId") == attempt["kwargs"]["command_id"]
            and receipt_backup_valid(result) and type(result.get("replayed")) is bool
            and result.get("demoBinding") == {"contextId": lease.context_id, "generation": lease.generation,
                "role": lease.role, "operation": operation})


def _result_text(result):
    op = result["demoBinding"]["operation"]
    if op == "head.generate":
        return L(f"草稿已建立 · v{result['version']}。核對安排後可發布。",
                 f"Draft v{result['version']} created. Review the duties before publishing.")
    if op == "head.publish":
        return L(f"更表已發布 · v{result['version']}。", f"Roster v{result['version']} published.")
    if op == "member.availability.save":
        if result.get("requestId"):
            return (L("新增的可當值日已生效。", "Added days are in effect. ") if result["added"] else "") + L(
                "已申請減少可當值日，等待 Head 批准。", "Reductions await Head approval.")
        return L("可當值日已儲存。", "Availability saved.")
    if op == "head.availability.decide":
        if result["status"] == "approved":
            return L("已批准更改可當值日的申請。已發布的當值安排維持不變。", "Reduction approved. Published duties are unchanged.")
        return L("已拒絕申請。原有可當值日不變。", "Request declined. Availability is unchanged.")
    if op.startswith("member.exchange.") or op.startswith("member.cover."):
        from nicegui_app.ui.page_routes.member_exchanges import status_label
        return status_label(result["status"], result.get("proposal", {}).get("kind"))
    if op == "workspace.import.commit":
        return L("虛構名冊已匯入。", "Fictional directory imported.")
    if op == "sa.reader.apply":
        return L("老師閱表權已授予。", "Teacher reader access granted.") if result.get("active") else L("老師閱表權已撤銷。", "Teacher reader access revoked.")
    return L("操作已儲存。請核對目前結果。", "Action saved. Check the current result.")


@dataclass(frozen=True)
class _DemoTicket:
    lease: DemoLease
    mutation: object
    body: object


class _DemoCorrectionService:
    """Keep the shared correction dialog inside its captured Demo lease."""
    def __init__(self, registry, lease):
        self.registry, self.lease = registry, lease

    def snapshot(self, publication_id):
        return self.registry.call(self.lease, "head.nonservice.snapshot", {"publicationId": publication_id})

    def record(self, publication_id, cell, person_id, *, publication_version,
               expected_revision, not_served, reason, command_id):
        return self.registry.call(self.lease, "head.nonservice.record", {
            "publicationId": publication_id, "cell": cell, "personId": person_id,
            "publicationVersion": publication_version, "expectedRevision": expected_revision,
            "notServed": not_served, "reason": reason}, command_id=command_id)


class _DemoPage:
    def __init__(self, registry, owner, client):
        self.registry, self.owner, self.client = registry, owner, client
        self.lease = None
        self.mutation = None
        self.reading = self.disposed = self.transitioning = False
        self._entry_token = None
        self.frame = ui.column().classes("w-full gap-3")
        self.body = None
        client.on_delete(self.dispose)

    def dispose(self):
        self.disposed = True
        if self.mutation is not None:
            self.mutation.dispose()

    def matches(self, ticket):
        return (type(ticket) is _DemoTicket and not self.disposed and self.lease == ticket.lease
            and self.mutation is ticket.mutation and self.body is ticket.body and ticket.mutation.alive())

    def finish(self, message, *, stopped=False):
        if self.disposed:
            return
        self._entry_token = self.lease = None
        digest = None
        if self.mutation is not None:
            summary = self.mutation.receipt.props.get("data-demo-receipt")
            if summary:
                digest = hashlib.sha256(summary.encode("utf-8")).hexdigest()
            self.mutation.dispose()
        self.mutation = self.body = None
        self.frame.clear()
        with self.frame:
            status = ui.label(message).props("data-testid=demo-denied").props("role=status" if stopped else "role=alert")
            if digest:
                status.props["data-last-receipt-sha256"] = digest
            ui.link(L("重新開啟演示", "Reopen demo"), "/demo")

    def denied(self, ticket):
        if self.matches(ticket):
            self.finish(L("這個分頁的演示已到期、由另一分頁接管，或登入已失效。請重新開啟並核對操作結果。",
                          "This demo expired, moved to another tab or lost access. Reopen it to check the result."))

    def cleanup_pending(self):
        self.finish(L("演示已停止，練習資料尚未清除。若持續未能重新開啟，請通知本機管理員。",
                      "Demo stopped. Cleanup is pending. If it still won't reopen, contact the local administrator."))

    def current(self, ticket):
        if not self.matches(ticket) or self.transitioning:
            return False
        if self.registry.alive(ticket.lease):
            return True
        self.denied(ticket)
        return False

    async def start(self):
        entry = self._entry_token = object()
        try:
            self.lease = await run.io_bound(self.registry.open, self.owner, self.client.id)
        except DemoTakeoverRequired as offered:
            expected = offered.expected
            with self.frame:
                ui.label(L("另一個分頁正在使用你的演示工作區。接管會停用舊分頁的操作。", "Another page owns your Demo. Taking over disables actions on the previous page.")).props("role=status")
                async def takeover():
                    if self.disposed or self.lease is not None or self._entry_token is not entry or self.transitioning:
                        return
                    self.transitioning = True
                    try:
                        self.lease = await run.io_bound(self.registry.takeover, self.owner, self.client.id, expected=expected)
                    except DemoCapacityError:
                        ui.notify(L("另一分頁仍在處理操作，請稍後再試。", "Wait for the other tab to finish, then try again."))
                        return
                    except PermissionError:
                        self.finish(L("演示狀態已改變。請重新開啟，再決定是否接管。",
                                      "The demo has changed. Reopen it to review before taking over."))
                        return
                    finally:
                        self.transitioning = False
                    self._entry_token = None
                    await self.render()
                ui.button(L("接管我的演示", "Take over my Demo"), on_click=takeover).classes("min-h-11").props("data-testid=demo-takeover")
            return
        except DemoCleanupPending:
            self.cleanup_pending()
            return
        except (PermissionError, DemoCapacityError):
            with self.frame:
                ui.label(L("演示模式暫時不可用。請稍後重試。", "Demo mode is temporarily unavailable. Try again later.")).props("role=alert")
                ui.link(L("重新開啟入口", "Reopen entry"), "/demo")
            return
        self._entry_token = None
        await self.render()

    async def render(self):
        if self.disposed or self.lease is None:
            return
        if self.mutation is not None:
            self.mutation.dispose()
        self.frame.clear()
        with self.frame:
            with ui.row().classes("sy-demo-tools w-full gap-2 items-end"):
                selector = ui.select(_role_labels(), value=self.lease.role, label=L("練習身份", "Practice role")).classes("min-w-48").props("data-testid=demo-role")
                async def role_changed(event):
                    if not self.current(ticket):
                        return
                    if event.value == ticket.lease.role:
                        return
                    if self.reading or ticket.mutation.busy or ticket.mutation.unresolved():
                        selector.set_value(self.lease.role)
                        self.mutation.note(L("請先核對原操作結果，再切換身份。", "Resolve the original action before switching role."))
                        return
                    try:
                        self.lease = self.registry.select_role(ticket.lease, event.value)
                    except PermissionError:
                        self.denied(ticket)
                        return
                    except DemoCapacityError:
                        selector.set_value(self.lease.role)
                        ticket.mutation.note(L("正在處理，請稍後再切換身份。", "Wait for the current action to finish."))
                        return
                    await self.render()
                selector.on_value_change(role_changed)
                self.role_selector = selector
                ui.button(L("重新核對", "Refresh"), on_click=lambda: self.refresh(ticket)).classes("min-h-11").props("outline no-caps data-testid=demo-refresh")
                async def stop_owned_context():
                    if not self.current(ticket):
                        return
                    self.transitioning = True
                    try:
                        result = await run.io_bound(self.registry.stop_context, ticket.lease)
                    except PermissionError:
                        self.denied(ticket)
                        return
                    finally:
                        self.transitioning = False
                    if self.matches(ticket):
                        if result["cleanupComplete"]:
                            self.finish(L("演示已停止，練習資料已清除。", "Demo stopped. Practice data cleared."), stopped=True)
                        else:
                            self.cleanup_pending()
                ui.button(L("停止演示", "Stop demo"), on_click=stop_owned_context).classes("min-h-11").props("flat no-caps data-testid=demo-stop")
            protected = ui.column().classes("w-full gap-3")
            with protected:
                receipt = ui.label().classes("workbench-receipt").props("role=status aria-live=polite tabindex=-1 data-testid=demo-receipt")
                self.mutation = DemoMutation(protected, receipt, describe=_result_text, test_id="demo",
                    validator=DemoMutation.receipt_matches, concise=True, receipt_feedback=True)
                self.body = ui.column().classes("w-full gap-3")
            ticket = _DemoTicket(self.lease, self.mutation, self.body)
            self.mutation.on_denied = lambda: self.denied(ticket)

            async def check_access():
                if self.matches(ticket) and not self.transitioning:
                    active = await run.io_bound(self.registry.alive, ticket.lease)
                    if not active and not self.transitioning:
                        self.denied(ticket)

            # Cleared with this role's frame. An idle old tab also loses its controls.
            ui.timer(15, check_access, immediate=False)
        await self.refresh(ticket)

    async def read(self, ticket, operation, payload=None):
        if not self.current(ticket):
            return None
        lease, mutation, body = ticket.lease, ticket.mutation, ticket.body
        try:
            result = await run.io_bound(lambda: self.registry.call(lease, operation, payload))
        except PermissionError:
            if self.matches(ticket):
                mutation.deny()
            return None
        except Exception as error:
            logging.getLogger(__name__).warning("Local Demo read refused (%s)", type(error).__name__)
            if self.matches(ticket):
                mutation.note(L("未能核對這項操作；輸入保留，請明確重試。", "This action could not be checked; input retained. Explicitly retry."))
                if operation == "view" and not body.is_deleted:
                    body.clear()
                    with body:
                        ui.label(L("目前內容未能重新核對，請重新核對後再操作。", "Current content is unavailable; refresh before continuing.")).props("role=alert")
            return None
        return result if self.current(ticket) else None

    async def write(self, ticket, operation, payload):
        if not self.current(ticket):
            return
        lease, mutation, body = ticket.lease, ticket.mutation, ticket.body
        if self.reading or mutation.blocked():
            return
        mutation.note(L("正在核對及處理…", "Checking and processing…"))
        selector = self.role_selector
        selector.set_enabled(False)
        body.props("inert aria-busy=true")
        async def settled(_result):
            if self.matches(ticket):
                # Remove the submitted controls together with the receipt update.
                body.clear()
                await self.refresh(ticket)
        try:
            await mutation.submit(self.registry.call, (lease, operation, deepcopy(payload)),
                {"command_id": "demo-ui:" + uuid4().hex}, expected={}, after=settled, result_path=None)
        finally:
            if not body.is_deleted:
                body.props(remove="inert aria-busy")
            if self.matches(ticket):
                selector.set_enabled(True)

    async def refresh(self, ticket):
        if not self.current(ticket):
            return
        lease, mutation, body = ticket.lease, ticket.mutation, ticket.body
        if self.reading or mutation.unresolved():
            return
        self.reading = True
        body.props("inert aria-busy=true")
        selector = self.role_selector
        selector.set_enabled(False)
        try:
            data = await self.read(ticket, "view")
            if data is None or not self.current(ticket):
                return
            mutation.projection_loaded()
            body.clear()
            with body:
                description = self.registry.describe(lease)
                until = datetime.now(ZoneInfo(DEMO_TIMEZONE)) + timedelta(seconds=description["remainingSeconds"])
                ui.label(L(f"虛構資料 · {until:%H:%M} 到期", f"Fictional data · expires at {until:%H:%M}")).classes(
                    "sy-demo-muted").props("role=status data-testid=demo-fictional")
                if lease.role == "head":
                    self.head(data, ticket)
                    with ui.expansion(L("老師閱表權", "Teacher reader access"), icon="school").classes("w-full").props(
                            "data-testid=demo-head-readers"):
                        self.administrator(data, ticket)
                elif lease.role in {"member", "member_counterpart"}:
                    self.member(data, ticket)
                elif lease.role == "teacher":
                    self.teacher(data["reader"], ticket)
                else:
                    self.workspace(data, ticket)
        except PermissionError:
            if self.matches(ticket):
                mutation.deny()
        except Exception:
            if not self.matches(ticket):
                return
            mutation.note(L("目前資料未能重新核對；已保存的操作收據保留。", "Current data could not refresh; saved action receipts remain visible."))
        finally:
            self.reading = False
            if self.matches(ticket):
                body.props(remove="inert aria-busy")
                selector.set_enabled(True)

    def create_draft(self, data, ticket, weeks):
        policy = data["openingPolicy"]
        week = ui.select(weeks, value=next(iter(weeks)), label=L("當值週", "Duty week")).classes(
            "w-full").props("outlined data-testid=demo-week")
        _opening_rules(policy.policy)
        agreed = ui.checkbox(L("我已核對本週開放規則", "I reviewed the opening rules"), value=False).props(
            "data-testid=demo-generate-confirm")
        week.on_value_change(lambda: agreed.set_value(False))

        async def generate():
            if not self.current(ticket):
                return
            if not agreed.value:
                ticket.mutation.note(L("請先確認開放規則。", "Confirm the opening rules first."))
                return
            await self.write(ticket, "head.generate", {"weekIndex": week.value, "policyRevision": policy.revision, "confirmed": True})

        ui.button(L("生成草稿", "Generate draft"), on_click=generate).props(
            "no-caps data-testid=demo-generate").bind_enabled_from(agreed, "value")

    def head(self, data, ticket):
        from nicegui_app.ui.roster_workspace import RosterWorkspace, with_period_heading, workspace_model
        published = data["publications"]["items"]
        occupied = {item["week"] for item in (*published, *data["drafts"])}
        weeks = {}
        for index in range(self.registry.limits.maximum_weeks):
            start = self.registry._scenario_start.date() + timedelta(weeks=index)
            if start.isoformat() not in occupied:
                weeks[index] = _week_label(start.isoformat())
        if not occupied:
            ui.label(L("建立第一份更表", "Create your first roster")).props("role=heading aria-level=2")
            self.create_draft(data, ticket, weeks)
        for draft in reversed(data["drafts"]):
            with ui.column().classes("w-full gap-2"):
                ui.label(L("核對草稿", "Review draft")).props("role=heading aria-level=2")
                ui.label(_week_label(draft["week"]) + f" · v{draft['version']}")
                model = workspace_model(draft["plan"], version=draft["version"])
                model["readOnly"] = True
                for cell in model["cells"]:
                    cell.pop("person", None)
                RosterWorkspace(with_period_heading(model), on_action=_read_only).props("data-testid=demo-draft-roster")
                draft_id, version = draft["id"], draft["version"]
                confirmed = ui.checkbox(L("我已核對這份草稿並確認發布", "I reviewed this draft and confirm publication"), value=False)
                async def publish(draft_id=draft_id, version=version, confirmed=confirmed):
                    if not self.current(ticket):
                        return
                    if confirmed.value:
                        await self.write(ticket, "head.publish", {"draftId": draft_id, "expectedVersion": version, "confirmed": True})
                    else:
                        ticket.mutation.note(L("發布前請先核對並確認。", "Review and confirm before publishing."))
                ui.button(L("確認發布", "Confirm publication"), on_click=publish).props(
                    "no-caps data-testid=demo-publish").bind_enabled_from(confirmed, "value")
        if published:
            ui.label(L("已發布更表", "Published rosters")).props("role=heading aria-level=2")
            def open_member():
                if self.current(ticket):
                    self.role_selector.set_value("member")

            ui.button(L("以成員甲查看當值", "View duties as Member A"), on_click=open_member).props(
                "no-caps data-testid=demo-member-view")
            for publication in published:
                with ui.row().classes("w-full items-center justify-between gap-2"):
                    ui.label(_week_label(publication["week"]) + f" · v{publication['version']}")
                    button = ui.button(L("未當值更正", "Non-service corrections")).props("outline data-testid=demo-nonservice-open")
                    async def correct(publication=deepcopy(publication), button=button):
                        if not self.current(ticket):
                            return
                        from nicegui_app.ui.nonservice_corrections import open_nonservice_corrections
                        await open_nonservice_corrections(None, publication["identity"], ticket.mutation,
                            return_focus_id=button.id, service=_DemoCorrectionService(self.registry, ticket.lease))
                    button.on_click(correct)
        if occupied and weeks:
            with ui.expansion(L("另排一週", "Create another week"), icon="date_range").classes("w-full").props(
                    "data-testid=demo-another-week"):
                self.create_draft(data, ticket, weeks)
        if data["availabilityRequests"]["items"]:
            ui.label(L("待處理可當值日申請", "Availability requests")).props("role=heading aria-level=2")
        for request in data["availabilityRequests"]["items"]:
            self.availability_request(request, ticket)

    def availability_request(self, request, ticket):
        reference = {"requestId": request["id"], "expectedVersion": request["version"]}
        with ui.column().classes("w-full gap-2 sy-demo-request"):
            ui.label(request["name"] + " · " + weekday_selection_text(request["removals"])).classes("font-semibold")
            if request["reason"]:
                ui.label(request["reason"]).style("overflow-wrap:anywhere")

            async def review():
                if not self.current(ticket):
                    return
                preview = await self.read(ticket, "head.availability.preview", reference)
                if preview is None:
                    return
                review_button.set_visibility(False)
                details.clear()
                with details:
                    ui.label(L("批准後可當值日 · ", "Available after approval · ") +
                             weekday_selection_text(preview["after"]))
                    if preview["affected"]:
                        ui.label(L("以下已發布當值維持不變", "These published duties stay in place"))
                        for item in preview["affected"]:
                            post = business_label(parse_business_id(item["post"]), item.get("postLabel"), item.get("postLabelZh"))
                            ui.label(date_range_text(item["date"], item["date"]) + " · " + post)
                    reason = ui.input(L("處理原因（選填）", "Decision reason (optional)")).classes("w-full")
                    async def decide(approve):
                        if self.current(ticket):
                            await self.write(ticket, "head.availability.decide", {**reference,
                                "approve": approve, "reason": reason.value or "",
                                "publishedAction": "KEEP_EXISTING" if approve else None, "fingerprint": preview["fingerprint"]})
                    with ui.row().classes("gap-2"):
                        ui.button(L("批准減少", "Approve reduction"), on_click=lambda: decide(True)).props(
                            "no-caps data-testid=demo-request-approve")
                        ui.button(L("拒絕申請", "Decline request"), on_click=lambda: decide(False)).props(
                            "outline no-caps data-testid=demo-request-decline")

            review_button = ui.button(L("核對申請", "Review request"), on_click=review).props(
                "outline no-caps data-testid=demo-request-review")
            details = ui.column().classes("w-full gap-2").props("data-testid=demo-request-detail")

    def member(self, data, ticket):
        from nicegui_app.ui.page_routes.member_notifications import notification_presentation
        ui.label(data["home"]["name"] + " · " + L("我的當值", "My duties")).props("role=heading aria-level=2")
        for duty in data["home"]["ownDuties"]:
            with ui.column().classes("w-full gap-1"):
                ui.label(date_range_text(duty["date"], duty["date"]) + " · " + duty["serviceStart"] + "–" + duty["serviceEnd"])
                ui.label(business_label(parse_business_id(duty["post"]), duty.get("postLabel"), duty.get("postLabelZh"))).classes("font-semibold")
        if not data["home"]["ownDuties"]:
            ui.label(L("目前沒有已發布給你的當值。草稿尚未生效。", "No published duty is currently assigned to you; drafts are not effective."))
        if data["notifications"]["items"]:
            ui.label(L("我的通知", "My notifications")).props("role=heading aria-level=2")
        for notice in data["notifications"]["items"]:
            heading, _ = notification_presentation(notice)
            ui.label(heading + " · " + (L("已讀", "Read") if notice["readAt"] else L("未讀", "Unread")))
        unread = [{key: item[key] for key in ("scope", "requestId", "version")} for item in data["notifications"]["items"] if item["readAt"] is None]
        if unread:
            ui.button(L("將本頁通知標為已讀", "Mark this page as read"), on_click=lambda: self.write(ticket,
                "member.notifications.read", {"notifications": unread})).props("flat no-caps")
        if not data["notifications"]["items"]:
            ui.label(L("目前沒有通知。", "No notifications yet."))
        self.exchanges(data, ticket)
        ui.label(L("我的恆常可當值日", "My recurring availability")).props("role=heading aria-level=2")
        from nicegui_app.ui.page_routes.member_availability import _request_status
        requests = data["requests"]["items"]
        for request in requests:
            if request["status"] == "pending" or request is requests[0]:
                ui.label(weekday_selection_text(request["removals"]) + " · " + _request_status(request)).props(
                    "data-testid=demo-request-status")
        current = set(data["availability"]["days"])
        from nicegui_app.ui.member_availability_editor import member_weekday_action, render_member_weekday_review
        ui.label(L("現時採用 · ", "Currently available · ") + weekday_selection_text(current)).props(
            "data-testid=demo-availability-current")
        with ui.row().classes("sy-demo-days w-full gap-1") as controls:
            days = {en: ui.checkbox(L(zh, en.title()), value=en in current)
                    for zh, en in (DAY_TEXT[index] for index in range(5))}
        status = ui.label().props("role=status data-testid=demo-availability-status")
        preview = ui.column().classes("w-full gap-1").props("data-testid=demo-availability-preview")
        reason = ui.textarea(L("減少原因（減少時必填）", "Reason (required for reductions)")).classes("w-full").props("autogrow")
        consent = ui.checkbox(L("我已核對以上變更", "I reviewed these changes"), value=False)
        generation = 0
        reviewed = None

        def selection():
            return [day for day, element in days.items() if element.value]

        def ready():
            button.set_enabled(reviewed is not None and consent.value
                and (not current.difference(selection()) or bool((reason.value or "").strip())))

        async def compare(revision):
            nonlocal reviewed
            if revision != generation or controls.is_deleted or not self.current(ticket):
                return
            payload = {"days": selection(), "expectedVersion": data["availability"]["version"]}
            result = await self.read(ticket, "member.availability.preview", payload)
            if revision != generation or controls.is_deleted or not self.current(ticket):
                return
            if result is None:
                status.set_text(L("未能核對，已保留你的修改。", "Could not check your changes. Your edits are here."))
                retry.set_visibility(True)
                return
            reviewed = payload
            added, removed = result["added"], result["removals"]
            status.set_text(L("尚未提交", "Not submitted") if removed else L("尚未儲存", "Not yet saved"))
            with preview:
                render_member_weekday_review(result)
            preview.set_visibility(True)
            consent.set_visibility(True)
            button.set_text(member_weekday_action(added, removed))
            ready()

        def changed():
            nonlocal reviewed, generation
            if controls.is_deleted or not self.current(ticket):
                return
            generation += 1
            revision = generation
            reviewed = None
            desired = set(selection())
            consent.set_value(False)
            consent.set_visibility(False)
            preview.clear()
            preview.set_visibility(False)
            reason.set_visibility(bool(current - desired))
            retry.set_visibility(False)
            button.set_enabled(False)
            button.set_text(member_weekday_action(desired - current, current - desired))
            status.set_visibility(desired != current)
            if desired != current:
                status.set_text(L("尚未提交 · 正在核對…", "Not submitted · Checking…"))
                with controls:
                    ui.timer(0.18, lambda: compare(revision), once=True)

        async def save():
            if controls.is_deleted or not self.current(ticket):
                return
            desired = selection()
            text = (reason.value or "").strip() if current.difference(desired) else ""
            if reviewed is None or reviewed["days"] != desired or not consent.value or (current.difference(desired) and not text):
                ticket.mutation.note(L("請先核對並確認。", "Review and confirm first."))
                return
            await self.write(ticket, "member.availability.save", {**reviewed, "reason": text})

        retry = ui.button(L("重新核對", "Check again"), on_click=changed).props("flat no-caps")
        button = ui.button(L("確認儲存", "Confirm and save"), on_click=save).props("no-caps data-testid=demo-availability-save")
        for control in days.values():
            control.on_value_change(lambda _event: changed())
        consent.on_value_change(lambda _event: ready())
        reason.on_value_change(lambda _event: consent.set_value(False))
        changed()

    def exchanges(self, data, ticket):
        from nicegui_app.ui.page_routes.member_exchanges import proposal_view, request_state_label, weekday_checkbox
        from nicegui_app.services.member_request_actions import request_actions
        ui.label(L("互調及單向代崗", "Exchanges and one-way cover")).props("role=heading aria-level=2")
        duties = [d for d in data["home"]["ownDuties"] if d.get("canSwap") and not d.get("reservation")]
        if duties:
            own = None
            if len(duties) > 1 or len(duties) != len(data["home"]["ownDuties"]):
                own = ui.select({i: date_range_text(d["date"], d["date"]) + " · " +
                    business_label(parse_business_id(d["post"]), d.get("postLabel"), d.get("postLabelZh")) +
                    L(f" · 第 {d['seatIndex']} 席", f" · Seat {d['seatIndex']}") for i, d in enumerate(duties)},
                    value=0, label=L("我的當值", "My duty")).classes("w-full")
            mode = ui.select({"exchange": L("雙方互調", "Exchange two duties"), "cover": L("只需代崗，毋須補當值", "One-way cover, no return duty")},
                value="exchange", label=L("安排類型", "Arrangement type")).classes("w-full")
            area = ui.column().classes("w-full gap-2")
            choice_generation = [0]
            def source_changed():
                if not self.current(ticket):
                    return
                choice_generation[0] += 1
                area.clear()
            if own is not None:
                own.on_value_change(lambda _event: source_changed())
            mode.on_value_change(lambda _event: source_changed())
            async def choose():
                if not self.current(ticket):
                    return
                stamp = choice_generation[0]
                captured_mode = mode.value
                duty = deepcopy(duties[own.value if own is not None else 0])
                source = {"date": duty["date"], "post": duty["post"], "seatIndex": duty["seatIndex"]}
                prefix = "member." + captured_mode
                choices = await self.read(ticket, prefix + ".choices", {"identity": duty["scheduleId"], "source": source})
                if choices is None or area.is_deleted or stamp != choice_generation[0]:
                    return
                values = choices["items"] if captured_mode == "cover" else [item for item in choices["targets"] if not item["reserved"]]
                area.clear()
                with area:
                    if not values:
                        ui.label(L("目前沒有符合條件的對方。", "No eligible counterpart is currently available."))
                        return
                    target = ui.select({i: item["name"] + (" · " + date_range_text(item["date"], item["date"]) if "date" in item else "")
                        for i, item in enumerate(values)}, value=None, label=L("對方／對方當值", "Counterpart / counterpart's duty"))
                    reason = ui.textarea(L("原因（雙方可見）", "Reason (visible to both parties)")).classes("w-full")
                    preview_area = ui.column().classes("w-full gap-2")
                    confirm = ui.checkbox(L("我已核對並同意以上提案", "I reviewed and consent to this proposal"), value=False)
                    pending, sequence, weekday = [None], [0], [None]
                    def invalidate():
                        if not self.current(ticket):
                            return
                        sequence[0] += 1
                        pending[0] = None
                        confirm.set_value(False)
                        if not preview_area.is_deleted:
                            preview_area.clear()
                    target.on_value_change(lambda _event: invalidate())
                    reason.on_value_change(lambda _event: invalidate())
                    async def preview_or_submit():
                        if not self.current(ticket):
                            return
                        if target.value is None:
                            return
                        item = deepcopy(values[target.value])
                        payload = {"identity": duty["scheduleId"], "source": source,
                            "recipient" if captured_mode == "cover" else "target": item["id"] if captured_mode == "cover" else
                                {key: item[key] for key in ("date", "post", "seatIndex")}, "expectedVersion": choices["version"]}
                        if pending[0] is None:
                            stamp = sequence[0]
                            reviewed = await self.read(ticket, prefix + ".preview", payload)
                            if reviewed is None or preview_area.is_deleted or stamp != sequence[0]:
                                return
                            pending[0] = (deepcopy(payload), reviewed)
                            preview_area.clear()
                            with preview_area:
                                proposal_view(reviewed, timezone=DEMO_TIMEZONE)
                                weekday[0] = weekday_checkbox(reviewed, "applicant")
                            return
                        if not confirm.value:
                            ticket.mutation.note(L("請先核對並同意提案。", "Review and consent to the proposal first."))
                            return
                        payload, reviewed = pending[0]
                        extra = {} if captured_mode == "cover" else {"oneOffConfirmed": bool(weekday[0] and weekday[0].value)}
                        await self.write(ticket, prefix + ".submit", {**payload, "fingerprint": reviewed["fingerprint"],
                            "reason": reason.value or "", "confirmed": True, **extra})
                    ui.button(L("預覽／確認邀請", "Preview / confirm invitation"), on_click=preview_or_submit).classes("min-h-11")
            ui.button(L("核對可選對方", "Find eligible counterparts"), on_click=choose).classes("min-h-11")
        for request in data["exchanges"]["items"]:
            ui.label(request_state_label(request, request_actions(request)))
            detail_area = ui.column().classes("w-full gap-2")
            async def detail(request_id=request["id"], area=detail_area):
                if not self.current(ticket):
                    return
                current = await self.read(ticket, "member.exchange.detail", {"id": request_id})
                if current is None or area.is_deleted:
                    return
                area.clear()
                with area:
                    choices = request_actions(current)
                    unavailable = current.get("recheck") or current.get("displayTime", {}).get("replyClosed")
                    if unavailable:
                        ui.label(request_state_label(current, choices)).props("role=status")
                    proposal_view(current["proposal"], status=current["status"], timezone=DEMO_TIMEZONE, reply_closed=bool(unavailable))
                    if not choices:
                        return
                    confirm = ui.checkbox(L("我已核對這項決定", "I reviewed this decision"), value=False)
                    weekday = weekday_checkbox(current["proposal"], "recipient") if current["role"] == "recipient" and "accept" in choices else None
                    for action in choices:
                        async def decide(action=action, current=deepcopy(current), confirm=confirm, weekday=weekday):
                            if not self.current(ticket):
                                return
                            if not confirm.value:
                                return
                            await self.write(ticket, "member.exchange.act", {"id": current["id"], "expectedVersion": current["version"],
                                "action": action, "proposalDigest": current["proposalDigest"], "confirmed": True,
                                "oneOffConfirmed": bool(action == "accept" and weekday and weekday.value)})
                        ui.button({"accept": L("同意提案", "Accept proposal"), "decline": L("不同意", "Decline"),
                            "withdraw": L("撤回邀請", "Withdraw invitation"), "apply": L("確認套用", "Confirm application")}[action],
                            on_click=decide).classes("min-h-11")
            ui.button(L("核對申請及回覆", "Review request and reply"), on_click=detail).classes("min-h-11")
        if not data["exchanges"]["items"]:
            ui.label(L("目前沒有互調或代崗申請。", "No exchange or cover requests yet."))

    def teacher(self, snapshot, ticket):
        from nicegui_app.ui.roster_workspace import RosterWorkspace, reader_workspace_model, with_period_heading
        ui.label(L("已發布更表（唯讀）", "Published rosters (read only)")).props("role=heading aria-level=2")
        if not snapshot["publications"]:
            ui.label(L("目前沒有已發布更表；草稿不會顯示。", "No roster is currently published; drafts are not displayed."))
        for roster in snapshot["publications"]:
            ui.label(date_range_text(roster["days"][0], roster["days"][-1]) + f" · v{roster['version']}")
            RosterWorkspace(with_period_heading(reader_workspace_model(roster)), on_action=_read_only).props("data-testid=demo-teacher-roster")

    def administrator(self, data, ticket):
        for reader in data["readers"]:
            ui.label(reader["name"] + " · " + (L("可閱表", "Reader active") if reader["active"] else L("已撤銷", "Revoked")))
            async def change(reader=deepcopy(reader)):
                if not self.current(ticket):
                    return
                review = await self.read(ticket, "sa.reader.preview", {"action": "revoke" if reader["active"] else "grant"})
                if review is None:
                    return
                await self.write(ticket, "sa.reader.apply", {"review": review["review"], "fingerprint": review["fingerprint"], "confirmed": True})
            ui.button(L("撤銷閱表權", "Revoke reader access") if reader["active"] else L("授予閱表權", "Grant reader access"),
                on_click=change).classes("min-h-11").props("data-testid=demo-reader-change")

    def workspace(self, data, ticket):
        ui.label(L("演示時間", "Demo clock")).props("role=heading aria-level=2")
        ui.label(history_time_text(data["scenarioTimeUtc"])).props("data-testid=demo-clock")
        minutes = ui.number(L("向前推進（分鐘）", "Advance by (minutes)"), value=30, min=1, max=1440, precision=0)
        minutes.props("outlined data-testid=demo-minutes")
        async def advance():
            if not self.current(ticket):
                return
            if not minutes.value or not 1 <= minutes.value <= 1440:
                ticket.mutation.note(L("請輸入 1 至 1440 分鐘。", "Enter 1 to 1440 minutes."))
                return
            if await self.read(ticket, "workspace.clock.advance", {"minutes": int(minutes.value)}):
                await self.refresh(ticket)
        ui.button(L("推進演示時間", "Advance demo clock"), on_click=advance).props("no-caps data-testid=demo-advance")
        ui.label(L("練習匯入名冊", "Practise importing a directory")).props("role=heading aria-level=2")
        ui.label(L("只供演示。請勿貼上真實名冊。", "Demo only. Do not paste real student records.")).classes("sy-demo-muted")
        text = ui.textarea(L("虛構名冊（CSV／JSON）", "Fictional directory (CSV / JSON)")).classes("w-full").props(
            "outlined autogrow data-testid=demo-import-text")

        def sample():
            if self.current(ticket) and not text.value:
                text.set_value("姓名,年級,班別,職務,可當值日\n範例風紀甲,F.3,3A,導學風紀,星期一、星期三、星期五")

        ui.button(L("填入虛構範例", "Use fictional example"), on_click=sample).props(
            "flat no-caps data-testid=demo-import-example").bind_visibility_from(text, "value", lambda value: not value)
        review_area = ui.column().classes("w-full gap-2")
        selected, pending = [], [None]

        def invalidate():
            pending[0] = None
            confirmed.set_value(False)
            confirmed.set_visibility(False)
            submit.set_visibility(False)
            preview_button.set_visibility(True)

        def selection():
            return [control.value for control in selected] if selected else None

        async def preview():
            if not self.current(ticket):
                return
            original, choices = text.value or "", selection()
            result = await self.read(ticket, "workspace.import.preview", {"text": original, "choices": choices})
            if result is None or original != text.value or choices != selection():
                return
            if result["ready"]:
                pending[0] = {"text": original, "choices": choices, "fingerprint": result["fingerprint"]}
                confirmed.set_visibility(True)
                submit.set_visibility(True)
                preview_button.set_visibility(False)
            selected.clear()
            review_area.clear()
            with review_area:
                options = {"create": L("新增虛構風紀", "Add a fictional prefect"),
                    **{p["id"]: f'{p["nameZh"]} · {p["className"]}' for p in data["people"]}}
                for row in result["rows"]:
                    choice = ui.select(options, label=f'{row["name"]} · {row["className"]}',
                                       value=row["choice"]).classes("w-full").props("outlined stack-label")
                    choice.on_value_change(lambda _event: invalidate())
                    selected.append(choice)
                if not result["ready"]:
                    ui.label(L("逐行選擇新增風紀或沿用已有身份，再按「預覽身份對應」。",
                               "For each row, choose a new or existing identity, then preview again."))
        def input_changed():
            if not self.current(ticket):
                return
            invalidate()
            selected.clear()
            review_area.clear()
        text.on_value_change(lambda _event: input_changed())
        preview_button = ui.button(L("預覽身份對應", "Preview identity mapping"), on_click=preview).props(
            "no-caps data-testid=demo-import-preview").bind_enabled_from(text, "value", lambda value: bool(value and value.strip()))
        confirmed = ui.checkbox(L("我已核對身份，並確認只使用虛構資料", "I checked the identities and used only fictional data"), value=False)
        async def commit():
            if not self.current(ticket):
                return
            if (pending[0] is None or not confirmed.value or pending[0]["text"] != text.value
                    or pending[0]["choices"] != selection()):
                ticket.mutation.note(L("請重新預覽並確認身份。", "Preview again and confirm the identities."))
                return
            await self.write(ticket, "workspace.import.commit", {**pending[0], "confirmed": True})
        submit = ui.button(L("確認匯入", "Confirm import"), on_click=commit).props(
            "no-caps data-testid=demo-import-commit").bind_enabled_from(confirmed, "value")
        invalidate()
        async def reset():
            if not self.current(ticket):
                return
            if self.reading or ticket.mutation.busy or ticket.mutation.unresolved():
                ticket.mutation.note(L("請先核對原操作結果，再重設。", "Resolve the original action before resetting."))
                return
            self.transitioning = True
            try:
                replacement = await run.io_bound(self.registry.reset, ticket.lease)
            except DemoCleanupPending:
                if self.matches(ticket):
                    self.cleanup_pending()
                return
            except PermissionError:
                self.denied(ticket)
                return
            except DemoCapacityError:
                ticket.mutation.note(L("正在處理，請稍後再重設。", "Wait for the current action to finish before resetting."))
                return
            finally:
                self.transitioning = False
            if self.matches(ticket):
                self.lease = replacement
                await self.render()
        ui.button(L("清除並重設演示", "Clear and reset demo"), on_click=reset).classes("min-h-11").props("outline data-testid=demo-reset")



def install_demo_routes(app, registry: DemoRegistry):
    """Explicit composition only; normal Product main/runtime never calls this."""
    if (type(registry) is not DemoRegistry or registry.binding.validate(registry.root) != registry.root
            or not callable(registry._owner_guard)):
        raise ValueError("An admitted local Demo registry is required.")
    if getattr(app.state, "service_weave_demo", None) is not None:
        raise ValueError("Demo routes are already composed for this process.")
    app.state.service_weave_demo = registry
    expected_host = "127.0.0.1:" + str(registry.binding.port)
    @app.middleware("http")
    async def demo_boundary(request, call_next):
        if request.url.path != "/demo":
            return await call_next(request)
        if (request.client is None or request.client.host != "127.0.0.1"
                or request.headers.get("host") != expected_host
                or request.headers.get("sec-fetch-site") not in {None, "none", "same-origin"}
                or request.headers.get("origin") not in {None, "http://" + expected_host}):
            return JSONResponse({"error": "Demo is available only at its fixed loopback address."}, status_code=403)
        owner = getattr(request.state, "service_weave_local_demo_owner", None)
        if type(owner) is not str or OWNER.fullmatch(owner) is None:
            return JSONResponse({"error": "Authenticated local owner required."}, status_code=403)
        request.state.service_weave_demo_owner = owner
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @ui.page("/demo", title="演示模式 · Service Weave")
    async def demo_page():
        client = ui.context.client
        owner = getattr(client.request.state, "service_weave_demo_owner", None)
        if type(owner) is not str or OWNER.fullmatch(owner) is None:
            ui.label("Local Demo admission is unavailable.").props("role=alert")
            return
        workbench_theme()
        ui.add_css(Path(__file__).with_name("workbench_controls.css").read_text(encoding="utf8"))
        client.content.parent_slot.parent.props("role=presentation")
        with ui.column().classes("member-surface workbench-controls sy-demo w-full max-w-5xl mx-auto p-4").props("role=main"):
            with ui.row().classes("w-full items-baseline gap-3"):
                ui.label(L("演示模式", "Demo mode")).props("role=heading aria-level=1").classes("text-2xl font-semibold")
                ui.label("服事經緯").classes("sy-demo-brand")
            ui.label(L("切換身份練習，只用虛構資料。",
                       "Practise different roles using fictional data only.")).classes("sy-demo-muted")
            loading = ui.label(L("正在準備練習資料…", "Preparing practice data…")).props(
                "role=status data-testid=demo-loading")
            # Admit the browser before creating and seeding the isolated database.
            await client.connected()
            if client.is_deleted:
                return
            try:
                await _DemoPage(registry, owner, client).start()
            finally:
                if not loading.is_deleted:
                    loading.delete()

    cleanup_task = [None]
    async def expire_loop():
        while True:
            await asyncio.sleep(15)
            await run.io_bound(registry.expire)
    async def start_cleanup():
        cleanup_task[0] = asyncio.create_task(expire_loop(), name="local-demo-expiry")
    async def stop_cleanup():
        task_error = None
        if cleanup_task[0] is not None:
            cleanup_task[0].cancel()
            try:
                await cleanup_task[0]
            except asyncio.CancelledError:
                pass
            except Exception as error:
                task_error = error
        # NiceGUI's worker helper skips callbacks once the app is stopping.
        # Shutdown must still await the actual workspace cleanup.
        result = await asyncio.to_thread(registry.close)
        if not result["cleanupComplete"]:
            raise RuntimeError("Local Demo cleanup incomplete; retain its owned artifacts for review.") from task_error
        if task_error is not None:
            raise RuntimeError("Local Demo expiry worker failed; cleanup result was collected.") from task_error
    app.on_startup(start_cleanup)
    app.on_shutdown(stop_cleanup)
