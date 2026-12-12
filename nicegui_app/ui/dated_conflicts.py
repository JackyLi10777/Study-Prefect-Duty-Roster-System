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
    try:
        proposal = editor.review_rebase(latest)
    except ValueError:
        receipt.set_text(L("本頁修改與新版的當值安排、鎖定或資格衝突。修改尚未合併或儲存，請先撤銷有衝突的項目，再核對新版。",
                           "Current seats, locks or eligibility conflict with local edits. Nothing was merged or saved. Undo conflicting local edits and review again."))
        return
    before = {cell.key: cell for cell in original.draft.cells}
    current = {cell.key: cell for cell in latest.draft.cells}
    after = {cell.key: cell for cell in proposal.preview.cells}

    def label(cell):
        return cell.prefect_name or L("空缺", "Vacant")

    with dialog(title=L("核對新版並保留本頁修改", "Review current version and retain local edits"),
                description=L(f"v{original.version} → v{latest.version}。只合併你改過的項目，其他已儲存安排保留。這一步不儲存或發布。",
                    f"v{original.version} → v{latest.version}. Carry over only your edits; retain other saved assignments. This does not save or publish."),
                presentation="alert", test_id="dated-rebase-review") as modal:
        for key in sorted(editor.changed_keys, key=lambda item: item.value):
            row = row_for_seat(latest.draft.schedule, key)
            title = display_business_name(key.business, row.business_name, custom_display=row.custom_display)
            ui.label(f"{date_range_text(key.duty_date, key.duty_date)} · {title} · {key.seat_index}").classes("font-semibold")
            ui.label(L(f"原畫面：{label(before[key])}", f"Original: {label(before[key])}"))
            ui.label(L(f"目前已儲存：{label(current[key])}", f"Saved now: {label(current[key])}"))
            ui.label(L(f"本頁選擇：{label(after[key])}", f"Your choice: {label(after[key])}"))
            if (key in editor.locks) != (key in original.draft.locks):
                ui.label(L("本頁選擇：鎖定" if key in editor.locks else "本頁選擇：解除鎖定",
                           "Your choice: lock" if key in editor.locks else "Your choice: unlock"))
        async def accept():
            if editor.saving or editor.generation != generation:
                return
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
                editor.accept_rebase(latest, expected_generation=generation)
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
        confirm = ui.button(L("將本頁選擇套入新版（未儲存）", "Apply my choices to current version (unsaved)"), on_click=accept).props("data-testid=dated-rebase-accept")
        ui.button(L("取消，保留原畫面", "Cancel, retain original page"), on_click=modal.close).props("flat")
    modal.on("hide", modal.delete)
    await modal
