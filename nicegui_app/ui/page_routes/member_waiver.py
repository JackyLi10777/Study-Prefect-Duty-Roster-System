"""Explicit bilateral waiver of a real obligation; no counterpart guessing."""
from uuid import uuid4
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.inbox_navigation import InboxOrigin, inbox_task_link, inbox_submission_options
from .member_exchanges import proposal_view, status_label


@ui.page("/members/reciprocal/{identity}/waiver")
async def waiver(identity: str):
    with surface(L("商議豁免補當值", "Propose a return-cover waiver")) as protected:
        inbox = InboxOrigin.from_task()
        receipt = ui.label().props("role=status aria-live=polite data-testid=waiver-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value.get("proposal", {}).get("kind")), test_id="waiver", concise=True, retry_backup=True, receipt_feedback=True)
        result_options = inbox_submission_options(inbox, mutation)
        inbox_task_link(inbox, L("返回補當值紀錄", "Back to obligation"), "/members/reciprocal/"+identity)
        ui.label(L("商議豁免補當值", "Propose a return-cover waiver")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        try:
            portal = get_member_portal()
            current = await run.io_bound(lambda: portal.reciprocal_obligation(identity))
            preview = await run.io_bound(lambda: portal.preview_reciprocal_waiver(identity, expected_version=current["version"]))
            if not mutation.alive():
                return
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            if not mutation.alive():
                return
            ui.label(L("暫時無法申請豁免補當值。請返回核對最新進度及 Head 的設定。", "Waiver unavailable; review the latest obligation and Head setup.")).props("role=alert")
            return
        preview_body = ui.column().classes("w-full gap-2")
        with preview_body:
            proposal_view(preview)
        reason = ui.textarea(L("豁免原因（雙方及 Head 可見，必填）", "Waiver reason (visible to both parties and Head; required)")).props("autogrow maxlength=1000 data-testid=waiver-reason").classes("w-full")
        consent = ui.checkbox(L("我同意豁免這次補當值，並邀請對方確認", "I consent to waive only this obligation and invite the counterpart"), value=False).classes("min-h-11").props("data-testid=waiver-consent")
        busy, pending = False, None
        def changed():
            nonlocal pending
            if not busy and mutation.alive():
                pending = None
                consent.set_value(False)
        async def refresh():
            nonlocal busy, current, preview, pending
            if busy or mutation.blocked():
                return
            busy = True
            for element in (reason, consent, button, refresh_button):
                element.disable()
            preview = pending = None
            consent.set_value(False)
            preview_body.clear()
            try:
                latest = await run.io_bound(lambda: portal.reciprocal_obligation(identity))
                reviewed = await run.io_bound(lambda: portal.preview_reciprocal_waiver(identity, expected_version=latest["version"]))
                if not mutation.alive():
                    return
                with preview_body:
                    proposal_view(reviewed)
                current, preview = latest, reviewed
                mutation.note(L("核對內容已更新；原因保留，尚未提交。", "Review updated; reason retained, not submitted."))
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("暫時無法再次申請。已保留原因，請查看最新的補當值進度。", "Cannot re-propose currently; reason retained, review the latest obligation."))
            finally:
                busy = False
                if preview is None:
                    mutation.controls((reason, refresh_button), submit=(refresh_button,))
                else:
                    mutation.controls((reason, consent, button, refresh_button), submit=(button, refresh_button, consent))
        async def submit():
            nonlocal busy, pending
            if busy or preview is None or mutation.blocked():
                return
            if not (reason.value or "").strip() or consent.value is not True:
                receipt.set_text(L("請填寫原因並明確確認。", "Provide a reason and explicitly confirm."))
                return
            busy = True
            pending = pending or "waiver-submit:"+uuid4().hex
            for element in (reason, consent, button, refresh_button):
                element.disable()
            try:
                await mutation.submit(portal.submit_reciprocal_waiver, (identity,), dict(
                    expected_version=current["version"], preview_fingerprint=preview["fingerprint"],
                    request_reason=reason.value, confirmed=True, command_id=pending),
                    expected={"kind": "submission", "proposal": preview},
                    **result_options)
            finally:
                busy = False
                mutation.controls((reason, consent, button, refresh_button), submit=(button, refresh_button, consent))
            if mutation.did_not_commit():
                pending = None
                consent.set_value(False)
                await refresh()

        reason.on_value_change(lambda _: changed())
        button = ui.button(L("確認並邀請對方", "Confirm and invite counterpart"), on_click=submit).classes("min-h-11").props("data-testid=waiver-submit")
        refresh_button = ui.button(L("重新核對補當值安排及規則", "Refresh obligation and policy review"), on_click=refresh).props("flat data-testid=waiver-refresh").classes("min-h-11")
