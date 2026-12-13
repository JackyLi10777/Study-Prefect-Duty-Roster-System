"""Explicit draft conflict review: read current state, review, then stage locally."""
from nicegui_app.ui.date_display import date_range_text
from nicegui import run, ui
from roster_core.schedule_draft import draft_kind
from roster_policy.configurable import row_for_seat

from nicegui_app.ui.components import dialog
from nicegui_app.ui.business_labels import display_business_name
from nicegui_app.ui.roster_ui_common import L


async def review_draft_version(workflow, editor, receipt, refresh):
    if editor.saving or editor.recovery_pending:
        return
    generation, original = editor.generation, editor.snapshot

    def read_current():
        latest = workflow.dated_draft_snapshot(original.schedule_id)
        entries = workflow.dated_roster_summaries(draft_id=original.schedule_id,
            mode=draft_kind(latest.draft))
        if not entries or entries[0].route_id != original.schedule_id or entries[0].status != "draft":
            raise ValueError("This draft is no longer editable.")
        if workflow.pending_backup_obligation_count():
            raise ValueError("A committed operation requires backup repair.")
        return latest

    editor.saving = True
    refresh()
    try:
        latest = await run.io_bound(read_current)
    except Exception:
        receipt.set_text(L("未能核對，修改仍保留。請檢查連線、發布狀態或設定中的備份恢復。",
                           "Review failed; local changes remain. Check the connection, publication status or backup recovery in Settings."))
        return
    finally:
        editor.saving = False
        if not receipt.is_deleted:
            refresh()
    if receipt.is_deleted:
        return
    if latest == original:
        receipt.set_text(L("草稿版本未變。本頁修改仍在，可重試儲存同一項修改。",
                           "The server version is unchanged. Local edits remain; retry the same save."))
        return
    before = {cell.key: cell for cell in original.draft.cells}
    current = {cell.key: cell for cell in latest.draft.cells}
    # A lock added by another editor wins. Do not carry an old choice past it.
    newly_locked = (set(latest.draft.locks) - set(original.draft.locks)) & editor.changed_keys
    try:
        if not editor.dirty:
            editor.accept_rebase(latest, expected_generation=generation)
            refresh()
            receipt.set_text(L(f"已載入最新草稿 · v{latest.version}", f"Latest draft loaded · v{latest.version}"))
            return
        proposal = editor.review_rebase(latest, keep_saved=newly_locked)
    except ValueError:
        receipt.set_text(L("未能合併。新版的席位或當值資格已改變。請先撤銷有衝突的修改，再核對新版。",
                           "The new roster has different seats or eligibility. Undo conflicting edits and review again."))
        return
    after = {cell.key: cell for cell in proposal.preview.cells}

    def label(cell, locks):
        name = cell.prefect_name or (L("停開", "Closed") if cell.state == "closed" else L("空缺", "Vacant"))
        return name + (L(" · 鎖定", " · Locked") if cell.key in locks else "")

    local_cells = {cell.key: cell for cell in editor.preview.cells} if newly_locked else {}
    choices = {}
    def update_choice(_=None):
        feedback.set_visibility(False)
        confirm.set_enabled(not editor.saving and all(item.value for item in choices.values()))

    with dialog(title=L("核對最新草稿", "Review the latest draft"),
                description=L(f"v{original.version} → v{latest.version}。未修改的席位沿用新版。這一步不儲存或發布。",
                    f"v{original.version} → v{latest.version}. Other seats keep their saved assignments. This does not save or publish."),
                presentation="alert", test_id="dated-rebase-review") as modal:
        for index, key in enumerate(sorted(editor.changed_keys, key=lambda item: item.value)):
            row = row_for_seat(latest.draft.schedule, key)
            post = display_business_name(key.business, row.business_name, custom_display=row.custom_display)
            day = date_range_text(key.duty_date, key.duty_date)
            seat = L(f"第\u00a0{key.seat_index}\u00a0席", f"Seat\u00a0{key.seat_index}")
            saved, local = label(current[key], latest.draft.locks), label(after[key], proposal.locks)
            concurrent = before[key].prefect_id != current[key].prefect_id
            with ui.column().classes("w-full gap-1"):
                heading = ui.label(f"{day}\n{post} · {seat}").classes("font-semibold whitespace-pre-line")
                if key in newly_locked:
                    ui.label(L(f"新版 · {saved}", f"Saved · {saved}"))
                    if key in editor.pending and editor.pending[key] != current[key].prefect_id:
                        local_name = label(local_cells[key], editor.locks)
                        choices[key] = ui.checkbox(L(f"保留新版，捨棄本頁的選擇（{local_name}）",
                            f"Keep saved duty and discard my edit ({local_name})"), on_change=update_choice)
                elif concurrent and key in proposal.changed_keys:
                    original_label = label(before[key], original.draft.locks)
                    ui.label(L(f"原安排為 {original_label}。請選擇要保留的安排。", f"Previously {original_label}. Choose which assignment to keep."))
                    choices[key] = ui.radio({
                        "saved": L(f"新版 · {saved}", f"Saved · {saved}"),
                        "local": L(f"本頁 · {local}", f"My edit · {local}"),
                    }, on_change=update_choice)
                elif key in proposal.changed_keys:
                    ui.label(f"{saved} → {local}")
                else:
                    ui.label(L(f"已在新版儲存 · {saved}", f"Already saved · {saved}"))
                if key in choices:
                    choices[key].classes("w-full").props(f"aria-labelledby={heading.html_id} data-testid=dated-rebase-choice-{index}")
        feedback = ui.label().props("role=alert")
        feedback.set_visibility(False)

        async def accept():
            if editor.saving or editor.generation != generation or any(not item.value for item in choices.values()):
                return
            keep = newly_locked | {key for key, item in choices.items() if item.value == "saved"}
            for item in choices.values():
                item.disable()
            editor.saving = True
            confirm.disable()
            refresh()
            try:
                checked = await run.io_bound(read_current)
                if modal.is_deleted or not modal.value:
                    return  # Dismissal while reading must not stage a merge.
                if checked != latest:
                    raise ValueError("The server changed again during review.")
                editor.saving = False
                try:
                    editor.accept_rebase(latest, expected_generation=generation, keep_saved=keep)
                except ValueError:
                    feedback.set_text(L("這組選擇未能一併套用。請核對重複當值或鎖定的席位。",
                        "These choices cannot be applied together. Check for duplicate duties or locked seats."))
                    for item in choices.values():
                        item.enable()
                    update_choice()
                    feedback.set_visibility(True)
                    return
                receipt.set_text(L("已在本頁合併新版，尚未儲存。請核對表格後儲存修改。" if editor.dirty else "目前已儲存版本已包含本頁選擇，沒有待儲存修改。",
                    "Merged locally, not saved. Review the table before saving." if editor.dirty else "The current saved version already contains these choices; nothing remains to save."))
                modal.close()
            except Exception:
                receipt.set_text(L("核對期間資料又有變更或連線失敗；未合併，本頁修改仍保留。請重新核對。",
                                   "Data changed again or the connection failed. Nothing was merged; local edits remain. Review again."))
                modal.close()
            finally:
                editor.saving = False
                if not receipt.is_deleted:
                    refresh()
        with ui.row().classes("w-full gap-2"):
            confirm = ui.button(L("套用至本頁", "Apply to this page"), on_click=accept).props("no-caps data-testid=dated-rebase-accept")
            ui.button(L("取消", "Cancel"), on_click=modal.close).props("flat no-caps")
        update_choice()
    modal.on("hide", modal.delete)
    await modal
