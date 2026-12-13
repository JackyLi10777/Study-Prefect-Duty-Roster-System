"""Explicit transfer authorization, separate from verified-owner completion."""
from nicegui_app.ui.date_display import history_time_text
from nicegui_app.ui.person_labels import person_options
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.backup_presentation import backup_label
from datetime import datetime, timezone
from uuid import uuid4
from copy import deepcopy
from nicegui import ui, run
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.account_mutation import AccountMutation
from nicegui_app.ui.account_mutation_receipts import transfer_receipt_matches


@ui.page("/members/security/transfers")
async def login_transfer_page():
    with surface(L("登入綁定轉移", "Transfer a login binding")) as protected:
        ui.label(L("登入綁定轉移", "Transfer a login binding")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        if not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L("系統管理", "System administration"), "/members/security/manage").classes("min-h-11")
        try:
            portal = get_member_portal()
            security, service = portal.security(), portal.login_transfer()
            accounts = await run.io_bound(security.accounts)
        except Exception:
            if protected.is_deleted:
                return
            ui.label(L("需要獨立授予的 System Administrator 權限。", "A separate System Administrator grant is required.")).props("role=alert data-testid=transfer-denied")
            return
        if protected.is_deleted:
            return
        ui.label(L("先核對並停用舊登入，再由持有人取得新驗證並確認轉移。只移動這個登入，不移動當值、義務或合併權限。",
            "Review and disable the old login first. Its holder must then obtain new verification and confirm the transfer. Only this login moves; duties, obligations and privileges are not combined."))
        state = {"review": None, "command": None, "generation": 0, "searchGeneration": 0,
            "busy": False, "loading": True, "page": 1, "hasNext": len(accounts) == 20}
        status = ui.label().props("role=status aria-live=polite data-testid=transfer-status").style("overflow-wrap:anywhere")
        choices = {row["id"]: row for row in accounts}

        def account_names():
            return person_options((key, row["name"], "") for key, row in choices.items())

        labels = account_names()

        def terminal():
            state["generation"] += 1
            state["searchGeneration"] += 1
        mutation = AccountMutation(protected, status, test_id="transfer",
            describe=lambda result: (L("已取消；登入仍停用。", "Cancelled; login remains disabled.")
                if result["status"] == "cancelled" else L("轉移已準備，尚未轉移綁定。持有人可重新驗證的時間為 ",
                "Transfer prepared, binding not yet moved. The holder can verify again from ")
                + history_time_text(datetime.fromtimestamp(result["verificationNotBefore"], timezone.utc), seconds=True))
                + " · " + backup_label(result, L("備份已核對", "Backup verified"), L("備份待修復", "Backup repair pending")),
            describe_details=lambda result: L("指令編號 ", "Command ID ") + result["commandId"],
            validator=transfer_receipt_matches, on_terminal=terminal, on_idle=lambda: sync())

        def sync():
            if not mutation.alive() or state["loading"]:
                return
            locked = state["busy"] or mutation.busy or mutation.unresolved()
            for control in controls:
                if not control.is_deleted:
                    control.set_enabled(not locked)
            previous.set_enabled(not locked and state["page"] > 1)
            following.set_enabled(not locked and state["hasNext"])
            review_button.set_enabled(not locked and not mutation.blocked())
            submit.set_enabled(bool(not locked and not mutation.blocked() and state["review"] and consent.value))

        def changed():
            if not mutation.alive() or state["loading"]:
                return
            state.update(review=None, command=None)
            state["generation"] += 1
            consent.set_value(False)
            submit.disable()
            ui_summary.set_text("")
            account_details.set_value(False)
            account_details.set_visibility(False)
            account_identifiers.set_text("")
            if mutation.unresolved():
                mutation.note("")

        async def search(page=1):
            if not mutation.alive() or state["busy"] or mutation.busy or mutation.unresolved():
                return
            state["searchGeneration"] += 1
            generation, term = state["searchGeneration"], query.value or ""
            try:
                rows = await run.io_bound(lambda: security.accounts(query=term, page=page))
                if (not mutation.alive() or generation != state["searchGeneration"]
                        or (query.value or "") != term or mutation.busy or mutation.unresolved()):
                    return
                selected = {key: value for key, value in choices.items() if key in (source.value, target.value)}
                choices.clear()
                choices.update({**selected, **{row["id"]: row for row in rows}})
                labels.clear()
                labels.update(account_names())
                state["loading"] = True
                try:
                    source.set_options(labels, value=source.value)
                    target.set_options(labels, value=target.value)
                finally:
                    state["loading"] = False
                state.update(page=page, hasNext=len(rows) == 20)
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and generation == state["searchGeneration"]:
                    mutation.note(L("搜尋失敗，選擇已保留。", "Search failed; selections retained."))
            finally:
                sync()

        async def select_source():
            if not mutation.alive() or state["loading"]:
                return
            if state["busy"] or mutation.busy or mutation.unresolved():
                mutation.note("")
                return
            changed()
            state["loading"] = True
            try:
                logins.set_options({}, value=None)
            finally:
                state["loading"] = False
            generation, selected = state["generation"], source.value
            if not selected:
                return
            try:
                data = await run.io_bound(lambda: security.account(selected))
                if not mutation.alive() or state["generation"] != generation or source.value != selected:
                    return
                if data["id"] != selected:
                    raise ValueError("Source account projection does not match")
                state["loading"] = True
                try:
                    logins.set_options({row["id"]: row["email"] for row in data["logins"] if row["bound"] and row["verified"]}, value=None)
                finally:
                    state["loading"] = False
                mutation.projection_loaded()
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and state["generation"] == generation:
                    mutation.note(L("無法載入登入身份，請重新選擇。", "Unable to load identities; select again."))
            finally:
                sync()

        async def preview():
            if (not mutation.alive() or state["busy"] or mutation.blocked()
                    or not logins.value or not source.value or not target.value or action.value not in {"prepare", "cancel"}):
                return
            state["busy"] = True
            generation = state["generation"]
            login_id, source_id, target_id, cancel = logins.value, source.value, target.value, action.value == "cancel"
            sync()
            try:
                review = await run.io_bound(lambda: service.preview(login_id, target_id, cancel=cancel))
                if not mutation.alive() or state["generation"] != generation:
                    return
                if (review["loginId"] != login_id or review["source"]["id"] != source_id
                        or review["destination"]["id"] != target_id or review["cancel"] is not cancel
                        or review["freshVerificationRequired"] is not (not cancel)
                        or review["credentialsAndPrivilegesNotCombined"] is not True):
                    raise ValueError("Transfer review does not match the captured intent")
                state.update(review=deepcopy(review), command="binding-transfer:" + uuid4().hex)
                mutation.note(L("已核對：取消後登入仍停用，綁定保留。", "Reviewed: cancellation keeps login disabled and retains its binding.") if cancel else
                    L("已核對：舊登入立即停用；完成新驗證前，目的帳戶不取得這個登入。", "Reviewed: old login is disabled immediately; the destination gains this login only after new verification."))
                destination = review["destination"]
                grants = {"system_administrator": L("系統管理員", "System administrator"),
                          "teacher_attendance_exception": L("老師出席例外處理", "Teacher attendance exceptions")}
                rights = [L("成員", "Member") if destination["authority"] == "member" else "Head"]
                rights.extend(grants[grant] for grant, _, enabled in destination["grants"] if enabled)
                ui_summary.set_text(f"{labels[source_id]} → {labels[target_id]} · " +
                    L("目的帳戶權限", "Destination permissions") + " · " + L("、", ", ").join(rights))
                account_identifiers.set_text(L("原帳戶 ", "Source ") + choices[source_id]["personId"] + "\n" +
                    L("目的帳戶 ", "Destination ") + choices[target_id]["personId"])
                account_details.set_value(False)
                account_details.set_visibility(True)
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and state["generation"] == generation:
                    mutation.note(L("未能核對。請檢查目的帳戶、待處理轉移及最後管理員存取權。",
                        "Review failed. Check the destination, pending transfer and last usable administrator access."))
            finally:
                state["busy"] = False
                sync()

        async def apply():
            if not mutation.alive() or state["busy"] or mutation.blocked() or not state["review"] or not consent.value:
                return
            captured = deepcopy(state["review"])
            if (source.value != captured["source"]["id"] or logins.value != captured["loginId"]
                    or target.value != captured["destination"]["id"] or (action.value == "cancel") is not captured["cancel"]):
                changed()
                mutation.note(L("內容已改變，請重新核對。", "Input changed; review it again."))
                return
            selected_reason, command = reason.value or "", state["command"]
            captured_generation = state["generation"]
            state["busy"] = True
            sync()

            async def presented(result):
                data = await run.io_bound(lambda: security.account(captured["source"]["id"]))
                if not mutation.alive():
                    return
                if (data["id"] != captured["source"]["id"] or type(data["version"]) is not int
                        or data["version"] < captured["source"]["version"] + 1):
                    raise ValueError("Current source account readback regressed")
                if state["generation"] != captured_generation:
                    mutation.projection_loaded()
                    return
                # Only fresh service state may update the editor after replay.
                state.update(review=None, command=None)
                state["loading"] = True
                try:
                    if source.value == data["id"]:
                        logins.set_options({row["id"]: row["email"] for row in data["logins"] if row["bound"] and row["verified"]}, value=None)
                    consent.set_value(False)
                finally:
                    state["loading"] = False
                mutation.projection_loaded()
            try:
                await mutation.submit(service.apply, (captured["loginId"], captured["destination"]["id"]),
                    dict(fingerprint=captured["fingerprint"], confirmed=True, command_id=command,
                        reason=selected_reason, cancel=captured["cancel"]),
                    expected={"kind": "transfer", "review": captured}, after=presented, result_path=None)
            finally:
                state["busy"] = False
                sync()

        query = ui.input(L("搜尋姓名", "Search names")).classes("w-full").props("data-sy-browse-only")
        attach_suggestions(query, lambda term: [row["name"] for row in security.accounts(query=term)],
            active=lambda: mutation.alive() and not state["busy"] and not mutation.navigation_locked())
        search_button = ui.button(L("搜尋帳戶", "Search accounts"), on_click=lambda: search()).props("outline")
        with ui.row().classes("gap-2"):
            previous = ui.button(L("上一頁", "Previous"), on_click=lambda: search(state["page"]-1)).props("flat")
            following = ui.button(L("下一頁", "Next"), on_click=lambda: search(state["page"]+1)).props("flat")
        source = ui.select(labels, label=L("原帳戶", "Source account"), with_input=True, on_change=select_source).classes("sy-choice-wrap w-full").props("data-testid=transfer-source data-sy-browse-only", remove="hide-selected fill-input")
        logins = ui.select({}, label=L("已驗證登入", "Verified login"), on_change=changed).classes("w-full").props("data-testid=transfer-login data-sy-browse-only")
        target = ui.select(labels, label=L("目的帳戶", "Destination account"), with_input=True, on_change=changed).classes("sy-choice-wrap w-full").props("data-testid=transfer-target", remove="hide-selected fill-input")
        action = ui.radio({"prepare": L("準備轉移", "Prepare transfer"), "cancel": L("取消待處理轉移", "Cancel pending transfer")}, on_change=changed)
        reason = ui.textarea(L("原因（選填）", "Reason (optional)"), on_change=changed).classes("w-full")
        ui_summary = ui.label().style("overflow-wrap:anywhere")
        with ui.expansion(L("核對兩人的識別碼", "Check both person IDs")).classes("w-full") as account_details:
            account_identifiers = ui.label().classes("whitespace-pre-wrap text-sm").style("overflow-wrap:anywhere")
        account_details.set_visibility(False)
        review_button = ui.button(L("核對轉移", "Review transfer"), on_click=preview).props("outline data-testid=transfer-review")
        consent = ui.checkbox(L("確認此登入轉移及存取權影響", "I confirm this login transfer and its access impact"), on_change=lambda: sync()).props("data-testid=transfer-confirm")
        submit = ui.button(L("確認提交", "Confirm transfer action"), on_click=apply).props("data-testid=transfer-submit")
        controls = (query, search_button, previous, following, source, target, logins, action, reason, consent, review_button, submit)
        state["loading"] = False
        sync()
