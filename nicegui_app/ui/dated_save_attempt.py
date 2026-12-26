"""Page-owned recovery for one captured dated draft save.

An unresolved save keeps the existing editor buffer read-only. Explicit retry
uses the original command and input; leaving this page does not retain it.
"""
from roster_core.command_backup_policy import typed_backup_valid
from copy import deepcopy

from nicegui import ui

from nicegui_app.services.command_outcome import failure_outcome
from nicegui_app.services.dated_draft_types import DatedDraftCommandResult
from nicegui_app.ui.roster_ui_common import (L, original_roster_result_unavailable, read_original_roster_result,
    show_command_reference, show_readback_backup_status)


class DatedSaveAttempt:
    def __init__(self, workflow, editor, receipt, *, intent, runner, show_receipt,
                 refresh, review_button, review_saved=None, reader=None, on_denied=None):
        self.workflow, self.editor, self.receipt = workflow, editor, receipt
        self.intent, self.original = deepcopy(intent), editor.snapshot
        self.runner, self.show_receipt, self.refresh = runner, show_receipt, refresh
        self.review_button = review_button
        self.review_saved, self.reader = review_saved, reader
        self.on_denied = on_denied
        self.state = "ready"
        self.busy = self.denied = self.disposed = False
        self.result = None
        previous = getattr(receipt, "_sy_dated_save_attempt", None)
        if previous is not None:
            if previous.state in {"in_flight", "unknown"} or previous.denied:
                raise ValueError("Settle the original dated save before replacing it.")
            previous.dispose()
        receipt._sy_dated_save_attempt = self
        if previous is None:
            def dispose_page():
                current = getattr(receipt, "_sy_dated_save_attempt", None)
                if current is not None:
                    current.dispose()
            ui.context.client.on_delete(dispose_page)
        self.lookup = None
        if reader is not None:
            self.lookup = ui.button(L("核對儲存結果", "Check save result"),
                on_click=self.check_original).props("data-testid=dated-save-check-original")
            self.lookup.set_visibility(False)
        self.retry = ui.button(L("重試這次儲存", "Retry this save"),
            on_click=self.retry_original).props("outline data-testid=dated-save-retry")
        self.retry.set_visibility(False)

    def alive(self):
        return not self.disposed and not self.denied and not self.receipt.is_deleted

    def dispose(self):
        self.disposed = True
        for control in (self.retry, self.lookup):
            if control is not None and not control.is_deleted:
                control.delete()

    def deny(self):
        self.denied = True
        # Do not restore editor controls after a permission failure, including
        # when an already dispatched command has subsequently committed.
        self.editor.saving = True
        self.recovery_controls()
        if not self.disposed and not self.receipt.is_deleted:
            if self.on_denied is not None:
                self.on_denied()
                return
            try:
                self.receipt.set_text(L("權限已失效。已送出的修改不會自動取消，請重新登入核對儲存結果。",
                    "Access is no longer valid. A save already sent is not cancelled automatically. Sign in again to check the result."))
            except Exception:
                pass

    def matches(self, value):
        if not isinstance(value, DatedDraftCommandResult):
            return False
        command, version, changes, locks = self.intent
        if not (value.command_id == command and type(value.replayed) is bool
                and typed_backup_valid(value.backup_status, value.backup_policy_version, allow_guest=True)
                and value.snapshot.schedule_id == self.original.schedule_id
                and type(value.snapshot.version) is int and value.snapshot.version == version + 1):
            return False
        before = {cell.key: (cell.prefect_id, cell.state) for cell in self.original.draft.cells}
        for key, chosen in changes.items():
            if key not in before:
                return False
            before[key] = (chosen, "vacant" if chosen is None else "assigned")
        after = {cell.key: (cell.prefect_id, cell.state) for cell in value.snapshot.draft.cells}
        return (len(value.snapshot.draft.cells) == len(before) and before == after
                and tuple(value.snapshot.draft.locks) == locks)

    def note(self, *, presentation_failed=False, extra=""):
        if not self.alive():
            return
        command = self.intent[0]
        if self.result is not None:
            state = L("已儲存", "Saved") if self.result.backup_status != "pending" else L(
                "已儲存，待修復備份後才可再修改", "Saved; backup repair required before further changes")
            message = f"{state} · v{self.result.snapshot.version}"
            if self.reader is None:
                message += f"\n{L('收據', 'Receipt')}: {command}"
            if presentation_failed:
                message += "\n" + L("畫面未能更新；請重新載入核對，勿重複提交。",
                    "The view could not update; reload to review it. Do not submit again.")
        elif self.state == "not_committed":
            message = L("這次未能儲存。本頁修改仍在，請先核對最新草稿。",
                "This draft did not save. Your edits are still here. Review the latest draft first.")
        elif self.reader is not None:
            message = L("未能確認是否已儲存。請留在本頁，先核對儲存結果。重試會沿用這次修改，不會重複儲存。",
                "Save outcome unknown. Stay here and check the result first. Retrying the same changes will not save them twice.")
        else:
            message = L("未能確認是否已儲存。請留在本頁。重試可完成這次儲存或取回原收據。",
                "Save outcome unknown. Stay on this page. Retrying can complete the save or retrieve its receipt.")
        try:
            self.receipt.set_text(extra or message)
            if self.reader is not None and self.state in {"unknown", "committed"}:
                show_command_reference(self.receipt, command)
        except Exception:
            pass

    def recovery_controls(self):
        for control in (self.retry, self.lookup):
            if control is not None and not control.is_deleted:
                control.set_visibility(self.alive() and self.state == "unknown")
                control.set_enabled(self.alive() and self.state == "unknown" and not self.busy)

    def present(self, *, readback=False, extra=""):
        if not self.alive():
            return None
        try:
            self.recovery_controls()
            self.review_button.set_visibility(self.state == "not_committed")
            if self.result is not None:
                self.show_receipt(self.receipt, self.result)
                if readback:
                    show_readback_backup_status(self.receipt, self.result)
            else:
                self.note(extra=extra)
            self.refresh()
            return self.editor.generation if self.result is not None else None
        except PermissionError:
            self.deny()
        except Exception:
            self.note(presentation_failed=True)
        return None

    async def check_original(self):
        if self.reader is None or not self.alive() or self.busy or self.state != "unknown":
            return
        self.busy = True
        try:
            self.recovery_controls()
            result = await read_original_roster_result(self.reader, self.intent[0], self.matches)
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
        self.editor.finish(result)
        # A manual readback settles the receipt; review/publish remains a separate action.
        self.present(readback=True)

    async def retry_original(self):
        if self.alive() and not self.busy and self.state == "unknown":
            await self.dispatch()

    async def dispatch(self):
        if not self.alive() or self.busy or self.state not in {"ready", "unknown"}:
            return
        recovering = self.state == "unknown"
        self.busy, self.state = True, "in_flight"
        self.editor.saving = True
        error = [None]
        settled = [False]
        presented_generation = None
        self.recovery_controls()

        readback = False

        def observed():
            nonlocal readback
            command, version, changes, locks = deepcopy(self.intent)
            try:
                return self.workflow.edit_dated_draft(self.original.schedule_id, changes,
                    expected_version=version, command_id=command, locks=locks)
            except Exception as failure:
                error[0] = failure
                if (self.reader is None or isinstance(failure, PermissionError)
                        or failure_outcome(failure).evidence != "unknown"):
                    raise
                readback = True
                try:
                    return self.reader(command_id=command)
                except PermissionError as denied:
                    error[0] = denied
                    raise

        def settle(value):
            nonlocal presented_generation
            if settled[0]:
                return
            settled[0] = True
            self.busy = False
            proof = failure_outcome(error[0])
            try:
                result = value if self.matches(value) else getattr(proof, "result", None) if proof.evidence == "committed" else None
                valid = self.matches(result)
            except Exception:
                valid = False
            if valid:
                # Preserve the owner-attested result before every UI side effect.
                self.result, self.state = result, "committed"
                self.editor.finish(result)
            elif proof.evidence == "not_committed" or not recovering and proof.evidence == "not_started":
                self.state = "not_committed"
                self.editor.finish(None)
            else:
                self.state = "unknown"
                self.editor.saving = True
            if isinstance(error[0], PermissionError):
                self.deny()
            presented_generation = self.present(readback=readback)

        try:
            observed_result = await self.runner(observed, on_settled=settle)
        except BaseException:
            # The existing progress worker still owns late settlement when its
            # page waiter stops. Never manufacture a second completion owner.
            if settled[0] and self.result is not None:
                self.note(presentation_failed=True)
            raise
        # Receipt recovery only reconciles the save. The Head starts any later review.
        if (not readback and self.alive() and presented_generation is not None and observed_result is self.result
                and self.result.backup_status != "pending"):
            saved = self.result.snapshot, presented_generation
            if self.review_saved is not None:
                await self.review_saved(expected=saved)
            return saved
