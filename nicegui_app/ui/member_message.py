"""Reviewable bilingual message copy and an explicit user-gesture hand-off."""
from urllib.parse import quote

from nicegui import run
from nicegui.element import Element
from nicegui_app.services.member_communications import REMINDER_KINDS, configured_member_origin, public_member_origin
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.i18n import current_locale


def request_message(draft, origin, *, english=False):
    """Keep the proposed duties and the decision inside the signed-in site."""
    website = public_member_origin(origin) if origin is not None else None
    request = {
        "DIRECT": ("我已在服事經緯提出互調申請。", "I’ve requested a duty swap on Service Weave."),
        "ONE_WAY_COVER": ("我已在服事經緯提出代崗申請，今次毋須補當值。",
                          "I’ve asked you to cover my duty on Service Weave, with no return duty."),
        "RECIPROCAL_COVER": ("我已在服事經緯提出代崗申請，之後由我補當值。",
                             "I’ve requested cover on Service Weave. I’ll cover a duty for you in return."),
        "RECIPROCAL_RETURN": ("我已在服事經緯提出補當值安排。", "I’ve proposed a return duty on Service Weave."),
        "DRAFT_RECIPROCAL_RETURN": ("我已在服事經緯提出補當值安排，仍待更表發布。",
                                    "I’ve proposed a return duty for a draft roster on Service Weave."),
        "RECIPROCAL_RECONFIRM": ("我已在服事經緯請你重新確認補當值安排。",
                                 "I’ve asked you to reconfirm a return duty on Service Weave."),
    }[draft["kind"]][english]
    text = request + (" Please sign in to review it and accept or decline." if english else "請登入查看，選擇同意或不同意。")
    if website:
        text += "\n" + website + draft["href"]
    number = draft["contact"]["number"]
    return {"text": text, "url": f"https://wa.me/{number}?text={quote(text, safe='')}" if number else None,
            "recipient": draft["recipient"], "contactStatus": draft["contact"]["status"]}


def show_request_reminder(portal, result, mutation):
    if result["status"] == "WAITING_RECIPIENT" and result["proposal"].get("kind", "DIRECT") in REMINDER_KINDS:
        MemberMessage(portal, result["id"], on_denied=mutation.deny).classes("w-full")


class MemberMessage(Element, component="member_message.js"):
    def __init__(self, portal, identity, *, on_denied):
        super().__init__()
        self._props["labels"] = {key: L(zh, en) for key, zh, en in (
            ("prepare", "用 WhatsApp 提醒", "Remind on WhatsApp"),
            ("working", "正在核對申請…", "Checking the request…"),
            ("open", "開啟 WhatsApp", "Open WhatsApp"),
            ("choose", "選擇收件人", "Choose recipient"),
            ("copy", "複製訊息", "Copy message"),
            ("draft", "提醒訊息", "Message"),
            ("copied", "已複製訊息，可貼到 WhatsApp。", "Copied. Paste the message in WhatsApp."),
            ("fallback", "請複製已選取的文字。", "Copy the selected text."),
            ("mapping", "請自行選擇對方，或複製訊息。", "Choose the recipient yourself or copy the message."),
            ("unavailable", "未能核對這項申請，請重新查看。", "Check the request again before sending a reminder."),
            ("review", "對方須在網站回覆。", "They must reply on the website."),
            ("close", "收起", "Close"),
        )}
        async def prepare(event):
            if not isinstance(event.args, dict) or type(event.args.get("sequence")) is not int:
                return
            sequence = event.args["sequence"]
            try:
                value = await run.io_bound(lambda: portal.prepare_exchange_reminder(identity))
                if value["available"]:
                    value = request_message(value, configured_member_origin(), english=current_locale() == "en")
                else:
                    from nicegui_app.ui.page_routes.member_exchanges import status_label
                    value = {"blocked": status_label(value["status"])} if value["status"] != "UNSUPPORTED_REMINDER" else None
                if not self.is_deleted:
                    self.run_method("receive", sequence, value)
            except PermissionError:
                on_denied()
            except (OSError, ValueError, RuntimeError):
                if not self.is_deleted:
                    self.run_method("receive", sequence, None)
        self.on("prepare", prepare)
