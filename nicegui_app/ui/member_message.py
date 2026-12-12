"""Reviewable bilingual message copy and an explicit user-gesture hand-off."""
from urllib.parse import quote, urlsplit

from nicegui import run
from nicegui.element import Element
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.business_labels import display_business_name
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.date_display import date_range_text


def request_message(draft, origin, *, english=False):
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Configure the canonical HTTPS website origin.")
    link = origin.rstrip("/") + draft["href"]
    def duty(row):
        post = (row.get('postLabelZh') if not english else None) or row.get('postLabel') or display_business_name(row['post'])
        return f"{date_range_text(row['date'], row['date'], language='en' if english else 'zh-HK')} {row['serviceStart']}–{row['serviceEnd']} — {post} #{row['seatIndex']} · {row['room'] or '—'}"
    first = duty(draft["before"][0])
    if draft["kind"] == "ONE_WAY_COVER":
        text = (f"Hi {draft['recipient']}, could you cover this one Study Prefect duty without a return duty?\n{first}\n\n"
                f"Please review and accept or decline the exact one-way request on Service Weave:\n{link}\n\nThe duty remains mine until it takes effect on the website." if english else
                f"{draft['recipient']}，你好！這次當值可以請你代崗嗎？這次毋須補當值。\n{first}\n\n請在服事經緯核對並同意或拒絕：\n{link}\n\n安排在網站生效前，這次當值仍是我的責任。")
    elif draft["kind"] == "RECIPROCAL_COVER":
        text = (f"Hi {draft['recipient']}, could you cover my Study Prefect duty?\n{first}\n\n"
                "I've submitted a cover-and-return request on Service Weave. I would owe the return duty described in that request; please review the terms and accept or decline:\n"
                f"{link}\n\nThe duty remains my responsibility until the arrangement takes effect on the website. Thanks!" if english else
                f"{draft['recipient']}，你好！這次當值可以請你代崗嗎？\n{first}\n\n我已在服事經緯提交代崗申請。代崗生效後，我會按約定條件替你補當值。請登入學校帳戶核對條件，再選擇同意或拒絕：\n{link}\n\n安排在網站生效前，這次當值仍是我的責任。謝謝！")
    else:
        second = duty(draft["before"][1])
        text = (f"Hi {draft['recipient']}, could we swap our Study Prefect duties? I've submitted a request on Service Weave for you to review.\n\n"
                f"If we swap:\nYou would take: {first}\nI would take: {second}\n\nPlease sign in with your school email to accept or decline:\n{link}\n\n"
                "Our current duties remain unchanged until the swap takes effect on the website. Thanks!" if english else
                f"{draft['recipient']}，你好！可以跟我互調當值嗎？我已在服事經緯提交申請，等候你核對。\n\n如互調：\n你將負責：{first}\n我將負責：{second}\n\n請用學校信箱登入，同意或拒絕：\n{link}\n\n互調在網站生效前，各自的原有當值不變。謝謝！")
    number = draft["contact"]["number"]
    return {"text": text, "url": f"https://wa.me/{number}?text={quote(text, safe='')}" if number else None,
            "recipient": draft["recipient"], "contactStatus": draft["contact"]["status"]}


class MemberMessage(Element, component="member_message.js"):
    def __init__(self, portal, identity, *, on_denied):
        super().__init__()
        self._props["labels"] = {key: L(zh, en) for key, zh, en in (
            ("prepare", "核對並準備提醒訊息", "Review and prepare reminder"),
            ("open", "在 WhatsApp 提醒", "Remind on WhatsApp"), ("copy", "複製訊息", "Copy message"),
            ("draft", "訊息草稿（不會自動傳送）", "Message draft (not sent automatically)"),
            ("copied", "已複製；尚未傳送。", "Copied; not sent."),
            ("fallback", "無法複製；請選取以下文字手動複製。", "Clipboard unavailable; select the text below and copy manually."),
            ("mapping", "通訊錄未有唯一有效的國際電話對應。可複製訊息，並請管理者按人員 ID 核對通訊錄。", "No unique valid international contact mapping. Copy the message and ask the directory maintainer to check this person's ID mapping."),
            ("unavailable", "申請狀態已改變或未能核對；請重新載入查看。沒有傳送訊息或更改當值。", "Request changed or could not be verified. Reload to review; nothing was sent or changed."),
            ("review", "WhatsApp 回覆不等於網站同意；請在網站核對申請結果。", "A WhatsApp reply is not website consent. Check the request outcome on the website."),
        )}
        async def prepare(event):
            if not isinstance(event.args, dict) or type(event.args.get("sequence")) is not int:
                return
            sequence = event.args["sequence"]
            try:
                value = await run.io_bound(lambda: portal.prepare_exchange_reminder(identity))
                if value["available"]:
                    from nicegui_app.config import CANONICAL_PUBLIC_URL
                    value = request_message(value, CANONICAL_PUBLIC_URL, english=current_locale() == "en")
                else:
                    from nicegui_app.ui.page_routes.member_exchanges import status_label
                    value = {"blocked": status_label(value["status"])} if value["status"] != "UNSUPPORTED_REMINDER" else None
                if not self.is_deleted:
                    self.run_method("receive", sequence, value)
            except PermissionError:
                on_denied()
            except Exception:
                if not self.is_deleted:
                    self.run_method("receive", sequence, None)
        self.on("prepare", prepare)
