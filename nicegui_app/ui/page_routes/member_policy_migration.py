"""Head selects exact pending requests; no bulk implicit approval from settings."""
from roster_core.command_backup_policy import receipt_backup_valid
from copy import deepcopy
import hashlib
import json
from uuid import uuid4
from nicegui import run, ui
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import L, surface
from nicegui_app.ui.page_routes.member_exchanges import duty_label, status_label
from nicegui_app.ui.page_routes.member_availability import _pager


def review_label(value):
    return {None: L("尚未設定", "Not configured"), "HEAD_REQUIRED": L("需 Head 審核", "Head review required"), "NO_MANUAL_REVIEW": L("依政策免人手審核", "No manual review by policy"),
        "EMERGENCY_HEAD_REVIEW": L("緊急 Head 審核", "Emergency Head review"),
        "FOLLOW_GENERAL_REVIEW": L("跟隨一般審核", "Follow general review")}[value]


def blocked_label(value):
    return {"not_waiting_head": L("已不在待審階段", "No longer awaiting Head review"),
        "not_newer_policy": L("已使用此版本或更新政策", "Already using this or a newer policy"),
        "cutoff": L("已過套用期限", "Application cutoff passed"),
        "renewed_confirmation_required": L("跨越時間界線，需重新確認", "Time boundary crossed; renewed confirmation required"),
        "source_consent_or_eligibility_changed": L("來源、同意、保留或資格需要重新核對", "Recheck sources, consent, reservations or eligibility"),
        "review_unchanged": L("審核設定沒有差異", "Review settings are unchanged")}[value]



def _migration_attempt(reviewed, revision, reason):
    """Page-owned recovery input, not a durable or atomic batch command."""
    items = deepcopy(reviewed["items"])
    reason = (reason or "").strip()
    if (type(revision) is not int or revision < 1 or reviewed.get("revision") != revision
            or type(items) is not list or not 1 <= len(items) <= 20 or len(reason) > 1000):
        raise ValueError("Review the exact requests and target policy. Any reason must be at most 1000 characters.")
    identities = set()
    for item in items:
        if (type(item) is not dict or type(item.get("id")) is not str or not item["id"]
                or item["id"] in identities or type(item.get("version")) is not int or item["version"] < 1
                or item.get("eligible") is not True or type(item.get("fingerprint")) is not str
                or not item["fingerprint"] or item.get("newRevision") != revision
                or type(item.get("oldRevision")) is not int or not 1 <= item["oldRevision"] < revision
                or item.get("nextStatus") not in {"WAITING_HEAD", "AWAITING_PUBLICATION", "APPLIED"}
                or type(item.get("proposal")) is not dict or type(item.get("proposalDigest")) is not str):
            raise ValueError("Review distinct eligible request versions.")
        identities.add(item["id"])
    return {"items": items, "revision": revision, "reason": reason,
        "command": "migration-batch:" + uuid4().hex, "state": "in_flight", "result": None}


def _migration_results(value, attempt):
    """Validate per-request transport receipts; never infer settlement from a fresh read."""
    value = deepcopy(value)
    expected = attempt["items"]
    if (type(value) is not dict or set(value) != {"items", "notAttempted", "atomicScope"}
            or value["atomicScope"] != "per_request" or type(value["items"]) is not list
            or not 1 <= len(value["items"]) <= len(expected)
            or value["notAttempted"] != [item["id"] for item in expected[len(value["items"]):]]):
        raise ValueError("Migration result allocation does not match the captured requests.")
    state = "settled"
    for position, (row, item) in enumerate(zip(value["items"], expected)):
        if type(row) is not dict or row.get("id") != item["id"] or type(row.get("confirmed")) is not bool:
            raise ValueError("Migration result identity does not match.")
        if row["confirmed"]:
            if set(row) != {"id", "confirmed", "receipt"} or type(row["receipt"]) is not dict:
                raise ValueError("A confirmed item requires its receipt.")
            saved = row["receipt"]
            child = "migration:" + hashlib.sha256(json.dumps([attempt["command"], item["id"]],
                ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:48]
            if (saved.get("id") != item["id"] or saved.get("commandId") != child
                    or type(saved.get("version")) is not int or saved["version"] != item["version"] + 1
                    or type(saved.get("policyRevision")) is not int or saved["policyRevision"] != attempt["revision"]
                    or saved.get("status") != item["nextStatus"] or saved.get("proposal") != item["proposal"]
                    or saved.get("proposalDigest") != item["proposalDigest"]
                    or saved.get("policyMigration") != {"oldRevision": item["oldRevision"],
                        "newRevision": attempt["revision"], "fields": ["general_review", "near_start", "waiver_review"]}
                    or not receipt_backup_valid(saved)
                    or type(saved.get("replayed")) is not bool):
                raise ValueError("Migration receipt does not match the captured command and policy.")
            if saved["backupStatus"] == "pending":
                state = "pending"
        else:
            if set(row) != {"id", "confirmed", "error"} or row["error"] != "unconfirmed_review_latest_or_retry":
                raise ValueError("Unsupported unconfirmed migration result.")
            state = "unknown"
        if state != "settled" and position != len(value["items"]) - 1:
            raise ValueError("Migration continued after an unconfirmed or backup-pending item.")
    if state == "settled" and value["notAttempted"]:
        raise ValueError("Migration stopped without a reported stopping outcome.")
    # A retry can fail before re-reading an already committed earlier item.
    # Retain that known receipt rather than replacing it with a weaker projection.
    previous = attempt.get("result")
    if previous is not None:
        for position, old in enumerate(previous["items"]):
            if not old["confirmed"]:
                continue
            if position >= len(value["items"]) or not value["items"][position]["confirmed"]:
                raise ValueError("Retry did not confirm a previously retained receipt.")
            current = value["items"][position]["receipt"]
            frozen = lambda receipt: {key: entry for key, entry in receipt.items()
                if key not in {"backupStatus", "backupPolicyVersion", "replayed"}}
            if frozen(current) != frozen(old["receipt"]):
                raise ValueError("Retry changed a previously retained immutable receipt.")
    return value, state


@ui.page("/members/head/policy-migration")
async def policy_migration():
    with surface(L("套用新版審核政策", "Apply revised review policy")) as protected:
        client = ui.context.client
        disposed = denied = False
        generation = 0

        def alive():
            return not disposed and not denied and not protected.is_deleted

        def dispose():
            nonlocal disposed, generation
            disposed = True
            generation += 1

        def deny(*, initial=False):
            nonlocal denied, generation
            if not alive():
                return
            denied = True
            generation += 1
            protected.clear()
            with protected:
                ui.label(L("此身份無法讀取 Head 政策遷移。", "This identity cannot access Head policy migration.") if initial else
                    L("登入或權限已失效；受保護內容已移除。已提交的項目不會因此撤銷。",
                    "Access is no longer valid; protected content removed. Previously committed items are not undone.")).props("role=alert data-testid=member-denied")
                ui.link(L("重新登入", "Sign in again"), "/auth/member")

        client.on_delete(dispose)
        ui.link(L("返回 Head 設定", "Back to Head settings"), "/members/head").classes("min-h-11")
        ui.label(L("套用新版審核政策", "Apply revised review policy")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        ui.label(L("只處理你明確選取、雙方已同意且仍待 Head 審核的申請。改政策不是本人同意，也不是 Head 批准。",
            "Only explicitly selected, mutually consented requests still awaiting Head review are eligible. Policy migration is neither consent nor Head approval."))
        ui.label(L("只改一般／臨近開始／豁免審核設定；原有當值、回覆期限、套用方式與其他條件保留。每份申請獨立原子保存；途中失敗會停止，已提交的結果不會撤銷。",
            "Only general, near-start and waiver review settings change. Duties, reply deadlines, application mode and other terms stay frozen. Each request commits atomically; a failure stops the batch without undoing prior committed results."))
        try:
            portal = get_member_portal()
            data = await run.io_bound(portal.policy_migration_requests)
        except PermissionError:
            deny(initial=True)
            return
        except Exception:
            if alive():
                ui.label(L("此身份無法讀取 Head 政策遷移。", "This identity cannot access Head policy migration.")).props("role=alert")
            return
        if not alive():
            return
        selected, reviewed, attempt = {}, None, None
        controls = []
        busy, revision = False, data["revision"]
        summary = ui.label().props("role=status data-testid=migration-selection")
        listing = ui.column().classes("w-full gap-2")
        preview_body = ui.column().classes("w-full gap-3").props("data-testid=migration-preview")
        note = ui.textarea(L("套用原因（選填，雙方及 Head 可見）", "Migration reason (optional, visible to both parties and Head)")).classes("w-full").props("rows=3 maxlength=1000 data-testid=migration-reason")
        consent = ui.checkbox(L("我已核對逐項結果，明確套用所選審核政策", "I reviewed each result and explicitly apply the selected review policy"), value=False).classes("min-h-11").props("data-testid=migration-confirm")
        receipt = ui.label().props("role=status aria-live=polite tabindex=-1 data-testid=migration-receipt")
        results = ui.column().classes("w-full gap-3").props("data-testid=migration-results")

        def unresolved():
            return attempt is not None and attempt["state"] in {"in_flight", "unknown", "pending"}

        def summary_text():
            if attempt is None:
                return ""
            if attempt["state"] == "pending":
                return L("已提交的項目保留，備份待修復；其餘項目尚未執行。請明確重試原批次。",
                    "Committed items are retained; backup recovery is pending. Remaining items have not run. Explicitly retry the original batch.")
            if attempt["state"] == "unknown":
                return L("原批次結果尚未全部確認；已確認提交的項目不會撤銷。只能明確重試原批次。",
                    "The original batch is not fully confirmed; confirmed commits are retained. Explicitly retry the original batch.")
            if attempt["state"] == "settled":
                return L("請查看逐項收據；已提交項目不會因後續失敗撤銷。",
                    "Review each receipt; later failures do not undo committed items.")
            return ""

        def say(message=""):
            if alive() and not receipt.is_deleted:
                prefix = summary_text()
                try:
                    receipt.set_text(prefix + (" " if prefix and message else "") + message)
                except Exception:
                    pass  # Retained outcomes do not depend on the display.

        def enabled():
            if not alive():
                return
            locked = busy or unresolved()
            for element in (*controls, note, consent):
                if not element.is_deleted:
                    element.set_enabled(not locked)
            if not review_button.is_deleted:
                review_button.set_enabled(not locked and 1 <= len(selected) <= 20)
            if not apply_button.is_deleted:
                apply_button.set_enabled(not locked and bool(reviewed) and all(item["eligible"] for item in reviewed["items"])
                    and consent.value is True)
            if not retry_button.is_deleted:
                retry_button.set_visibility(unresolved() and not busy)
                retry_button.set_enabled(unresolved() and not busy)
            if not retry_notice.is_deleted:
                retry_notice.set_visibility(unresolved())

        def select_item(item, value):
            nonlocal reviewed, attempt
            if not alive() or busy or unresolved():
                return
            if value:
                selected[item["id"]] = {"id": item["id"], "version": item["version"]}
            else:
                selected.pop(item["id"], None)
            reviewed, attempt = None, None
            consent.set_value(False)
            preview_body.clear()
            summary.set_text(L(f"已選 {len(selected)} 項 · 目標政策 v{revision}", f"{len(selected)} selected · target policy v{revision}"))
            enabled()

        async def show_page(page=1, initial=None):
            nonlocal revision, reviewed, attempt, busy, generation
            if not alive() or busy or unresolved():
                return
            busy = True
            generation += 1
            captured_generation = generation
            enabled()
            try:
                value = initial if initial is not None else await run.io_bound(lambda: portal.policy_migration_requests(page=page))
                if not alive() or captured_generation != generation:
                    return
                if value["revision"] != revision:
                    selected.clear()
                    reviewed = None
                    consent.set_value(False)
                    preview_body.clear()
                revision = value["revision"]
                # Focus is presentation only and cannot alter known mutation outcomes.
                try:
                    await client.run_javascript("const list = document.querySelector('[data-testid=migration-list]'); if (list?.contains(document.activeElement)) document.querySelector('[data-testid=migration-receipt]')?.focus({preventScroll:true});")
                except Exception:
                    pass
                if not alive() or captured_generation != generation:
                    return
                listing.clear()
                with listing:
                    if not value["items"]:
                        ui.label(L("沒有使用舊政策且仍待 Head 審核的申請。", "No older-policy requests are awaiting Head review."))
                    for item in value["items"]:
                        with ui.column().classes("w-full gap-1 py-2"):
                            label = " / ".join(duty_label(entry) for entry in item["proposal"]["before"]) or L("補當值豁免", "Reciprocal waiver")
                            checkbox = ui.checkbox(label, value=item["id"] in selected,
                                on_change=lambda event, item=item: select_item(item, event.value)).classes("w-full min-h-11").style("overflow-wrap:anywhere").props(f'data-testid=migration-select data-request-id={item["id"]}')
                            controls.append(checkbox)
                            ui.label(L("原審核政策", "Previous review policy")+f' v{item["policyRevision"]}')
                            ui.link(L("查看申請", "View request"), "/members/head/exchanges/"+item["id"]).classes("min-h-11")
                            ui.separator()
                    _pager(value, show_page, prefix="migration")
                summary.set_text(L(f"已選 {len(selected)} 項 · 目標政策 v{revision}", f"{len(selected)} selected · target policy v{revision}"))
                controls[:] = [element for element in controls if not element.is_deleted]
                enabled()
            except PermissionError:
                if alive() and captured_generation == generation:
                    deny()
            except Exception:
                if alive() and captured_generation == generation:
                    say(L("列表未更新；選擇保留，請重新整理。", "List refresh failed; selections retained. Retry."))
            finally:
                busy = False
                enabled()

        async def review():
            nonlocal busy, reviewed, attempt, generation
            if not alive() or busy or unresolved():
                return
            if not 1 <= len(selected) <= 20:
                receipt.set_text(L("請選取 1–20 份待審申請。", "Select 1–20 pending requests."))
                return
            captured_items, captured_revision = deepcopy(list(selected.values())), revision
            busy = True
            generation += 1
            captured_generation = generation
            enabled()
            try:
                value = await run.io_bound(lambda: portal.preview_policy_migration(captured_items, expected_revision=captured_revision))
                if not alive() or captured_generation != generation:
                    return
                reviewed, attempt = deepcopy(value), None
                consent.set_value(False)
                preview_body.clear()
                with preview_body:
                    ui.label(L("核對變更（尚未提交）", "Review changes (not submitted)")).classes("font-semibold")
                    for item in value["items"]:
                        with ui.column().classes("w-full gap-2 py-2").props("data-testid=migration-reviewed-item"):
                            for before, after in zip(item["proposal"]["before"], item["proposal"]["after"]):
                                ui.label(duty_label(before)+" → "+duty_label(after)).style("overflow-wrap:anywhere")
                            if not item["eligible"]:
                                ui.label(L("不能遷移；請取消選取並核對申請：", "Cannot migrate; deselect and review the request: ")+blocked_label(item["blockedReason"])).props("role=status")
                            else:
                                ui.label(f'v{item["oldRevision"]} → v{item["newRevision"]} · '+L("確認後：", "After confirmation: ")+status_label(item["nextStatus"], item["proposal"].get("kind")))
                                for field, change in item["changes"].items():
                                    title = {"general_review": L("一般審核", "General review"), "near_start": L("臨近開始", "Near start"),
                                        "waiver_review": L("豁免審核", "Waiver review")}[field]
                                    ui.label(title+"："+review_label(change["before"])+" → "+review_label(change["after"]))
                                ui.label(L("審核路由：", "Review route: ")+review_label(item["oldReview"])+" → "+review_label(item["newReview"]))
                                application = {"IMMEDIATE": L("立即套用", "Immediate"), "AWAITING_PUBLICATION": L("等待明確套用", "Awaiting explicit application"),
                                    "OBLIGATION_ONLY": L("只處理補當值，保留原更表", "Update the return duty only. Keep the roster unchanged.")}[item["applicationMode"]]
                                ui.label(L("原套用方式保留：", "Original application mode retained: ")+application)
                receipt.set_text(L("核對完成，尚未改動申請或當值。", "Review complete; requests and duties are unchanged."))
            except PermissionError:
                if alive() and captured_generation == generation:
                    deny()
            except Exception:
                if alive() and captured_generation == generation:
                    reviewed = None
                    say(L("無法完成核對；選擇及原因保留，請重新整理。", "Review failed; selections and reason retained. Refresh."))
            finally:
                busy = False
                enabled()

        async def dispatch_original():
            nonlocal busy, generation
            if not alive() or busy or attempt is None:
                return
            captured = attempt
            busy = True
            captured["state"] = "in_flight"
            generation += 1
            captured_generation = generation
            enabled()
            try:
                try:
                    raw = await run.io_bound(lambda: portal.apply_policy_migration(deepcopy(captured["items"]),
                        expected_revision=captured["revision"], reason=captured["reason"], confirmed=True,
                        command_id=captured["command"]))
                except PermissionError:
                    if alive() and captured_generation == generation:
                        deny()
                    return
                except Exception:
                    captured["state"] = "unknown"
                    if alive() and captured_generation == generation:
                        say()
                    return
                if not alive() or captured_generation != generation:
                    return
                try:
                    value, state = _migration_results(raw, captured)
                except Exception:
                    captured["state"] = "unknown"
                    say()
                    return
                # Settle validated per-request evidence before any presentation.
                # A pending/unknown suffix remains owned by this exact captured attempt.
                captured["result"], captured["state"] = value, state
                try:
                    say()
                    render_results(value)
                    await client.run_javascript("document.querySelector('[data-testid=migration-receipt]')?.focus({preventScroll:true})")
                except Exception:
                    if alive() and captured_generation == generation:
                        say(L("畫面未能完成更新；以上已確認結果仍然有效。",
                            "The display could not finish updating; confirmed results remain valid."))
            finally:
                busy = False
                if captured["state"] == "in_flight":
                    captured["state"] = "unknown"
                    if alive() and captured_generation == generation:
                        say()
                enabled()

        def render_results(value):
            results.clear()
            with results:
                for item in value["items"]:
                    with ui.column().classes("w-full gap-1").props("data-testid=migration-result"):
                        if item["confirmed"]:
                            saved = item["receipt"]
                            ui.label(status_label(saved["status"], saved["proposal"].get("kind")))
                            ui.label(L("政策遷移已提交；不是 Head 批准。", "Policy migration committed; not Head approval."))
                            ui.label(f'v{saved["version"]} · '+L("審核政策", "review policy")+f' v{saved["policyRevision"]}')
                            if saved["backupStatus"] == "pending":
                                ui.label(L("已提交，備份待修復；沒有回滾。", "Committed, backup recovery pending; not rolled back."))
                        else:
                            ui.label(L("尚未確認此項；請核對目前狀態或以原指令重試。", "This result is unconfirmed; review its current state or retry the original command."))
                        ui.link(L("核對持久申請", "Review persistent request"), "/members/head/exchanges/"+item["id"]).classes("min-h-11")
                if value["notAttempted"]:
                    ui.label(L(f'另有 {len(value["notAttempted"])} 項未執行。', f'{len(value["notAttempted"])} additional requests were not attempted.'))

        async def apply():
            nonlocal attempt
            if not alive() or busy or unresolved():
                return
            # A second click with unchanged settled intent is presentation only.
            if attempt is not None and attempt["state"] == "settled":
                say()
                return
            if not reviewed or not all(item["eligible"] for item in reviewed["items"]) or not consent.value:
                say(L("請先核對可遷移項目並明確確認。", "Review eligible items and explicitly confirm."))
                return
            try:
                attempt = _migration_attempt(reviewed, revision, note.value)
            except (ValueError, KeyError, TypeError):
                say(L("核對內容已失效；請重新核對。", "The review is no longer valid; review again."))
                return
            await dispatch_original()

        async def retry_original():
            if alive() and not busy and unresolved():
                await dispatch_original()

        def reason_changed():
            nonlocal attempt
            if alive() and not busy and not unresolved():
                attempt = None
                consent.set_value(False)
                enabled()
        note.on_value_change(reason_changed)
        review_button = ui.button(L("核對所選政策變更", "Review selected policy changes"), on_click=review).classes("min-h-11").props("outline data-testid=migration-review")
        apply_button = ui.button(L("確認套用所選政策", "Confirm selected policy migration"), on_click=apply).classes("min-h-11").props("data-testid=migration-apply")
        refresh_button = ui.button(L("重新整理列表", "Refresh list"), on_click=lambda: show_page()).classes("min-h-11").props("flat data-testid=migration-refresh")
        retry_notice = ui.label(L("重試會沿用原原因、申請版本及指令，可能完成未執行項目或修復備份。這不是唯讀查詢；不會自動重試。離開本頁不保證保留重試資料。",
            "Retry uses the original reason, request versions and commands; it may complete remaining items or recover backups. It is a write, never an automatic retry. Recovery input is not retained across navigation.")).props("role=status data-testid=migration-retry-notice")
        retry_button = ui.button(L("明確重試原批次", "Explicitly retry original batch"),
            on_click=retry_original).classes("min-h-11").props("data-testid=migration-retry")
        controls.extend((review_button, apply_button, refresh_button))
        consent.on_value_change(enabled)
        listing.props("data-testid=migration-list")
        await show_page(initial=data)
