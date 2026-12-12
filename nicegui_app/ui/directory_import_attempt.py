"""Page-owned import recovery; the existing workflow owns commit and backup."""
from nicegui_app.ui.backup_presentation import backup_label
from roster_core.command_backup_policy import receipt_backup_valid
from copy import deepcopy
from dataclasses import asdict
import re
from nicegui import ui
from roster_core.command_identity import normalize_command_id, operation_fingerprint
from nicegui_app.runtime import current_page_context, require_runtime_principal_active
from nicegui_app.services.directory_import import _ImportObservation, _import_payload, _observe_import_call
from nicegui_app.services.directory_import import digest as _import_review_digest
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.page_shared import _OPERATION_FAILED, _run_with_progress
from nicegui_app.ui.sound import emit_interface_feedback, play_interface_sound


def _import_receipt_matches(proof, attempt):
    try:
        expected = attempt["observation"]
        if (type(proof) is not dict or set(proof) != {"commandId", "operation", "payload", "requestFingerprint", "receiptFingerprint",
                "actor", "prefects", "identityReview", "backupStatus", "replayed"}
                | ({"backupPolicyVersion"} if proof.get("backupStatus") == "not_required" else set())
                or proof["commandId"] != expected.command_id or proof["operation"] != "prefects_imported"
                or proof["payload"] != expected.payload
                or proof["requestFingerprint"] != operation_fingerprint("prefects_imported", expected.payload)
                or proof["actor"] != attempt["actor"] or type(proof["replayed"]) is not bool
                or not receipt_backup_valid(proof)):
            return False
        review = proof["identityReview"]
        if proof["receiptFingerprint"] != _import_review_digest({"prefects": proof["prefects"], "identityReview": review}):
            return False
        if (type(review) is not dict or set(review) != {"rows", "ready", "fingerprint"} or review["ready"] is not True
                or review["fingerprint"] != expected.payload["identityFingerprint"]
                or type(review["rows"]) is not list or type(proof["prefects"]) is not list
                or len(review["rows"]) != len(attempt["inputs"]) or len(proof["prefects"]) != len(attempt["inputs"])):
            return False
        if review["fingerprint"] != _import_review_digest({"input": [asdict(item) for item in attempt["inputs"]], "rows": review["rows"]}):
            return False
        created = set()
        for index, (row, result, item, choice) in enumerate(zip(review["rows"], proof["prefects"], attempt["inputs"],
                expected.payload["identityChoices"], strict=True)):
            if (type(row) is not dict or type(result) is not dict or type(row["row"]) is not int
                    or row["row"] != index or row["choice"] != choice or type(result["id"]) is not str
                    or type(result["version"]) is not int or type(result["membershipVersion"]) is not int
                    or result["version"] < 1 or result["membershipVersion"] < 1):
                return False
            if choice == "create":
                if (row["effect"] != "create" or row["personId"] is not None
                        or re.fullmatch(r"prefect-[a-f0-9]{12}", result["id"]) is None or result["id"] in created
                        or result["version"] != 1 or result["membershipVersion"] != 1):
                    return False
                created.add(result["id"])
                fields = dict(nameZh=item.name_zh.strip(), nameEn=item.name_en.strip() if item.name_en else None,
                    form=item.form, className=item.class_name.strip(), roleCode=item.role_code,
                    historyWeight=item.history_weight, historyDuties=item.history_duties,
                    needsMentoring=item.needs_mentoring, fixedGeneralDuty=item.fixed_general_duty,
                    remarks=item.remarks.strip(), active=True)
                if any(result.get(key) != value for key,value in fields.items()):
                    return False
                days = [day for day in ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY") if day in item.available_days]
                if result.get("availableDays") != days or item.year_start is not None and result.get("yearStart") != item.year_start:
                    return False
            elif (row["effect"] != "reuse_unchanged" or result["id"] != choice or row["personId"] != choice
                    or result["version"] != row["personVersion"] or result["membershipVersion"] != row["membershipVersion"]
                    or result.get("nameZh") != row["existingName"]):
                return False
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


class DirectoryImportAttempt:
    def __init__(self, protected, workflow, context):
        self.protected, self.workflow, self.context = protected, workflow, context
        self.attempt = self.receipt = None
        self.navigation_inputs = {'text': None, 'file': None}
        self.dialogs = []
        self.disposed = self.denied = False
        ui.context.client.on_delete(self.dispose)
        self.status = ui.label().props("role=status aria-live=polite data-testid=directory-import-status")
        self.retry = ui.button(L("明確重試原匯入", "Explicitly retry original import"),
            on_click=self.retry_original).props("outline data-testid=directory-import-retry")
        self.retry.set_visibility(False)
        client = ui.context.client
        if not hasattr(client, '_sy_navigation_owners'):
            from weakref import WeakSet
            client._sy_navigation_owners = WeakSet()
        client._sy_navigation_owners.add(self)

    def dispose(self):
        self.disposed = True
        self.close_dialogs()

    def own_dialog(self, dialog):
        self.dialogs.append(dialog)

    def release_dialog(self, dialog):
        if dialog in self.dialogs:
            self.dialogs.remove(dialog)

    def close_dialogs(self):
        dialogs, self.dialogs = tuple(self.dialogs), []
        for dialog in dialogs:
            if not dialog.is_deleted:
                try:
                    dialog.submit(None)
                except Exception:
                    pass
                try:
                    dialog.delete()
                except Exception:
                    pass

    def alive(self):
        return not self.disposed and not self.denied and not self.protected.is_deleted

    def blocked(self):
        return not self.alive() or bool(self.attempt and self.attempt["state"] in {"in_flight", "unknown", "pending"})

    def navigation_locked(self):
        return self.alive() and bool(self.attempt and self.attempt['state'] in {'in_flight', 'unknown', 'pending'})

    def authorize(self):
        if not self.alive():
            return False
        try:
            if current_page_context() is not self.context:
                raise PermissionError("import intent belongs to another page context")
            require_runtime_principal_active(self.context.principal)
            return True
        except PermissionError:
            self.deny()
            return False

    def deny(self):
        if not self.alive():
            return
        self.denied = True
        self.close_dialogs()
        self.protected.clear()
        with self.protected:
            ui.label(L("登入或權限已失效；匯入內容已移除。離開不代表取消正在處理的操作。",
                "Access is no longer valid; import content removed. Leaving does not cancel work already in progress.")).props("role=alert")
            ui.link(L("重新登入", "Sign in again"), "/auth/login")

    def note(self, detail=None):
        if not self.alive():
            return
        if self.attempt:
            if detail is not None:
                self.attempt["detail"] = detail
            detail = self.attempt.get("detail", "")
        else:
            detail = detail or ""
        state = self.attempt["state"] if self.attempt else "idle"
        if self.receipt:
            text = L("匯入已提交", "Import committed") + " · " + self.receipt["commandId"]
            text += backup_label(self.receipt, L("；備份已核對", "; backup verified"), L("；備份待修復", "; backup repair pending"))
        elif state == "unknown":
            text = L("原匯入結果未明。明確重試只沿用原內容，可能提交或取得收據；新輸入尚未提交。離開本頁不保證保留復原指令。",
                "Original import outcome unknown. Explicit retry uses only the original content and may commit or return its receipt; edited input is unsent. Recovery is not retained across navigation.")
        elif state == "in_flight":
            text = L("原匯入正在處理；新輸入尚未提交。", "Original import is processing; edited input is unsent.")
        else:
            text = ""
        try:
            self.status.set_text(text + (" · " + detail if detail else ""))
            retry = state in {"unknown", "pending"}
            self.retry.set_visibility(retry)
            self.retry.set_enabled(retry)
        except Exception:
            pass

    async def submit(self, inputs, identity, command_id, *, after):
        if self.blocked():
            self.note()
            return
        if not self.authorize():
            return
        values, choices = deepcopy(tuple(inputs)), deepcopy(identity["identity_choices"])
        command_id = normalize_command_id(command_id)
        observation = _ImportObservation(command_id, _import_payload(values, choices, identity["identity_fingerprint"]))
        principal = self.context.principal
        self.receipt = None
        self.attempt = dict(inputs=values, kwargs=dict(command_id=command_id,
            identity_choices=choices, identity_fingerprint=identity["identity_fingerprint"]), observation=observation,
            actor=dict(mode=principal.mode.value,subject=principal.subject,request_reference=self.context.request_reference,
                command_id=command_id), after=after, state="ready")
        await self._dispatch(self.attempt)

    async def retry_original(self):
        if self.alive() and self.attempt and self.attempt["state"] in {"unknown", "pending"}:
            if not self.authorize():
                return
            await self._dispatch(self.attempt)

    def settle(self, attempt, returned):
        observation = attempt["observation"]
        proof = observation.outcome.receipt
        valid = observation.finished and observation.outcome.evidence == "committed" and _import_receipt_matches(proof, attempt)
        if valid:
            attempt["receipt"] = deepcopy(proof)
            attempt["state"] = "pending" if proof["backupStatus"] == "pending" else "committed"
        else:
            attempt["state"] = "unknown"
        if self.attempt is not attempt:
            return
        if valid:
            self.receipt = deepcopy(proof)
        if not self.alive():
            return
        # Completion callbacks have their own task/slot context. Bind only
        # presentation to this still-alive captured page, never an ambient client.
        with self.protected:
            try:
                require_runtime_principal_active(self.context.principal)
                if observation.denied:
                    self.deny()
                    return
                self.note()
                if valid and proof["backupStatus"] != "pending":
                    # The authoritative receipt settles before every presentation effect.
                    if returned is not _OPERATION_FAILED and returned != proof["prefects"]:
                        self.note(L("回傳畫面資料不符；已保留持久收據。", "Returned view data did not match; the durable receipt is retained."))
                        return
                    if not proof["replayed"]:
                        emit_interface_feedback("success")
                        play_interface_sound("complete", event_id=proof["commandId"])
                    attempt["after"]()
            except PermissionError:
                self.deny()
            except Exception:
                self.note(L("畫面未能更新；已保留收據，勿重複匯入。", "The view could not update; receipt retained. Do not import again."))

    async def _dispatch(self, attempt):
        if self.attempt is not attempt or not self.alive() or attempt["state"] == "in_flight":
            return
        attempt["state"] = "in_flight"
        attempt["detail"] = ""
        self.note()
        try:
            await _run_with_progress(lambda: _observe_import_call(self.workflow, deepcopy(attempt["inputs"]),
                deepcopy(attempt["kwargs"]), attempt["observation"]),
                title_key="progress_import_title", working_key="progress_import_working", icon="upload_file",
                success_feedback=False, on_settled=lambda value: self.settle(attempt, value))
        finally:
            # The shared progress owner retains the claim until its worker is
            # terminal; cancellation cannot release this attempt for new work.
            self.note()
