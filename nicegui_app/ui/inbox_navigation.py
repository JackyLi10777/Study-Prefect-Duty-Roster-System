"""Bounded view state for links between the inbox and its existing task pages."""
from dataclasses import dataclass
import re
from urllib.parse import urlencode

from nicegui import run, ui
from nicegui_app.services.member_notifications import notification_anchor
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.navigation import navigate_to
from nicegui_app.ui.trial_navigation import guarded_navigation_link, navigate_with_page_guard


VIEWS = frozenset(("unread", "all", "needs_action", "archived"))
MAX_PAGE = 2**31 - 1
_FOCUS = re.compile(r"[a-f0-9]{24}-(?:action|detail)")
_POSITION = re.compile(r"(?:[0-9]|1[0-9])")
_ID = r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}"
_TASK = re.compile(rf"/members/(?:(?:head/)?exchanges/{_ID}|exchanges/{_ID}/reversal|"
                   rf"reciprocal/{_ID}(?:/(?:return|confirm-return|planning|waiver|reversal))?|"
                   rf"head/reciprocal/{_ID}(?:/planning)?|head/availability/requests/{_ID})")


def _page(value):
    if type(value) is str and 1 <= len(value) <= 10 and value.isascii() and value.isdecimal():
        page = int(value)
        if 1 <= page <= MAX_PAGE:
            return page
    return 1


def inbox_focus(item, control):
    return notification_anchor(item) + "-" + control


@dataclass(frozen=True)
class InboxOrigin:
    view: str
    order: str
    page: int
    focus: str = ""
    position: int | None = None

    @classmethod
    def from_inbox(cls, params):
        view = params.get("view", "unread")
        if view not in VIEWS:
            view = "unread"
        order = "deadline" if view == "needs_action" and params.get("order") == "deadline" else "latest"
        focus = params.get("focus", "")
        focus = focus if _FOCUS.fullmatch(focus) else ""
        position = params.get("position", "")
        return cls(view, order, _page(params.get("page")), focus,
                   int(position) if view == "needs_action" and focus and _POSITION.fullmatch(position) else None)

    @classmethod
    def from_task(cls, request=None):
        if request is None:
            request = ui.context.client.request
        if request is None or not _TASK.fullmatch(request.url.path):
            return None
        values = request.query_params.getlist("inbox")
        if len(values) != 1 or len(values[0]) > 80:
            return None
        parts = values[0].split(".")
        if len(parts) not in (4, 5):
            return None
        view, order, page, focus = parts[:4]
        position = None
        if len(parts) == 5:
            if _POSITION.fullmatch(parts[4]) is None:
                return None
            position = int(parts[4])
        if (view not in VIEWS or order not in {"latest", "deadline"} or order == "deadline" and view != "needs_action"
                or str(_page(page)) != page or not _FOCUS.fullmatch(focus)):
            return None
        return cls(view, order, int(page), focus, position)

    def href(self, *, focus=False):
        params = {"view": self.view, "page": self.page}
        if self.order == "deadline":
            params["order"] = self.order
        if focus and self.focus:
            params["focus"] = self.focus
            if self.position is not None and self.view == "needs_action":
                params["position"] = self.position
        return "/members/notifications?" + urlencode(params)

    def task(self, path):
        if not _TASK.fullmatch(path):
            return path
        token = f"{self.view}.{self.order}.{self.page}.{self.focus}"
        if self.position is not None:
            token += f".{self.position}"
        return path + "?" + urlencode({"inbox": token})


def inbox_task_allowed(path):
    return type(path) is str and _TASK.fullmatch(path) is not None


def inbox_task_link(origin, label, path):
    link = ui.link(label, origin.task(path) if origin else path)
    return guarded_navigation_link(link) if origin else link


def render_inbox_receipt_return(origin, receipt, *, picture_guide=False):
    if origin is None or receipt.get("backupStatus") == "pending":
        return
    proposal = receipt.get("proposal") or {}
    _render_inbox_return(origin, (receipt.get("id"), receipt.get("requestId"),
        proposal.get("obligationId"), proposal.get("originalRequestId")), L("處理下一項", "Open next task"))
    if picture_guide and origin.view == "needs_action":
        from nicegui_app.ui.picture_guide import picture_guide_button
        picture_guide_button("status", only="guide-member-receipt")


def render_empty_return_inbox(origin, candidates, *, available):
    if (origin is None or candidates.get("blockedReason") or candidates["items"]
            or type(candidates["total"]) is not int or candidates["total"] != 0):
        return
    _render_inbox_return(origin, (), L("暫留此項，處理下一項", "Leave this open and go to the next task"),
        available=available)


def _render_inbox_return(origin, related, next_label, *, available=lambda: True):
    guarded_navigation_link(ui.link(L("返回原通知檢視", "Back to this inbox view"),
        origin.href(focus=True)).classes("min-h-11").props("hidden data-inbox-receipt-return data-trial-return-link"))
    if origin.view != "needs_action" or origin.position is None:
        return
    request = ui.context.client.request
    excluded = frozenset(value for value in (*request.url.path.split("/"), *related)
        if isinstance(value, str) and re.fullmatch(_ID, value))

    with ui.element("div").props(f'hidden data-inbox-receipt-next="{origin.href(focus=True)}"'):
        async def next_action():
            if not button.enabled or not available():
                return
            button.disable()
            try:
                if (await ui.run_javascript("window.__syHasInboxOrigin?.() === true") is not True
                        or button.is_deleted or not available()):
                    return
                from nicegui_app.runtime import get_member_portal
                portal = get_member_portal()
                result = await run.io_bound(portal.next_notification_action, view=origin.view, order=origin.order,
                    page=origin.page, position=origin.position, anchor=origin.focus.split("-", 1)[0], excluded=excluded)
                if button.is_deleted or not available():
                    return
                if result is None:
                    status.set_text(L("此檢視從原通知位置起，已無可接續的待辦。",
                        "There are no more actionable items from the original position in this view."))
                    return
                if not inbox_task_allowed(result["href"]):
                    raise ValueError("This task is not in the inbox navigation allowlist.")
                target = InboxOrigin(origin.view, origin.order, result["page"], result["anchor"] + "-action", result["position"])
                status.set_text("")
                await navigate_with_page_guard(target.task(result["href"]), inbox_next=True)
            except PermissionError:
                if not status.is_deleted:
                    status.set_text(L("目前無權讀取此待辦。", "This task cannot be read with the current access."))
            except Exception:
                if not status.is_deleted:
                    status.set_text(L("未能核對下一項；可重試或返回原通知。",
                        "The next task could not be checked. Retry or return to the original inbox."))
            finally:
                if not button.is_deleted:
                    button.enable()

        button = ui.button(next_label, on_click=next_action).props("flat type=button").classes("min-h-11")
        status = ui.label().props("role=status aria-live=polite")


def open_exchange_result(result):
    if result["backupStatus"] != "pending":
        navigate_to("/members/exchanges/" + result["id"])


def inbox_submission_options(inbox, mutation):
    if inbox:
        guarded_navigation_link(mutation.result_link)
        # Keep the settled receipt here until the member chooses their next step.
        with mutation.receipt.parent_slot:
            return_area = ui.row()

        def settled(result):
            if result["backupStatus"] != "pending":
                ui.run_javascript("document.body.dataset.syFormDirty = 'false'")
                return_area.clear()
                with return_area:
                    if result["status"] == "WAITING_RECIPIENT":
                        from nicegui_app.ui.member_message import show_request_reminder
                        from nicegui_app.runtime import get_member_portal
                        show_request_reminder(get_member_portal(), result, mutation)
                    render_inbox_receipt_return(inbox, result, picture_guide=True)

        return {"result_path": lambda identity: inbox.task("/members/exchanges/" + identity), "after": settled}
    return {"after": open_exchange_result}
