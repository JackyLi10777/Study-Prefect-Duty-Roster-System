"""Captured recovery for reviewed publication dialogs.

The publication service owns admission and settlement. An error permits another
attempt only when its transaction explicitly confirms there was no commit.
"""
from roster_core.command_backup_policy import typed_backup_valid
from copy import deepcopy
from nicegui import ui
from nicegui_app.services.publication_types import PublicationCommandResult
from nicegui_app.ui.roster_ui_common import (L, original_roster_result_unavailable, read_original_roster_result,
    show_command_reference, show_readback_backup_status)


class PublicationDialogAttempt:
    @staticmethod
    def blocked(receipt, publication):
        previous = getattr(receipt, "_sy_publication_dialog_attempt", None)
        if previous is None:
            return False
        blocked = (previous.denied or previous.disposed or previous.state in {"in_flight", "unknown"}
            or previous.result is not None and previous.result.snapshot.identity == publication.identity
            and previous.result.snapshot.version > publication.version)
        if blocked:
            previous.note(L("請先核對原指令；重新載入可查看目前版本。", "Settle the original command first; reload to review the current version."))
        return blocked

    def __init__(self, receipt, publication, *, command, operation, writer, args, kwargs,
                 runner, show_receipt, after, close, changes=None, retry_slot=None, feedback=None,
                 on_not_committed=None, reader=None, on_denied=None):
        self.receipt, self.publication = receipt, publication
        self.command, self.operation, self.writer = command, operation, writer
        self.args, self.kwargs = deepcopy(args), deepcopy(kwargs)
        self.changes = deepcopy(changes)
        self.runner, self.show_receipt, self.after, self.close = runner, show_receipt, after, close
        self.result = None
        self.feedback, self.on_not_committed, self.reader = feedback, on_not_committed, reader
        self.on_denied = on_denied
        self.state = "ready"
        self.busy = self.denied = self.disposed = False
        previous = getattr(receipt, "_sy_publication_dialog_attempt", None)
        if previous is not None:
            previous.dispose()
        receipt._sy_publication_dialog_attempt = self
        self.client = ui.context.client
        if previous is None:
            # One page callback follows the current owner; it must not retain
            # every completed attempt through a bound-method registration.
            def dispose_page():
                current = getattr(receipt, "_sy_publication_dialog_attempt", None)
                if current is not None:
                    current.dispose()
            self.client.on_delete(dispose_page)
        self.lookup = None
        with (retry_slot if retry_slot is not None else receipt.parent_slot):
            if reader is not None:
                self.lookup = ui.button(L("核對原操作結果", "Check original outcome"),
                    on_click=self.check_original).props("data-testid=dated-publication-check-original")
                self.lookup.set_visibility(False)
            self.retry = ui.button(L("重試原操作", "Retry original action"),
                on_click=self.retry_original).props("outline data-testid=dated-publication-retry")
        self.retry.set_visibility(False)

    def alive(self):
        return not self.disposed and not self.denied and not self.receipt.is_deleted

    def dispose(self):
        self.disposed = True
        for control in (self.retry, self.lookup):
            if control is not None and not control.is_deleted:
                control.delete()

    def note(self, message=""):
        if not self.alive():
            return
        if self.result is not None:
            state = L("已保存", "Saved") if self.result.backup_status != "pending" else L("已保存，但備份待修復；暫停後續寫入", "Saved; backup repair required before further changes")
            prefix = f"{state} · v{self.result.snapshot.version}"
            if self.reader is None:
                prefix += f"\n{L('收據', 'Receipt')}: {self.command}"
        else:
            prefix = L("尚未確認結果。請留在本頁。重試可完成原操作或取回收據。",
                "Original outcome unknown. Stay here. Retrying can complete the original action or retrieve its receipt.")
            if self.reader is not None:
                prefix = L("尚未確認結果。請留在本頁，先核對原操作結果。重試只會沿用首次提交的內容。",
                    "Original outcome unknown. Stay here and check the result first. Retry uses your original choices.")
        try:
            text = prefix
            if message:
                text = prefix + "\n" + message if self.result is not None else message
            self.receipt.set_text(text)
            if self.feedback is not None and not self.feedback.is_deleted:
                self.feedback.set_text(text)
            if self.reader is not None:
                visible = self.feedback if self.feedback is not None and not self.feedback.is_deleted else self.receipt
                show_command_reference(visible, self.command)
        except Exception:
            pass

    def deny(self):
        self.denied = True
        try:
            self.recovery_controls()
            self.close()
        except Exception:
            pass
        if not self.disposed and not self.receipt.is_deleted:
            if self.on_denied is not None:
                self.on_denied()
                return
            try:
                self.receipt.set_text(L("權限已失效。已送出的操作不會自動取消，請重新登入核對結果。",
                    "Access is no longer valid. A request already sent is not cancelled automatically. Sign in again to check the result."))
            except Exception:
                pass

    def matches(self, result):
        if not isinstance(result, PublicationCommandResult):
            return False
        value = result.snapshot
        if self.operation == "published":
            from roster_core.publication import DraftSource, PublicationId
            source = DraftSource.capture(self.publication.schedule_id, self.publication.version, self.publication.draft)
            identity = PublicationId("ROSTER-" + self.publication.schedule_id[6:])
            approvals = sorted((entry.seat.value, entry.reference, entry.reason, entry.source, entry.command_id)
                               for entry in value.approvals)
            expected_approvals = sorted((entry.seat.value, entry.reference, entry.reason, entry.source, self.command)
                                        for entry in self.kwargs["approvals"])
            returns = sorted((entry.request_id, entry.request_version, entry.proposal_digest) for entry in value.draft_returns)
            chosen = sorted((entry["id"], entry["version"], entry["proposalDigest"])
                            for entry in self.kwargs.get("draft_returns", ()))
            return (result.command_id == self.command and type(result.replayed) is bool
                    and typed_backup_valid(result.backup_status, result.backup_policy_version)
                    and value.identity == identity and value.source == source
                    and type(value.version) is int and value.version == 1 and value.command_id == self.command
                    and value.operation == self.operation and value.status == "published"
                    and approvals == expected_approvals and returns == chosen
                    and (not self.kwargs.get("administrative_exception")
                         or bool(value.plan.occupancy_exceptions or value.plan.assignment_exceptions)))
        if not (result.command_id == self.command and type(result.replayed) is bool
                and typed_backup_valid(result.backup_status, result.backup_policy_version, allow_guest=True)
                and value.identity == self.publication.identity
                and type(value.version) is int and value.version == self.publication.version + 1
                and value.command_id == self.command and value.operation == self.operation
                and value.reason == self.kwargs["reason"]):
            return False
        if self.operation == "withdrawn":
            return value.status == "withdrawn" and value.plan == self.publication.plan
        if self.operation == "restored":
            version, seat = self.kwargs["from_version"], self.args[1]
            if value.restored_from != (version, seat) or set(self.changes) != {seat}:
                return False
        elif self.operation != "corrected":
            return False
        if value.status != "published":
            return False
        before = {cell.key: (cell.prefect_id, cell.state) for cell in self.publication.plan.cells}
        after = {cell.key: (cell.prefect_id, cell.state) for cell in value.plan.cells}
        for key, chosen in self.changes.items():
            before[key] = (chosen, "vacant" if chosen is None else "assigned")
        return before == after

    def recovery_controls(self):
        for control in (self.retry, self.lookup):
            if control is not None and not control.is_deleted:
                control.set_visibility(self.alive() and self.state == "unknown")
                control.set_enabled(self.alive() and self.state == "unknown" and not self.busy)

    def present(self, *, readback=False, extra=""):
        if not self.alive():
            return
        self.recovery_controls()
        if self.state == "committed":
            try:
                self.show_receipt(self.receipt, self.result)
                if readback:
                    show_readback_backup_status(self.receipt, self.result)
                self.after(self.result)
            except PermissionError:
                self.deny()
            except Exception:
                self.note(L("畫面未能更新；請重新載入核對，勿重複提交。",
                    "The view could not update; reload to review it. Do not submit again."))
        elif self.state == "not_committed":
            if self.on_not_committed is not None:
                self.on_not_committed()
            else:
                self.close()
                self.receipt.set_text(L("未發布。請重新開啟確認框核對目前草稿和規則。",
                    "Nothing was published. Reopen confirmation to review the current draft and rules."))
        else:
            self.note(extra)

    async def check_original(self):
        if self.reader is None or not self.alive() or self.busy or self.state != "unknown":
            return
        self.busy = True
        try:
            self.recovery_controls()
            result = await read_original_roster_result(self.reader, self.command, self.matches)
        except PermissionError:
            if self.alive():
                self.deny()
            return
        finally:
            self.busy = False
            self.recovery_controls()
        if not self.alive():
            return
        if result is None:
            self.present(extra=original_roster_result_unavailable())
            return
        self.result, self.state = result, "committed"
        self.present(readback=True)

    async def retry_original(self):
        if self.alive() and not self.busy and self.state == "unknown":
            await self.dispatch()

    async def dispatch(self):
        if not self.alive() or self.busy or self.state not in {"ready", "unknown"}:
            return
        recovering = self.state == "unknown"
        self.busy, self.state = True, "in_flight"
        if self.feedback is not None and not self.feedback.is_deleted:
            self.feedback.set_text(L("正在重試原操作…", "Retrying the same action…") if recovering
                else L("正在發布…", "Publishing…"))
        error = [None]
        settled = [False]
        self.recovery_controls()

        def observed():
            try:
                return self.writer(*deepcopy(self.args), **deepcopy(self.kwargs))
            except Exception as failure:
                error[0] = failure
                raise

        def settle(result):
            if settled[0]:
                return
            settled[0] = True
            self.busy = False
            try:
                valid = result is not None and self.matches(result)
            except Exception:
                valid = False
            if valid:
                # Preserve the typed service result before every presentation effect.
                self.result, self.state = result, "committed"
            elif error[0] is not None and (self.operation == "published" or self.on_not_committed is not None):
                from nicegui_app.services.command_outcome import failure_outcome
                evidence = failure_outcome(error[0]).evidence
                self.state = "not_committed" if evidence == "not_committed" or (
                    evidence == "not_started" and not recovering) else "unknown"
            else:
                self.state = "unknown"  # A sentinel/error class is not rollback evidence.
            if isinstance(error[0], PermissionError):
                self.deny()
            self.present()

        try:
            await self.runner(observed, on_settled=settle)
        except BaseException:
            # A caller may stop waiting while the existing runner still owns the
            # operation. Its settlement callback remains the sole completion owner.
            if settled[0] and self.result is not None:
                self.note(L("畫面未能更新；請重新載入核對，勿重複提交。",
                    "The view could not update; reload to review it. Do not submit again."))
            raise
