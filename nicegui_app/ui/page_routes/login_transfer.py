"""Explicit transfer authorization, separate from verified-owner completion."""
from nicegui_app.ui.date_display import history_time_text
from nicegui_app.ui.person_labels import person_options
from nicegui_app.ui.search_suggestions import attach_suggestions
from nicegui_app.ui.backup_presentation import backup_label
from datetime import datetime, timezone
from uuid import uuid4
from copy import deepcopy
from nicegui import ui, run
from nicegui_app.ui.workflow_navigation import ChoicePager
from nicegui_app.runtime import get_member_portal
from nicegui_app.services.login_transfer import LoginTransferUnavailable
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
            account_page = await run.io_bound(security.accounts, with_page=True)
            accounts = account_page["items"]
        except Exception:
            if protected.is_deleted:
                return
            ui.label(L("只有現任 Head 可使用此功能。", "Only a current Head can use this feature.")).props("role=alert data-testid=transfer-denied")
            return
        if protected.is_deleted:
            return
        ui.label(L("只轉移登入方式。當值、補當值及權限仍屬原來的帳戶。",
            "Only the sign-in moves. Duties, return duties and permissions stay with their original accounts."))
        state = {"review": None, "command": None, "generation": 0, "searchGeneration": 0,
            "busy": False, "loading": True}
        choices = {row["id"]: row for row in accounts}

        def account_names():
            return person_options((key, row["name"], row["className"]) for key, row in choices.items())

        labels = account_names()

        def terminal():
            state["generation"] += 1
            state["searchGeneration"] += 1

        def sync():
            if not mutation.alive() or state["loading"]:
                return
            locked = state["busy"] or mutation.navigation_locked()
            for control in controls:
                if not control.is_deleted:
                    control.set_enabled(not locked)
            pager.set_enabled(not locked)
            reviewed = state["review"] is not None
            complete = bool(source.value and logins.value and target.value and action.value in {"prepare", "cancel"})
            review_button.set_enabled(not locked and not mutation.blocked() and complete)
            ui_summary.set_visibility(reviewed)
            account_details.set_visibility(reviewed)
            consent.set_visibility(reviewed)
            submit.set_visibility(reviewed)
            submit.set_enabled(bool(not locked and not mutation.blocked() and reviewed and consent.value))

        def changed():
            if state["loading"] or not mutation.alive():
                return
            if mutation.settled_receipt and not mutation.blocked():
                mutation.settled_receipt = None
                status.props(remove="data-receipt-state")
            state.update(review=None, command=None)
            state["generation"] += 1
            consent.set_value(False)
            submit.disable()
            ui_summary.set_text("")
            account_details.set_value(False)
            account_details.set_visibility(False)
            account_identifiers.set_text("")
            mutation.note("")
            sync()

        async def search(page=1):
            if not mutation.alive() or state["busy"] or mutation.navigation_locked():
                return
            state["searchGeneration"] += 1
            generation, term = state["searchGeneration"], query.value or ""
            try:
                window = await run.io_bound(lambda: security.accounts(query=term, page=page, with_page=True))
                rows = window["items"]
                if (not mutation.alive() or generation != state["searchGeneration"]
                        or (query.value or "") != term or mutation.navigation_locked()):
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
                pager.show(window["page"], window["page"] < window["pages"])
            except PermissionError:
                mutation.deny()
            except Exception:
                if mutation.alive() and generation == state["searchGeneration"]:
                    mutation.note(L("搜尋失敗，選擇已保留。", "Search failed; selections retained."))
            finally:
                sync()

        async def select_source():
            if state["loading"] or not mutation.alive():
                return
            if state["busy"] or mutation.navigation_locked():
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
            changed()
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
                    L("已核對。確認提交後，原登入會停用。持有人重新驗證後才會轉移。", "Reviewed. Confirming disables the sign-in. It moves to the new account once the holder verifies it again."))
                destination = review["destination"]
                rights = [L("Head（可管理全站帳戶及資料）", "Head with account and data management")
                          if destination["currentHead"] else L("成員", "Member")]
                if any(grant == "teacher_attendance_exception" and enabled for grant, _, enabled in destination["grants"]):
                    rights.append(L("老師出席例外處理", "Teacher attendance exceptions"))
                ui_summary.set_text(f"{labels[source_id]} → {labels[target_id]}\n{logins.options[login_id]}\n" +
                    L("目的帳戶權限", "Destination permissions") + " · " + L("、", ", ").join(rights))
                account_identifiers.set_text(L("原帳戶 ", "Source ") + choices[source_id]["personId"] + "\n" +
                    L("目的帳戶 ", "Destination ") + choices[target_id]["personId"])
                account_details.set_value(False)
                account_details.set_visibility(True)
            except PermissionError:
                mutation.deny()
            except LoginTransferUnavailable as error:
                if mutation.alive() and state["generation"] == generation:
                    if error.reason == "fixed_trial_login":
                        mutation.note(L("本機試用採用固定帳戶，不能轉移登入方式。", "Sign-ins for this local trial are fixed."))
                    elif error.reason == "reader_destination":
                        mutation.note(L("請選擇成員帳戶。老師閱表帳戶只供查看更表。",
                            "Choose a member account. A teacher with view-only access cannot receive this sign-in."))
                    else:
                        mutation.note(L("請先驗證另一個登入方式，或請另一位現任 Head 核對轉移。",
                            "Verify another sign-in for your account first, or ask another current Head to review the transfer."))
            except Exception:
                if mutation.alive() and state["generation"] == generation:
                    mutation.note(L("未能核對。請檢查兩個帳戶及待處理的轉移。", "Check both accounts and any pending transfer."))
            finally:
                state["busy"] = False
                sync()
                if mutation.alive() and state["generation"] == generation:
                    ui.run_javascript('''requestAnimationFrame(() => {
                        const result = document.querySelector('[data-testid="transfer-status"]');
                        if (!result?.textContent.trim() || !result.getClientRects().length) return;
                        result.focus({preventScroll: true});
                        const rect = result.getBoundingClientRect();
                        const top = document.querySelector('.trial-global-bar')?.getBoundingClientRect().bottom || 0;
                        const submit = document.querySelector('[data-testid="transfer-submit"]');
                        if (rect.top < top || rect.bottom > innerHeight
                                || (submit?.getClientRects().length && submit.getBoundingClientRect().bottom > innerHeight))
                            result.scrollIntoView({block: 'start', behavior: 'instant'});
                    })''')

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
                        available = {row["id"]: row["email"] for row in data["logins"] if row["bound"] and row["verified"]}
                        # A matching preparation can be cancelled here after a fresh review.
                        keep = (result["status"] == "pending" and data["version"] == captured["source"]["version"] + 1
                                and result["loginId"] in available)
                        logins.set_options(available, value=result["loginId"] if keep else None)
                    action.set_value(None)
                    reason.set_value("")
                    consent.set_value(False)
                finally:
                    state["loading"] = False
                mutation.projection_loaded()
                ui.run_javascript("document.body.dataset.syFormDirty = 'false'")
            try:
                await mutation.submit(service.apply, (captured["loginId"], captured["destination"]["id"]),
                    dict(fingerprint=captured["fingerprint"], confirmed=True, command_id=command,
                        reason=selected_reason, cancel=captured["cancel"]),
                    expected={"kind": "transfer", "review": captured}, after=presented, result_path=None)
            finally:
                state["busy"] = False
                sync()

        with ui.row().classes("sy-person-search w-full items-center gap-3"):
            query = ui.input(L("搜尋姓名", "Search names")).classes("w-full").props("maxlength=120 data-sy-browse-only")
            search_button = ui.button(L("搜尋帳戶", "Search accounts"), on_click=lambda: search()).props("outline")
            attach_suggestions(query, lambda term: [row["name"] for row in security.accounts(query=term)],
                submit=search, active=lambda: mutation.alive() and not state["busy"] and not mutation.navigation_locked())
        pager = ChoicePager(search, account_page["page"] < account_page["pages"])
        with ui.row().classes("sy-transfer-fields w-full gap-3"):
            source = ui.select(labels, label=L("原帳戶", "Source account"), with_input=True, on_change=select_source).classes("sy-choice-wrap w-full").props("data-testid=transfer-source data-sy-browse-only", remove="hide-selected fill-input")
            logins = ui.select({}, label=L("已驗證登入", "Verified login"), on_change=changed).classes("sy-choice-wrap w-full").props("data-testid=transfer-login data-sy-browse-only")
            target = ui.select(labels, label=L("目的帳戶", "Destination account"), with_input=True, on_change=changed).classes("sy-choice-wrap w-full").props("data-testid=transfer-target", remove="hide-selected fill-input")
        action = ui.radio({"prepare": L("準備轉移", "Prepare transfer"), "cancel": L("取消待處理轉移", "Cancel pending transfer")}, on_change=changed)
        reason = ui.textarea(L("原因（選填）", "Reason (optional)"), on_change=changed).classes("w-full").props("autogrow rows=2 maxlength=2000")
        review_button = ui.button(L("核對轉移", "Review transfer"), on_click=preview).props("outline data-testid=transfer-review")
        status = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=transfer-status").style("white-space:pre-line;overflow-wrap:anywhere")
        mutation = AccountMutation(protected, status, test_id="transfer", concise=True, retry_backup=True,
            describe=lambda result: (L("已取消；登入仍停用。", "Cancelled; login remains disabled.")
                if result["status"] == "cancelled" else L("轉移已準備，尚未轉移綁定。持有人可重新驗證的時間為 ",
                "Transfer prepared, binding not yet moved. The holder can verify again from ")
                + history_time_text(datetime.fromtimestamp(result["verificationNotBefore"], timezone.utc), seconds=True))
                + ("" if result["backupStatus"] == "pending" else "\n" + backup_label(result, L("備份已核對", "Backup verified"), "")),
            describe_details=lambda result: L("指令編號 ", "Command ID ") + result["commandId"],
            validator=transfer_receipt_matches, on_terminal=terminal, receipt_feedback=True, on_idle=lambda: sync())
        ui_summary = ui.label().style("white-space:pre-line;overflow-wrap:anywhere").props("data-testid=transfer-summary")
        with ui.expansion(L("核對兩人的識別碼", "Check both person IDs")).classes("w-full") as account_details:
            account_identifiers = ui.label().classes("whitespace-pre-wrap text-sm").style("overflow-wrap:anywhere")
        account_details.set_visibility(False)
        consent = ui.checkbox(L("確認此登入轉移及存取權影響", "I confirm this login transfer and its access impact"), on_change=lambda: sync()).props("data-testid=transfer-confirm")
        submit = ui.button(L("確認提交", "Confirm transfer action"), on_click=apply).props("data-testid=transfer-submit")
        controls = (query, search_button, *pager.buttons, source, target, logins, action, reason, consent, review_button, submit)
        state["loading"] = False
        sync()
