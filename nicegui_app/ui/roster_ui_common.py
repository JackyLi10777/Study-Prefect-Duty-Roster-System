"""Shared roster UI behavior; activity pages do not import each other."""
from nicegui import context, run, ui
from nicegui_app.ui.i18n import current_locale
from nicegui_app.ui.navigation import navigate_to
from nicegui_app.ui.page_shared import _run_with_progress


def L(zh, en):
    return en if current_locale() == "en" else zh


def status_text(status):
    return {"draft": L("草稿 · 待核對", "Draft · review needed"),
            "published": L("已發布", "Published"), "withdrawn": L("已撤回", "Withdrawn")}[status]


def install_roster_styles():
    ui.add_css("""
    .sy-dated-work {width:100%;max-width:64rem;margin:0 auto;gap:1rem}
    .sy-dated-work .q-field__native,.sy-dated-work .q-field__input {font-size:16px}
    .sy-dated-work .q-btn {min-height:44px;white-space:normal}
    .sy-dated-work .q-radio,.sy-dated-work .q-checkbox {min-height:44px}
    [data-testid="dated-publish-confirm"] .sy-dialog--alert > .sy-dialog-content {display:flex;flex-direction:column;gap:12px}
    [data-testid="dated-publish-confirm"] .sy-dialog-content > .nicegui-column:empty,
    [data-testid="dated-publish-confirm"] .sy-dialog-content > :has(> [data-testid="dated-publish-recovery"]:only-child:empty) {display:none}
    [data-testid="dated-publish-confirm"] .sy-dialog--alert :is(.q-btn,.q-checkbox) {min-height:44px;white-space:normal}
    [data-testid="dated-confirm-publish"]:disabled::before {box-shadow:none}
    .sy-dated-days {position:sticky;top:var(--sy-header-height,64px);z-index:3;background:var(--sy-surface,#fff);padding:.4rem 0}
    .sy-dated-days .q-btn {flex:1;min-width:0;padding:4px;font-size:13px}
    .sy-dated-days.sy-cp-days {overflow-x:auto;max-width:100%}
    .sy-cp-days .q-btn {flex:0 0 64px}
    .sy-dated-cell {width:100%;border-bottom:1px solid var(--sy-border,#d5e0df);padding:.8rem 0;gap:.3rem}
    .sy-dated-cell .q-btn {width:100%;text-align:left;justify-content:flex-start}
    .sy-dated-dock {gap:6px;background:var(--sy-surface,#fff);border:1px solid var(--sy-border,#d5e0df);padding:.7rem;border-radius:12px;width:100%}
    .sy-dated-receipt {white-space:pre-line;overflow-wrap:anywhere;width:100%}
    .sy-dated-dock>.row {align-items:center;gap:6px}
    .sy-daily-heading,.sy-daily-line {display:flex;align-items:center;justify-content:space-between;gap:.5rem .75rem;flex-wrap:wrap;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
    .sy-daily-heading,.sy-daily-current {color:var(--sy-muted);font-size:.875rem}
    .sy-daily-heading {padding-bottom:.5rem}
    .sy-daily-actions {padding-block:.625rem;border-top:1px solid var(--sy-line);background:var(--sy-surface)}
    .sy-daily-actions .q-btn {min-height:44px}
    @media(min-height:32rem) {
        .q-dialog__inner > .sy-dialog--sheet:has(.sy-daily-actions) {
            padding-bottom:0 !important;scroll-padding-bottom:calc(5rem + env(safe-area-inset-bottom))
        }
        .sy-daily-actions {position:sticky;bottom:0;z-index:1;padding-bottom:calc(.625rem + env(safe-area-inset-bottom))}
    }
    .sy-daily-line {padding-block:.625rem;border-top:1px solid var(--sy-line)}
    .sy-daily-line>div:first-child {flex:1 1 8rem;min-width:0}
    .sy-daily-fields {display:grid;gap:.375rem;flex:1.25 1 9rem;min-width:0;grid-template-columns:minmax(0,1fr)}
    .sy-daily-line>[role] {flex-basis:100%}
    .sy-daily-line>[data-daily-submitted] {max-width:60%}
    @media(max-width:600px) {
        .sy-dated-dock .sy-action {flex:1 1 auto;min-height:44px}
        .sy-dated-dock [data-testid=dated-publish] {flex-basis:100%}
    }
    """)


async def run_roster_action(call, *, on_settled=None, conflict_receipt=None, progress="roster", on_denied=None):
    # asyncio callbacks preserve ContextVars, but NiceGUI's slot stack is
    # task-owned. Re-enter the originating slot for labels, locale and JS.
    settlement_slot = context.slot if on_settled is not None else None
    def settle_in_page(result):
        with settlement_slot:
            on_settled(result)
    def reveal_receipt(_):
        # A captured attempt already explains the result. A second notice
        # can obscure controls or claim a write failed when its outcome is unknown.
        if not conflict_receipt.is_deleted:
            ui.run_javascript(f"document.getElementById('{conflict_receipt.html_id}')?.scrollIntoView({{block:'center'}})")

    reveal = reveal_receipt if conflict_receipt is not None else None
    result = await _run_with_progress(call, title_key=f"progress_{progress}_title",
        working_key=f"progress_{progress}_working", icon="event_available", success_feedback=False,
        on_settled=settle_in_page if on_settled is not None else None,
        on_conflict=reveal, on_failure=reveal, on_denied=on_denied)
    from nicegui_app.services.publication_types import PublicationCommandResult
    if isinstance(result, PublicationCommandResult):
        from nicegui_app.ui.access_control import flush_publication_revocations
        from nicegui_app.runtime import get_workflow
        from nicegui_app.access_context import AccessMode
        from nicegui_app.runtime import current_page_context
        if current_page_context().principal.mode is not AccessMode.MEMBER:
            await flush_publication_revocations(get_workflow(), result.snapshot.identity)
    return result


def show_backup_recovery(label):
    with label.parent_slot:
        from nicegui_app.access_context import AccessMode
        from nicegui_app.runtime import current_page_context
        if current_page_context().principal.mode is AccessMode.MEMBER:
            ui.label(L('請聯絡負責備份的人員，毋須重新提交已儲存的操作。',
                       'Contact the person responsible for backups. Leave saved changes as they are.'))
            return
        ui.button(L("前往備份與復原", "Open backup and recovery"), on_click=lambda: navigate_to("/settings")).props("outline data-testid=dated-backup-recovery")


def show_receipt(label, result, *, published_change=""):
    state = L("已發布", "Published") if published_change else L("已儲存", "Saved")
    if result.backup_status == "pending":
        state += L("，但備份待修復；暫停後續寫入", "; backup repair required before further changes")
    text = f"{state} · v{result.snapshot.version}"
    label.set_text(f"{text} · {published_change}" if published_change else text)
    show_command_reference(label, result.command_id)
    if result.backup_status == "pending":
        show_backup_recovery(label)


def show_command_reference(label, command):
    reference = getattr(label, "_sy_receipt_reference", None)
    if reference is None or reference.is_deleted:
        with label.parent_slot:
            with ui.expansion(L("追溯資料", "Reference details")).classes("w-full") as box:
                reference = ui.label().classes("text-sm").style("overflow-wrap:anywhere")
        label._sy_receipt_reference_box = box
        label._sy_receipt_reference = reference
    reference.set_text(L("操作參考編號：", "Command reference: ") + command)


def clear_command_reference(label):
    box = getattr(label, "_sy_receipt_reference_box", None)
    if box is not None and not box.is_deleted:
        box.delete()
    label._sy_receipt_reference = label._sy_receipt_reference_box = None


async def read_original_roster_result(reader, command, matches):
    try:
        result = await run.io_bound(reader, command_id=command)
        return result if matches(result) else None
    except PermissionError:
        raise
    except Exception:
        return None


def original_roster_result_unavailable():
    return L("仍未查到收據。請留在本頁再核對，或重試原操作。重試可完成操作或取回原收據。",
             "No receipt yet. The outcome remains unknown. Check again here or retry the same action to complete it or retrieve the receipt.")


def show_readback_backup_status(label, result):
    # Pending already has its own receipt and recovery guidance.
    if result.backup_status == "verified":
        label.set_text(label.text + " · " + L("備份已核實", "Backup verified"))
    elif result.backup_status == "not_required":
        reference = getattr(label, "_sy_receipt_reference", None)
        if reference is not None and not reference.is_deleted:
            reference.set_text(reference.text + " · " + L("毋須另行備份", "No separate backup required"))
