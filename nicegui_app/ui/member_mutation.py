"""Page-owned captured attempts; services alone own authorization and commits."""
from copy import deepcopy
import inspect
from uuid import UUID
from nicegui import run, ui
from nicegui_app.services.command_outcome import failure_outcome
from nicegui_app.ui.member_surface import L


def remove_protected_content(protected):
    # This is observed-denial cleanup, never an authority decision or cancellation.
    try:
        ui.run_javascript("""if (window.__syDraftBeforeUnloadCleanup) {
            window.__syDraftBeforeUnloadCleanup();
            window.__syDraftDirty = false;
            document.body.dataset.syFormDirty = 'false';
        }
        window.SingYinInterfaceSound?.accountExit?.()""")
    except Exception:
        pass
    # Once signed out, the account preference is no longer available.
    locale = getattr(getattr(protected, 'client', None), '_sy_member_locale', None)
    def page_text(zh, en):
        if locale in ('zh-HK', 'en'):
            return en if locale == 'en' else zh
        return L(zh, en)
    protected.clear()
    with protected:
        ui.label(page_text("登入或權限已失效，已移除本頁資料。如剛才已提交，請重新登入核對結果。",
            "Access lost and protected content removed. Sign in again to check your last submission.")).props("role=alert data-testid=member-denied")
        ui.link(page_text("重新登入", "Sign in again"), "/auth/member")


class MemberMutation:
    def __init__(self, protected, receipt, *, describe, test_id, parent=None, validator=None, on_terminal=None,
            concise=False, describe_details=None, retry_backup=False, receipt_feedback=False):
        self.protected, self.receipt, self.describe = protected, receipt, describe
        self.receipt.classes("workbench-receipt")
        self.concise, self.describe_details = concise, describe_details
        self.retry_backup = retry_backup
        self.receipt_feedback = receipt_feedback
        if receipt_feedback:
            self.receipt.props("tabindex=-1")
        self._highlighted_command = None
        self.parent = parent
        self.validator = validator or self.receipt_matches
        self.on_terminal = on_terminal
        self.children = []
        if parent is not None:
            parent.children.append(self)
        self.attempt = self.settled_receipt = None
        self.busy = self.disposed = self.denied = False
        self.client = ui.context.client
        if not hasattr(self.client, '_sy_navigation_owners'):
            from weakref import WeakSet
            self.client._sy_navigation_owners = WeakSet()
        self.client._sy_navigation_owners.add(self)
        self.client.on_delete(self.dispose)
        self.details = self.detail_text = None
        if describe_details is not None:
            # The caller's surviving live status/focus target stays outside.
            with ui.expansion(L("操作詳情", "Action details"), value=False).classes("w-full workbench-receipt-details").props(
                    f"data-testid={test_id}-receipt-details") as self.details:
                self.detail_text = ui.label().classes("whitespace-pre-wrap text-sm").style(
                    "overflow-wrap:anywhere").props(f"data-testid={test_id}-receipt-detail-text")
            self.details.set_visibility(False)
        self.retry_label = L("重試原操作", "Retry original action")
        self.retry = ui.button(self.retry_label,
            on_click=self.retry_original).classes("min-h-11 workbench-original-retry").props(f"data-testid={test_id}-retry")
        self.retry.set_visibility(False)
        self.result_link = ui.link(L("查看已提交結果", "View submitted result"), "/members").classes("min-h-11 workbench-result-link").props(f"data-testid={test_id}-result")
        self.result_link.set_visibility(False)

    def move_feedback(self, parent):
        """Keep the original recovery actions beside their live result when a form is rearranged."""
        for control in (self.receipt, self.retry, self.result_link, self.details):
            if control is not None:
                control.move(parent)

    def dispose(self):
        if self.disposed:
            return
        self.disposed = True
        for child in tuple(self.children):
            child.dispose()
        if self.on_terminal is not None:
            try:
                self.on_terminal()
            except Exception:
                pass
        if self.parent is not None and self in self.parent.children:
            self.parent.children.remove(self)

    def alive(self):
        return (not self.disposed and not self.denied and not self.protected.is_deleted
            and not self.receipt.is_deleted and (self.parent is None or self.parent.alive()))

    def unresolved(self):
        return self.attempt is not None and self.attempt["state"] in {"in_flight", "unknown"}

    def did_not_commit(self):
        """A confirmed negative outcome allows a fresh review of the retained input."""
        return self.alive() and self.attempt is not None and self.attempt["state"] == "not_committed"

    def navigation_locked(self):
        """A leave action cannot discard an active or unreconciled attempt."""
        return self.alive() and (self.busy or self.unresolved() or
            self.settled_receipt is not None and self.settled_receipt.get('backupStatus') == 'pending')

    def blocked(self):
        return not self.alive() or self.busy or (self.attempt is not None
            and self.attempt["state"] in {"in_flight", "unknown", "committed"})

    def deny(self):
        if self.parent is not None:
            self.parent.deny()
            return
        if not self.alive():
            return
        self.denied = True
        # Cleanup callbacks may dispose/unregister child owners. Keep their
        # protected roots until this observed-denial cleanup has attempted them.
        children = tuple(self.children)
        if self.on_terminal is not None:
            try:
                self.on_terminal()
            except Exception:
                pass
        for child in children:
            child.denied = True
            if not child.protected.is_deleted:
                try:
                    child.protected.clear()
                    close = getattr(child.protected, "close", None)
                    if close is not None:
                        close()
                except Exception:
                    pass
        if not self.protected.is_deleted:
            remove_protected_content(self.protected)

    def committed_text(self):
        result = self.settled_receipt
        if self.concise:
            return self.describe(result) + (L(" 備份尚未完成；請勿重複提交。",
                " Backup pending; do not submit again.") if result["backupStatus"] == "pending" else "")
        return (self.describe(result) + L("；已提交", "; committed")
            + (L("；備份待處理", "; backup pending") if result["backupStatus"] == "pending" else ""))

    def refresh_details(self):
        if not self.alive() or self.details is None or self.details.is_deleted or self.detail_text.is_deleted:
            return
        try:
            show = self.settled_receipt is not None and not self.unresolved()
            if show:
                self.detail_text.set_text(self.describe_details(deepcopy(self.settled_receipt)))
            else:
                self.detail_text.set_text("")
            self.details.set_visibility(show)
        except Exception:
            # Technical presentation cannot change the authoritative outcome.
            # Hide older details if a newly settled receipt could not render.
            try:
                self.details.set_visibility(False)
            except Exception:
                pass

    def note(self, message):
        if self.alive():
            try:
                if self.unresolved() and self.attempt.get("expected") == {"kind": "activation"}:
                    self.receipt.set_text(L("正在啟用帳戶，請稍候。", "Activating your account…")
                        if self.attempt["state"] == "in_flight" else
                        L("暫未能確認啟用結果，請在此頁重試。",
                          "The outcome is not yet confirmed. Select Retry original action to check your account."))
                    return
                prefix = self.unknown_text() if self.unresolved() else self.committed_text() if self.settled_receipt else ""
                if prefix and message and prefix != message:
                    separator = "" if prefix.endswith("。") else " " if prefix.endswith(".") else " · "
                    self.receipt.set_text(prefix + separator + message)
                else:
                    self.receipt.set_text(prefix or message)
            except Exception:
                # A missing display cannot change the retained transaction evidence.
                pass
            # Withdrawal also assigns a settled receipt directly before note().
            self.refresh_details()

    def present_receipt_feedback(self, result):
        if not self.receipt_feedback or not self.alive():
            return
        tone = "backup-pending" if result["backupStatus"] == "pending" else "committed"
        self.receipt.props(f"data-receipt-state={tone}")
        if self._highlighted_command == result["commandId"]:
            return
        self._highlighted_command = result["commandId"]
        self.client.run_javascript(f"""requestAnimationFrame(() => {{
            const receipt = document.getElementById({self.receipt.html_id!r});
            if (!receipt?.hasAttribute('data-receipt-state') || !receipt.getClientRects().length) return;
            const top = receipt.closest('dialog,[role="dialog"]') ? 0 :
                document.querySelector('.trial-global-bar')?.getBoundingClientRect().bottom || 0;
            const bounds = receipt.getBoundingClientRect();
            if (bounds.top < top || bounds.bottom > innerHeight)
                receipt.scrollIntoView({{block: 'center', inline: 'nearest', behavior: 'instant'}});
            receipt.focus({{preventScroll: true}});
            if (matchMedia('(prefers-reduced-motion: reduce)').matches ||
                matchMedia('(forced-colors: active)').matches) return;
            receipt.animate?.([
                {{boxShadow: 'inset 0 0 0 2px var(--sy-line-strong)'}},
                {{boxShadow: 'inset 0 0 0 2px transparent'}}
            ], {{duration: 200, easing: 'ease-out'}});
        }})""")

    @staticmethod
    def unknown_text():
        return L("暫未能確認結果。請留在本頁按「重試原操作」，沿用原有內容完成提交或讀回結果；新輸入尚未提交。",
            "The outcome is not yet confirmed. Stay on this page and select Retry original action to complete the original submission or retrieve its result. New input has not been submitted.")

    def controls(self, elements, *, submit=()):
        if not self.alive():
            return
        editable = not self.busy and not self.pending_backup()
        for element in elements:
            if element is not None and not element.is_deleted:
                element.set_enabled(editable and (element not in submit or not self.blocked()))

    def activation_controls(self, button, prompt):
        self.controls((button,), submit=(button,))
        if self.alive() and self.blocked():
            button.set_visibility(False)
            prompt.set_visibility(False)

    def projection_ready(self, value):
        if not self.alive() or self.unresolved():
            return False
        prior = self.settled_receipt
        return not prior or value.get("id") != prior["id"] or (
            type(value.get("version")) is int and value["version"] >= prior["version"])

    def projection_loaded(self):
        # Only an explicit fresh read can release a completed detail-page action.
        if self.attempt and self.attempt["state"] == "committed" and not self.pending_backup():
            self.attempt = None

    @staticmethod
    def receipt_matches(result, attempt):
        from roster_core.command_backup_policy import receipt_backup_valid
        if not (type(result) is dict and result.get("commandId") == attempt["kwargs"]["command_id"]
                and receipt_backup_valid(result)
                and type(result.get("replayed")) is bool and type(result.get("version")) is int
                and type(result.get("id")) is str and type(result.get("status")) is str):
            return False
        try:
            if str(UUID(result["id"])) != result["id"]:
                return False
        except ValueError:
            return False
        expected, payload = attempt["expected"], attempt["kwargs"]
        kind = expected["kind"]
        if kind == "submission":
            preview = expected["proposal"]
            bounded = preview.get("kind") in {"RECIPROCAL_RETURN", "DRAFT_RECIPROCAL_RETURN"} and preview.get("usesBoundConsent") is True
            statuses = {"WAITING_HEAD", "AWAITING_PUBLICATION", "APPLIED", "NEEDS_RECONFIRMATION"} if bounded else {"WAITING_RECIPIENT"}
            return (result["version"] == (2 if bounded else 1) and result["status"] in statuses
                and result.get("proposal") == {**preview, "reason": payload["request_reason"].strip()}
                and preview.get("fingerprint") == payload["preview_fingerprint"])
        if result["id"] != attempt["args"][0] or result["version"] != payload["expected_version"] + 1:
            return False
        if kind == "action":
            allowed = {"EXPIRED", "INVALIDATED", "NEEDS_RECONFIRMATION"}
            allowed |= ({"CANCELLED"} if payload["action"] == "withdraw" else {"DECLINED"}
                if payload["action"] in {"decline", "reject"} else {"WAITING_HEAD", "AWAITING_PUBLICATION", "APPLIED"})
            return (result["status"] in allowed and result.get("proposalDigest") == payload["proposal_digest"]
                and result.get("proposal") == expected["proposal"])
        return kind == "obligation" and result["status"] in (
            {"UNFULFILLED"} if payload["action"] == "record_non_fulfilment" else
            {"WAITING_RETURN", "NEEDS_COORDINATION", "RETURN_EFFECTIVE", "RETURN_PROPOSED"})

    async def submit(self, writer, args, kwargs, *, expected, after=None, result_path="/members/exchanges/",
                     after_retry=None):
        if self.blocked():
            return
        if self.receipt_feedback:
            self.receipt.props(remove="data-receipt-state")
            if self.settled_receipt is not None:
                self.receipt.set_text("")
        self.settled_receipt = None
        # Detached copies include every argument, version, consent and command identity.
        self.attempt = dict(writer=writer, args=deepcopy(args), kwargs=deepcopy(kwargs),
            expected=deepcopy(expected), after=after, result_path=result_path, state="ready", receipt=None,
            after_retry=after_retry)
        self.refresh_details()
        await self._dispatch(self.attempt)

    def pending_backup(self):
        return bool(self.retry_backup and self.attempt and self.attempt["state"] == "committed"
                    and self.settled_receipt and self.settled_receipt["backupStatus"] == "pending")

    async def retry_original(self):
        if (self.alive() and not self.busy and self.attempt
                and (self.attempt["state"] == "unknown" or self.pending_backup())):
            attempt = self.attempt
            await self._dispatch(attempt)
            if (attempt.get("after_retry") is not None and attempt["state"] == "committed"
                    and self.attempt is None and not self.blocked()):
                await attempt["after_retry"]()

    def _retry_conflict_is_definitive(self, error):
        return False

    async def _dispatch(self, attempt):
        if not self.alive() or self.busy or self.attempt is not attempt:
            return
        recovering = attempt["state"] == "unknown"
        checking_backup = self.pending_backup()
        self.busy, attempt["state"] = True, "in_flight"
        denied = False
        try:
            try:
                result = await run.io_bound(lambda: attempt["writer"](
                    *deepcopy(attempt["args"]), **deepcopy(attempt["kwargs"])))
                if not self.validator(result, attempt):
                    raise ValueError("Receipt does not match the captured command")
                attempt["receipt"], attempt["state"] = deepcopy(result), "committed"
            except Exception as error:
                proof = failure_outcome(error)
                denied = isinstance(error, PermissionError)
                if proof.receipt is not None and self.validator(proof.receipt, attempt):
                    attempt["receipt"], attempt["state"] = deepcopy(proof.receipt), "committed"
                elif checking_backup:
                    # A failed backup check cannot undo a previously verified commit.
                    attempt["state"] = "committed"
                    if denied:
                        self.deny()
                    else:
                        self.note(L("未能確認原備份結果；已提交的收據保留。",
                            "Backup status could not be verified. The committed receipt is retained."))
                    return
                else:
                    definitive = (not recovering and proof.evidence in {"not_started", "not_committed"})
                    if recovering and proof.evidence == "not_committed" and proof.receipt is None:
                        definitive = self._retry_conflict_is_definitive(error)
                    attempt["state"] = "not_committed" if definitive else "unknown"
            if attempt["state"] == "committed":
                self.settled_receipt = deepcopy(attempt["receipt"])
            if denied:
                self.deny()
            if not self.alive():
                return
            if attempt["state"] == "committed":
                # Receipt settlement precedes every presentation effect.
                self.note("")
                result_link_ready = False
                try:
                    if self.pending_backup():
                        self.result_link.set_visibility(False)
                    elif attempt["result_path"] is not None:
                        path, identity = attempt["result_path"], attempt["receipt"]["id"]
                        href = path(identity) if callable(path) else path + identity
                        self.result_link.props("href=" + href)
                        self.result_link.set_visibility(True)
                        result_link_ready = True
                    if attempt["after"] is not None:
                        value = attempt["after"](deepcopy(attempt["receipt"]))
                        if inspect.isawaitable(value):
                            await value
                    if self.receipt_feedback:
                        try:
                            # Follow-up may rebuild the detail view or navigate away.
                            self.present_receipt_feedback(attempt["receipt"])
                        except Exception:
                            # Presentation must not change the committed outcome.
                            pass
                except PermissionError:
                    self.deny()
                except Exception:
                    if self.pending_backup():
                        self.note(L("畫面未能更新。請按「核對備份狀態」。",
                            "The view could not refresh. Select Check backup status."))
                    elif result_link_ready and not self.result_link.is_deleted:
                        self.note(L("畫面未能更新。請按「查看已提交結果」，毋須再次提交。",
                            "The view could not refresh. Select View submitted result. Do not submit again."))
                    else:
                        self.note(L("畫面未能更新，請重新開啟此頁查看。",
                            "The view could not refresh. Reopen this page to check."))
            elif attempt["state"] == "not_committed":
                self.note(L("已確認此次未提交；輸入保留，請重新核對。",
                    "This attempt did not commit; input retained. Review again."))
            else:
                self.note(self.unknown_text())
        finally:
            self.busy = False
            if attempt["state"] == "in_flight":
                attempt["state"] = "committed" if checking_backup else "unknown"
                self.note("")
            if self.alive():
                try:
                    pending = self.pending_backup()
                    retryable = attempt["state"] == "unknown" or pending
                    self.retry.set_text(L("核對備份狀態", "Check backup status") if pending
                        else self.retry_label)
                    self.retry.set_visibility(retryable)
                    self.retry.set_enabled(retryable)
                except Exception:
                    pass
