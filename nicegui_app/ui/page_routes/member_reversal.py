"""Review actual restoration, keep local intent on failure, require new consent."""
from uuid import uuid4
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_exchange_workbench import timed_proposal
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.inbox_navigation import InboxOrigin, inbox_task_link, inbox_submission_options
from .member_exchanges import proposal_view, weekday_checkbox, status_label


@ui.page("/members/exchanges/{identity}/reversal")
async def reversal(identity: str):
    await render_reversal(identity)


@ui.page("/members/reciprocal/{identity}/reversal")
async def obligation_reversal(identity: str):
    await render_reversal(identity, obligation=True)


async def render_reversal(identity, *, obligation=False):
    with surface(L("商議恢復原安排", "Propose restoration")) as protected:
        inbox = InboxOrigin.from_task()
        receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=reversal-receipt")
        mutation = MemberMutation(protected, receipt, describe=lambda value: status_label(value["status"], value.get("proposal", {}).get("kind")), test_id="reversal", concise=True, retry_backup=True, receipt_feedback=True)
        client = ui.context.client
        result_options = inbox_submission_options(inbox, mutation)
        inbox_task_link(inbox, L("返回補當值紀錄", "Back to current obligation") if obligation else L("返回原申請", "Back to original request"),
            ("/members/reciprocal/" if obligation else "/members/exchanges/")+identity)
        ui.label(L("商議恢復原安排", "Propose restoration")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        def context(portal):
            if obligation:
                item = portal.reciprocal_obligation(identity)
                return {"version": item["originalRequestVersion"]}
            return portal.exchange_request(identity)
        try:
            portal = get_member_portal()
            current = await run.io_bound(lambda: context(portal))
            preview, zone = await timed_proposal(portal, lambda: portal.preview_exchange_reversal(identity, expected_version=current["version"]))
            if not mutation.alive():
                return
        except PermissionError:
            mutation.deny()
            return
        except Exception:
            if not mutation.alive():
                return
            ui.label(L("目前不能恢復：可能已開始當值、安排有變、已有處理中的提案，或 Head 設定未完成。請返回原申請核對。",
                "Restoration is unavailable: duties may have started, arrangements changed, another proposal exists, or Head setup is incomplete. Review the original request.")).props("role=alert")
            return
        if preview.get("ownershipVersion"):
            ui.label(L("此提案使用已更正的目前當事人，必須重新取得雙方同意；原申請、歷史同意及發布文件不變。",
                "This proposal uses the corrected current parties and needs fresh consent from both. Original requests, consent and publication documents remain unchanged.")).props("data-testid=reversal-current-owners")
        body = ui.column().classes("w-full gap-2").props("data-testid=reversal-preview")
        with body:
            proposal_view(preview, timezone=zone)
            one_off = weekday_checkbox(preview, "applicant")
        reason = ui.textarea(L("恢復原因（雙方及 Head 可見，必填）", "Restoration reason (both parties and Head; required)")).props("autogrow maxlength=1000 data-testid=reversal-reason").classes("w-full")
        consent = ui.checkbox(L("我明確同意上述恢復結果，並邀請所示當事人確認", "I explicitly consent to this restoration and invite the shown counterpart"), value=False).classes("min-h-11").props("data-testid=reversal-consent")
        busy, pending = False, None
        def controls():
            return [reason, consent, submit_button, refresh_button] + ([one_off] if one_off else [])
        async def refresh():
            nonlocal busy, pending, current, preview, one_off
            if busy or mutation.blocked():
                return
            busy = True
            for item in controls():
                item.disable()
            preview = pending = None
            consent.set_value(False)
            body.clear()
            one_off = None
            try:
                latest = await run.io_bound(lambda: context(portal))
                reviewed, zone = await timed_proposal(portal, lambda: portal.preview_exchange_reversal(identity, expected_version=latest["version"]))
                await client.run_javascript("document.querySelector('[data-testid=reversal-receipt]')?.focus({preventScroll:true})")
                if not mutation.alive():
                    return
                with body:
                    proposal_view(reviewed, timezone=zone)
                    one_off = weekday_checkbox(reviewed, "applicant")
                current, preview = latest, reviewed
                mutation.note(L("核對內容已更新；原因保留，請重新確認。", "Review updated; reason retained. Confirm the new review explicitly."))
            except PermissionError:
                mutation.deny()
            except Exception:
                mutation.note(L("尚未重新取得可恢復安排；原因保留，請核對原申請與目前當值。", "No current restoration available; reason retained. Review the original request and current duties."))
            finally:
                busy = False
                if preview is None:
                    mutation.controls((reason, refresh_button), submit=(refresh_button,))
                else:
                    mutation.controls(controls(), submit=(submit_button, refresh_button, consent))
        async def submit():
            nonlocal busy, pending
            if busy or preview is None or mutation.blocked():
                return
            if not (reason.value or "").strip() or not consent.value or (one_off and not one_off.value):
                receipt.set_text(L("請填寫原因，並明確確認恢復及所需單次例外。", "Provide a reason and explicitly confirm restoration and any required one-off exception."))
                return
            busy = True
            intent = (preview["fingerprint"], reason.value, bool(one_off and one_off.value))
            if pending is None or pending[0] != intent:
                pending = (intent, "restoration-submit:"+uuid4().hex)
            for item in controls():
                item.disable()
            try:
                await mutation.submit(portal.submit_exchange_reversal, (identity,), dict(
                    expected_version=current["version"], preview_fingerprint=preview["fingerprint"],
                    request_reason=reason.value, confirmed=True, command_id=pending[1], one_off_confirmed=intent[2]),
                    expected={"kind": "submission", "proposal": preview},
                    **result_options)
            finally:
                busy = False
                mutation.controls(controls(), submit=(submit_button, refresh_button, consent))
            if mutation.did_not_commit():
                pending = None
                consent.set_value(False)
                if one_off is not None:
                    one_off.set_value(False)
                await refresh()

        def reason_changed():
            if not busy and mutation.alive():
                consent.set_value(False)
        reason.on_value_change(reason_changed)
        submit_button = ui.button(L("確認並邀請對方恢復", "Confirm and invite restoration"), on_click=submit).classes("min-h-11").props("data-testid=reversal-submit")
        refresh_button = ui.button(L("重新核對目前安排", "Refresh current arrangements"), on_click=refresh).props("flat data-testid=reversal-refresh").classes("min-h-11")
