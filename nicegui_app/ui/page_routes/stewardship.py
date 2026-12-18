"""NiceGUI route registrations grouped by operator domain."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import json

from nicegui import app, events, run, ui

from nicegui_app.observability import record_operator_failure
from nicegui_app.release_evidence import load_release_evidence
from nicegui_app.runtime import get_workflow
from nicegui_app.ui.acceptance_readiness import (
    ACCEPTANCE_SESSIONS,
    acceptance_check_counts,
    build_supervised_acceptance_worksheet,
)
from nicegui_app.ui.date_display import history_time_text
from nicegui_app.ui.downloads import deliver_generated_download
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import t
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.lazy_sections import ResponsiveTabs
from nicegui_app.ui.maintenance_guidance import maintenance_guidance
from nicegui_app.ui.music import render_guest_music_settings, render_music_library_settings
from nicegui_app.ui.navigation import navigate_to
from nicegui_app.ui.page_access import is_guest_mode as _is_guest_mode
from nicegui_app.ui.page_shared import (
    _OPERATION_FAILED,
    _run_with_progress,
    _tone_badge,
)
from nicegui_app.ui.reference_navigation import render_page_toc, render_reference_pager
from nicegui_app.ui.restore_controls import RestoreControls
from nicegui_app.ui.shell import page_shell


def _register_maintenance_leave_guard(locked):
    from nicegui_app.ui.operation_gate import OPERATION_LOCK_KEY
    from nicegui_app.ui.trial_navigation import register_page_leave_guard, confirm_native_page_leave
    client = ui.context.client
    def pending():
        return bool(app.storage.client.get(OPERATION_LOCK_KEY)) or locked()
    async def leave():
        if pending():
            ui.notify(L('原維護工作仍在處理或結果待核對；請保留本頁，勿重做。',
                'Original maintenance work is active or unresolved. Retain this page; do not repeat it.'), type='warning')
            return False
        accepted = await confirm_native_page_leave()
        return accepted is True and not getattr(client, 'is_deleted', False) and not pending()
    register_page_leave_guard(leave)
    return leave


def _latest_backup_text(overview, guest):
    status = overview["status"]
    if guest:
        return L("已建立", "Saved in memory") if status["latestPath"] else L("未建立", "Not yet created")
    verification = status["latestVerification"]
    if not status["latestPath"]:
        if status.get("latestSuccess") is False:
            return L("上次備份失敗", "Last backup failed")
        return L("未有紀錄", "No record")
    if not verification or verification.get("reasonCode") == "not_rechecked":
        return L("待核對", "Not checked yet")
    if verification.get("valid"):
        return t("backup_last_observed_valid")
    return L("核對未通過", "Check failed")


def _backup_time_text(overview):
    status = overview["status"]
    checked = (status["latestVerification"] or {}).get("checkedAt")
    if checked:
        return t("backup_checked_time", time=history_time_text(checked, seconds=True))
    return t("backup_evidence_time", time=history_time_text(overview["evidenceGeneratedAt"], seconds=True))


@ui.page("/handover")
async def handover_page() -> None:
    workflow = get_workflow()
    overview = await run.io_bound(workflow.backup_overview)
    readiness = overview["readiness"]
    guest = _is_guest_mode()
    guidance = maintenance_guidance(overview, guest=guest)
    archive_available = guest or await run.io_bound(workflow.supports_school_year_archive)
    release_evidence = load_release_evidence()
    rollover_state = None
    with page_shell("/handover"):
        _register_maintenance_leave_guard(lambda: bool(rollover_state and (
            rollover_state['checking'] or rollover_state['in_flight'] or rollover_state['outcome'] == 'unknown')))
        ui.label(L("交接與核驗", "Handover and readiness")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        with ui.element("section").classes("sy-handover-hero w-full").props(
            f'aria-label="{attr(t("handover"))}"'
        ):
            ui.icon("handshake").classes("sy-handover-hero-icon").props("aria-hidden=true")
            ui.label(t("handover_intro")).classes("sy-handover-hero-copy")
        render_page_toc(
            (
                ("handover-readiness-section", "handover_readiness_title"),
                ("handover-steps-section", "handover_steps_title"),
                ("handover-rollover-section", "school_year_rollover_title"),
                ("handover-acceptance-section", "acceptance_title"),
            )
        )
        with ui.element("section").classes("sy-handover-readiness-grid w-full").props(
            f'id=handover-readiness-section aria-label="{attr(t("handover_readiness_title"))}" '
            'data-testid=handover-readiness-grid'
        ):
            for label, count in (("handover_prefects_ready", "activePrefectCount"),
                                 ("handover_rosters_ready", "rosterCount")):
                with ui.element("article").classes("sy-handover-readiness-card"):
                    ui.label(t(label)).classes("text-sm text-[var(--sy-muted)]")
                    ui.label(str(readiness[count])).classes("text-xl font-semibold")
            with ui.element("article").classes("sy-handover-readiness-card").props(
                "role=status aria-live=polite aria-atomic=true"
            ) as backup_row:
                ui.label(L("演示模式檢查點", "Demo checkpoint") if guest else t("handover_backup_ready")).classes(
                    "text-sm text-[var(--sy-muted)]")
                backup_result = ui.label(_latest_backup_text(overview, guest)).classes("text-base font-semibold").props(
                    "data-testid=handover-backup-result"
                )
                backup_time = ui.label(_backup_time_text(overview)).classes(
                    "sy-backup-time text-xs text-[var(--sy-muted)]"
                ).props("data-testid=handover-backup-evidence-time")

        async def recheck_latest() -> None:
            if backup_row.is_deleted or not recheck_button.enabled:
                return
            recheck_button.disable()
            try:
                result = await _run_with_progress(
                    lambda: workflow.backup_overview(refresh=True),
                    title_key="backup_recheck_now", working_key="backup_recheck_working",
                    icon="refresh", success_feedback=False,
                )
                if result is _OPERATION_FAILED or backup_row.is_deleted:
                    return
                backup_result.set_text(_latest_backup_text(result, guest))
                backup_time.set_text(t("backup_scan_time", time=history_time_text(
                    result["evidenceGeneratedAt"], seconds=True)))
            finally:
                if not backup_row.is_deleted:
                    recheck_button.enable()

        with ui.row().classes("sy-backup-actions w-full items-center gap-3 flex-wrap"):
            recheck_button = ui.button(t("backup_recheck_now"), icon="refresh", on_click=recheck_latest).props(
                "outline data-testid=handover-backup-recheck")
            if not guest:
                ui.button(L("備份與復原", "Backup and recovery"), icon="settings_backup_restore",
                          on_click=lambda: navigate_to("/settings?task=maintenance")).props(
                    "flat data-testid=handover-open-backups")

        with ui.card().classes("sy-surface sy-operations-panel w-full p-6").props(
            f'id=handover-steps-section aria-label="{attr(t("handover_steps_title"))}"'
        ):
            ui.label(t("handover_steps_title")).classes("text-lg font-semibold").props("role=heading aria-level=2")
            for key in ("handover_step_one", "handover_step_two", "handover_step_three", "handover_step_four"):
                ui.label(guidance[key] if key in guidance else t(key)).classes("text-sm leading-6")
            if guest:
                ui.link(t('open_backup_settings'), '/settings?task=maintenance').classes('min-h-11 inline-flex items-center').props(
                    'data-testid=handover-maintenance-guidance')
            from nicegui_app.contact import public_operator_contact
            from nicegui_app.ui.handover_contacts import handover_contacts
            handover_contacts(audience='guest' if guest else 'operator',
                              contacts=None if guest else {'operator': public_operator_contact()})

        with ui.element("section").classes("sy-school-year-rollover sy-operations-panel w-full").props(
            f'id=handover-rollover-section aria-label="{attr(t("school_year_rollover_title"))}" '
            'data-testid=school-year-rollover'
        ):
            with ui.row().classes("w-full items-start gap-4 no-wrap"):
                ui.icon("event_repeat").classes("sy-school-year-rollover-icon").props("aria-hidden=true")
                with ui.column().classes("gap-1 grow min-w-0"):
                    ui.label(t("school_year_rollover_title")).classes("sy-school-year-rollover-title").props("role=heading aria-level=2")
                    if archive_available:
                        ui.label(t("school_year_rollover_intro")).classes("sy-school-year-rollover-copy")
                        safety = "school_year_rollover_guest_safety" if guest else "school_year_rollover_safety"
                        ui.label(t(safety)).classes("sy-school-year-rollover-safety")
                    else:
                        ui.label(t("school_year_rollover_policy_unavailable")).classes("sy-school-year-rollover-copy")

            if archive_available and readiness["activePrefectCount"] > 0:
                confirmation_phrase = t("school_year_rollover_confirmation_phrase")
                rollover_state = dict(checking=False, in_flight=False, outcome='ready', result=None)
                with ui.column().classes('w-full gap-2') as rollover_result_area:
                    rollover_receipt = ui.label().classes('whitespace-pre-line break-words').props(
                        'role=status aria-live=polite tabindex=-1 data-testid=school-year-rollover-result')
                    rollover_next = ui.button(t('school_year_rollover_empty_action'), icon='arrow_forward',
                        on_click=lambda: navigate_to("/prefects")).props('outline data-testid=school-year-rollover-next')
                rollover_result_area.set_visibility(False)

                def present_rollover_result():
                    if rollover_result_area.is_deleted:
                        return
                    with rollover_result_area:
                        rollover_result_area.set_visibility(True)
                        if rollover_state['outcome'] == 'completed':
                            rollover_receipt.set_text(t('school_year_rollover_done',
                                count=int(rollover_state['result']['archivedPrefectCount'])) + '\n' + L(
                                '原封存已完成，請勿重複操作。可核對名冊後再匯入新學年名單。',
                                'The archive completed. Do not repeat it. Review the directory before importing the new-year list.'))
                            rollover_next.set_text(t('school_year_rollover_empty_action'))
                            rollover_next.set_visibility(True)
                        elif rollover_state['outcome'] == 'unknown':
                            rollover_receipt.set_text(L(
                                '原封存結果未能確認。請先核對名冊、操作紀錄及備份狀態；此頁不提供重做。',
                                'The original archive outcome is unconfirmed. Reconcile the directory, audit and backup state first. This page offers no replay.'))
                            rollover_next.set_text(L('核對目前名冊', 'Review current directory'))
                            rollover_next.set_visibility(True)
                        else:
                            rollover_receipt.set_text(L('原封存仍在處理；請等待結果，不要重新操作。',
                                'The original archive is still running. Wait for its outcome; do not repeat it.'))
                            rollover_next.set_visibility(False)

                def settle_rollover(result):
                    # Retain the actual business outcome before presentation/navigation.
                    rollover_state.update(in_flight=False, result=result,
                        outcome='unknown' if result is _OPERATION_FAILED else 'completed')
                    present_rollover_result()

                with ui.dialog() as rollover_dialog, ui.card().classes("sy-surface w-full max-w-lg p-6"):
                    ui.label(t("school_year_rollover_confirm_title")).classes("text-xl font-semibold")
                    body = "school_year_rollover_guest_confirm_body" if guest else "school_year_rollover_confirm_body"
                    ui.label(t(body)).classes(
                        "mt-2 text-sm leading-6 text-[var(--sy-muted)]"
                    )
                    confirmation = ui.input(
                        label=t("school_year_rollover_confirmation_label", phrase=confirmation_phrase)
                    ).props("autocomplete=off data-testid=school-year-rollover-confirmation").classes("w-full mt-5")
                    rollover_note = ui.label().props('role=status data-testid=school-year-rollover-note')
                    confirmation.on('compositionstart', js_handler=f"()=>{{const e=document.getElementById('c{confirmation.id}');if(e)e.dataset.composing='true';}}")
                    confirmation.on('compositionend', js_handler=f"()=>{{const e=document.getElementById('c{confirmation.id}');if(e)e.dataset.composing='false';}}")

                    def clear_rollover_confirmation():
                        confirmation.set_value('')
                        confirmation.update()
                        confirm_rollover.disable()
                        rollover_note.set_text('')
                        ui.run_javascript(f"const e=document.getElementById('c{confirmation.id}');if(e)e.dataset.composing='false';")

                    def cancel_rollover():
                        clear_rollover_confirmation()
                        rollover_dialog.close()

                    async def perform_school_year_rollover() -> None:
                        if (rollover_state['checking'] or rollover_state['in_flight']
                                or rollover_state['outcome'] != 'ready' or not rollover_dialog.value):
                            return
                        rollover_state['checking'] = True
                        confirm_rollover.disable()
                        try:
                            native = await ui.run_javascript(f"""(() => {{const e=document.getElementById('c{confirmation.id}');
                              const input=e?.matches('input')?e:e?.querySelector('input');
                              return input?{{value:input.value,composing:e.dataset.composing==='true'}}:null;}})()""")
                            if rollover_dialog.is_deleted or not rollover_dialog.value or rollover_state['outcome'] != 'ready':
                                return
                            if (not isinstance(native, dict) or type(native.get('value')) is not str
                                    or native.get('composing') is not False or native['value'].strip() != confirmation_phrase):
                                rollover_note.set_text(L('請先完成輸入法文字，並核對確認短語。原操作尚未派發。',
                                    'Finish composing and review the confirmation phrase. No operation has been dispatched.'))
                                return
                            rollover_state.update(in_flight=True, outcome='running')
                            open_rollover.disable()
                            rollover_dialog.close()
                            present_rollover_result()
                            result = await _run_with_progress(
                                workflow.prepare_new_school_year,
                                title_key='progress_school_year_rollover_title',
                                working_key='progress_school_year_rollover_guest' if guest else 'progress_school_year_rollover_working',
                                icon='event_repeat', on_settled=settle_rollover,
                            )
                            if rollover_state['in_flight'] and result is not _OPERATION_FAILED:
                                settle_rollover(result)
                            elif rollover_state['in_flight']:
                                # Progress UI can fail before its IO task settles.
                                # Only the actual callback establishes failure.
                                rollover_state['outcome'] = 'unknown'
                                present_rollover_result()
                        except Exception as error:
                            reference = record_operator_failure(error, action='school_year_rollover_view')
                            if rollover_state['in_flight']:
                                # A launcher/presentation exception does not prove
                                # that the shielded business operation has exited.
                                rollover_state['outcome'] = 'unknown'
                                present_rollover_result()
                            if not rollover_state['in_flight'] and rollover_state['outcome'] != 'ready':
                                present_rollover_result()
                                if not rollover_receipt.is_deleted:
                                    rollover_receipt.set_text(rollover_receipt.text + '\n' + L(
                                        '畫面未能完整更新；請按已保留的結果核對，勿重做。',
                                        'The view could not finish updating. Reconcile the retained outcome; do not repeat the operation.') + ' ' + reference)
                            elif rollover_state['outcome'] == 'ready' and not rollover_note.is_deleted:
                                rollover_note.set_text(L('未能讀取確認內容；原操作尚未派發。',
                                    'Confirmation could not be read. No operation was dispatched.') + ' ' + reference)
                        finally:
                            rollover_state['checking'] = False
                            if not confirm_rollover.is_deleted and rollover_state['outcome'] == 'ready':
                                update_rollover_confirmation(None)

                    with ui.row().classes("sy-mobile-actions w-full justify-end gap-3 mt-5"):
                        ui.button(t("cancel"), icon="close", on_click=cancel_rollover).props("flat data-testid=cancel-school-year-rollover")
                        confirm_rollover = ui.button(
                            t("school_year_rollover_confirm_action"),
                            icon="event_repeat",
                            on_click=perform_school_year_rollover,
                        ).props("color=negative data-testid=confirm-school-year-rollover")
                        confirm_rollover.disable()

                    def update_rollover_confirmation(event: events.ValueChangeEventArguments | None) -> None:
                        if (not rollover_state['checking'] and rollover_state['outcome'] == 'ready'
                                and str(confirmation.value or '').strip() == confirmation_phrase):
                            confirm_rollover.enable()
                        else:
                            confirm_rollover.disable()

                    confirmation.on_value_change(update_rollover_confirmation)
                    rollover_dialog.on_value_change(lambda event: clear_rollover_confirmation() if not event.value else None)

                def open_rollover_dialog():
                    if rollover_state['checking'] or rollover_state['in_flight'] or rollover_state['outcome'] != 'ready':
                        return
                    clear_rollover_confirmation()
                    rollover_dialog.open()
                    confirmation.run_method('focus')

                open_rollover = ui.button(
                    t("school_year_rollover_action"),
                    icon="event_repeat",
                    on_click=open_rollover_dialog,
                ).props("outline color=negative data-testid=open-school-year-rollover").classes("mt-4")
            elif readiness["activePrefectCount"] == 0:
                _tone_badge(t("school_year_rollover_already_empty"), "stable").classes("mt-4")
                ui.button(
                    t("school_year_rollover_empty_action"),
                    icon="upload_file",
                    on_click=lambda: navigate_to("/prefects?task=ai_import"),
                ).props("outline color=primary data-testid=open-new-directory-import").classes("mt-4")
        state_key = {
            "pass": "acceptance_status_pass",
            "running": "acceptance_status_running",
            "stale": "acceptance_status_stale",
            "fail": "acceptance_status_fail",
            "missing": "acceptance_status_missing",
            "unreadable": "acceptance_status_unreadable",
        }[release_evidence.state]
        state_body_key = f"acceptance_body_{release_evidence.state}"
        state_icon = {
            "pass": "verified_user",
            "running": "sync",
            "stale": "update",
            "fail": "error_outline",
            "missing": "pending_actions",
            "unreadable": "report_problem",
        }[release_evidence.state]
        state_tone = {
            "pass": "stable",
            "running": "action",
            "stale": "attention",
            "fail": "danger",
            "missing": "attention",
            "unreadable": "danger",
        }[release_evidence.state]
        operator_check_count, advisor_check_count = acceptance_check_counts()
        with ui.element("section").classes("sy-acceptance-panel w-full").props(
            f'id=handover-acceptance-section aria-label="{attr(t("acceptance_title"))}" '
            'data-testid=acceptance-status'
        ):
            with ui.row().classes("w-full items-start justify-between gap-4 flex-wrap"):
                with ui.row().classes("items-start gap-3 no-wrap"):
                    ui.icon("fact_check").classes("sy-acceptance-panel-icon").props("aria-hidden=true")
                    with ui.column().classes("gap-1"):
                        ui.label(t("acceptance_title")).classes("sy-acceptance-title").props("role=heading aria-level=2")
                        ui.label(t("acceptance_intro")).classes("sy-acceptance-intro")
                with ui.element("div").props(
                    "role=status aria-live=polite aria-atomic=true "
                    "data-testid=acceptance-machine-status"
                ):
                    _tone_badge(
                        t(state_key),
                        state_tone,
                        props="data-testid=acceptance-state-badge",
                    )
            with ui.element("div").classes("sy-acceptance-grid"):
                with ui.element("article").classes("sy-acceptance-card"):
                    ui.icon(state_icon).classes(f"sy-acceptance-card-icon sy-fg-{state_tone}").props("aria-hidden=true")
                    ui.label(t("acceptance_machine_title")).classes("sy-acceptance-card-kicker")
                    ui.label(t(state_key)).classes("sy-acceptance-card-title")
                    ui.label(t(state_body_key)).classes("sy-acceptance-card-copy")
                    if release_evidence.total_checks:
                        ui.label(
                            t(
                                "acceptance_checks_summary",
                                passed=release_evidence.passed_checks,
                                total=release_evidence.total_checks,
                            )
                        ).classes("sy-acceptance-meta")
                    if release_evidence.finished_at:
                        ui.label(
                            t(
                                "acceptance_report_time",
                                time=release_evidence.finished_at.strftime("%Y-%m-%d %H:%M UTC"),
                            )
                        ).classes("sy-acceptance-meta")
                with ui.element("article").classes("sy-acceptance-card sy-acceptance-card--human"):
                    ui.icon("groups").classes("sy-acceptance-card-icon sy-fg-attention").props("aria-hidden=true")
                    ui.label(t("acceptance_human_title")).classes("sy-acceptance-card-kicker")
                    ui.label(t("acceptance_human_required")).classes("sy-acceptance-card-title")
                    ui.label(t("acceptance_human_body")).classes("sy-acceptance-card-copy")
                    ui.label(
                        t(
                            "acceptance_role_summary",
                            operator_count=operator_check_count,
                            advisor_count=advisor_check_count,
                        )
                    ).classes("sy-acceptance-meta")
            with ui.expansion(
                t("acceptance_sessions_title", count=len(ACCEPTANCE_SESSIONS)),
                icon="checklist",
            ).classes(
                "sy-acceptance-steps w-full"
            ).props("data-testid=acceptance-human-steps"):
                ui.label(t("acceptance_sessions_intro")).classes("sy-acceptance-session-intro")
                with ui.element("ol").classes("sy-acceptance-session-grid"):
                    for index, session in enumerate(ACCEPTANCE_SESSIONS, start=1):
                        with ui.element("li").classes("sy-acceptance-session-card").props(
                            f"data-testid=acceptance-session-{session.key}"
                        ):
                            with ui.row().classes("items-start gap-3 no-wrap"):
                                ui.label(f"{index:02d}").classes("sy-acceptance-session-index")
                                ui.icon(session.icon).classes("sy-acceptance-session-icon").props(
                                    "aria-hidden=true"
                                )
                                with ui.column().classes("gap-1 min-w-0"):
                                    ui.label(t(session.title_key)).classes("sy-acceptance-session-title")
                                    ui.label(t(session.body_key).replace("教師顧問", "顧問老師")).classes("sy-acceptance-session-copy")
                            with ui.row().classes("items-center gap-2 flex-wrap"):
                                ui.label(t(session.role_key).replace("教師顧問", "顧問老師")).classes("sy-acceptance-session-role")
                                ui.label(
                                    t("acceptance_matrix_items", ids=", ".join(session.check_ids))
                                ).classes("sy-acceptance-session-ids")
                            ui.label(t("acceptance_external_record")).classes(
                                "sy-acceptance-session-record"
                            )
                            ui.button(
                                t(
                                    "acceptance_open_workspace",
                                    destination=t(session.destination_key),
                                ),
                                icon="arrow_forward",
                                on_click=lambda route=session.route: navigate_to(route),
                            ).props(
                                f"flat color=primary data-testid=acceptance-open-{session.key}"
                            ).classes("sy-acceptance-session-action")
            with ui.row().classes("sy-acceptance-actions w-full gap-3 flex-wrap"):
                ui.button(
                    t("acceptance_download_worksheet"),
                    icon="download",
                    on_click=lambda: deliver_generated_download(
                        build_supervised_acceptance_worksheet(t),
                        "sing-yin-supervised-acceptance-checklist.md",
                        media_type="text/markdown",
                    ),
                ).props("outline color=primary data-testid=acceptance-download-worksheet")
                ui.button(
                    t("acceptance_open_guide"),
                    icon="menu_book",
                    on_click=lambda: navigate_to("/guide"),
                ).props("flat color=primary data-testid=acceptance-open-guide")
                ui.button(
                    t("open_backup_settings"),
                    icon="settings_backup_restore",
                    on_click=lambda: navigate_to("/settings"),
                ).props(
                    "flat data-testid=acceptance-open-settings "
                    "data-sy-icon-motion-mode=rotary-navigation"
                )
        ui.button(t("open_system_architecture"), icon="account_tree", on_click=lambda: navigate_to("/system-architecture")).props("flat").classes("self-start")
        render_reference_pager(previous=("/guide", "operator_guide"))


@ui.page("/settings")
async def settings_page(policy_year: int | None = None, task: str = "") -> None:
    workflow = get_workflow()
    guest = _is_guest_mode()
    overview, repair_pending = await run.io_bound(
        lambda: (workflow.backup_overview(), not guest and workflow.pending_backup_obligation_count() > 0)
    )
    status = overview["status"]
    manual_snapshot_supported = status.get("manualSnapshotSupported") is True
    manual_snapshot_label = L("建立演練記憶體檢查點", "Create a demo memory checkpoint") if guest else t("create_verified_backup")
    backup_inventory = overview["inventory"]
    # Keep the actual path as the selection key. File times are local,
    # whereas the demo adapter records its in-memory checkpoint in UTC.
    copy_times = {}
    for item in backup_inventory["items"]:
        if item["verification"].get("valid"):
            when = item["createdAt"]
            copy_times[str(item["path"])] = history_time_text(when if guest else when.astimezone(), seconds=True)
    # Put the distinction first so it remains visible in the narrow phone selector.
    # The expanded list maps the same labels to the actual files.
    times = Counter(copy_times.values())
    backup_options = {
        path: f"{position} · {label}" if times[label] > 1 else label
        for position, (path, label) in enumerate(copy_times.items(), 1)
    }
    recheck_state = dict(busy=False, reloading=False)
    restore_owner = [None]

    def restoring():
        return bool(restore_owner[0] and restore_owner[0].navigation_locked())

    async def show_backup_result(message):
        # Keep other tabs and the current restore mounted. A newer observation
        # supersedes the old file counts, choices and package action together.
        previous_status.set_visibility(False)
        if not restoring():
            previous_inventory.set_visibility(False)
        recheck_receipt.set_text(message)
        recheck_receipt.set_visibility(True)
        reload_reviewed.set_visibility(True)
        # Other settings tabs stay mounted. Check for edits after the operation.
        dirty = await ui.run_javascript("document.body.dataset.syFormDirty === 'true' || window.__syDraftDirty === true")
        if dirty is False and not maintenance_root.is_deleted and not restoring():
            ui.navigate.reload()

    async def reload_reviewed_backups() -> None:
        if maintenance_root.is_deleted or recheck_state['busy'] or recheck_state['reloading']:
            return
        recheck_state['reloading'] = True
        try:
            dirty = await ui.run_javascript("document.body.dataset.syFormDirty === 'true' || window.__syDraftDirty === true")
            if maintenance_root.is_deleted:
                return
            if type(dirty) is not bool or restoring():
                return
            if dirty:
                from nicegui_app.ui.trial_navigation import confirm_page_discard
                confirmed = await confirm_page_discard(L(
                    '重新載入會清除已選的復原點，並放棄本頁尚未儲存的修改。是否繼續？',
                    'Reloading clears the restore selection and discards unsaved changes on this page. Continue?'))
                if confirmed is not True or maintenance_root.is_deleted or recheck_state['busy'] or restoring():
                    return
                # The user has accepted leaving this document. Release only its
                # policy owner's guard and reload in the same browser turn.
                ui.run_javascript("document.body.__syPolicyCleanup?.(); window.location.reload();")
                return
            ui.navigate.reload()
        finally:
            recheck_state['reloading'] = False

    async def recheck_backups() -> None:
        if maintenance_root.is_deleted or recheck_state['busy'] or recheck_state['reloading']:
            return
        recheck_state['busy'] = True
        recheck_button.disable()
        reload_reviewed.disable()
        try:
            result = await _run_with_progress(
                lambda: workflow.backup_overview(refresh=True),
                title_key="backup_recheck_now", working_key="backup_recheck_working", icon="refresh",
                success_feedback=False,
            )
            if result is _OPERATION_FAILED or maintenance_root.is_deleted:
                return
            fresh_time = history_time_text(result["evidenceGeneratedAt"], seconds=True)
            inventory = result["inventory"]
            valid = sum(item["verification"].get("valid") is True for item in inventory["items"])
            failed = inventory["invalidCount"]
            await show_backup_result(L(
                f"{fresh_time} 核對完成。有效 {valid} 份，未通過 {failed} 份。\n如有修改，請先儲存，再載入最新清單。",
                f"{fresh_time} · {valid} valid, {failed} failed.\nSave any changes before reloading the list."))
        finally:
            recheck_state['busy'] = False
            if not maintenance_root.is_deleted:
                recheck_button.enable()
                reload_reviewed.enable()
    active_task = task if task in {"policy", "exports", "maintenance", "music"} else ("policy" if policy_year is not None else "maintenance")
    with page_shell("/settings"):
        _register_maintenance_leave_guard(restoring)
        with ui.column().classes("sy-task-heading w-full gap-2"):
            ui.label(L("設定與維護", "Settings and maintenance")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
        with ResponsiveTabs(value=active_task).classes("w-full sy-fg-action sy-task-tabs").props("data-testid=settings-task-navigation") as tabs:
            ui.tab("policy", label=L("排表政策", "Roster policy"), icon="rule").props("data-testid=settings-task-policy")
            ui.tab("exports", label=L("匯出款式", "Export profiles"), icon="table_chart").props("data-testid=settings-task-exports")
            ui.tab("maintenance", label=L("備份與復原", "Backup and recovery"), icon="settings_backup_restore").props("data-testid=settings-task-maintenance")
            ui.tab("music", label=L("音樂設定", "Music settings"), icon="library_music").props("data-testid=settings-task-music")
        def selected_task(event) -> None:
            if event.value not in {"policy", "exports", "maintenance", "music"}:
                return
            ui.run_javascript("const url=new URL(location.href);url.searchParams.set('task'," + json.dumps(event.value) + ");history.replaceState(null,'',url.pathname+url.search+url.hash);")
        tabs.on_value_change(selected_task)
        with ui.tab_panels(tabs, value=active_task, animated=False, keep_alive=True).classes("w-full bg-transparent"):
            with ui.tab_panel("policy").classes("px-0").props("data-testid=settings-policy-panel"):
                from nicegui_app.ui.policy_settings import render_policy_settings
                render_policy_settings(workflow, year=policy_year)
            with ui.tab_panel("exports").classes("px-0").props("data-testid=settings-exports-panel"):
                from nicegui_app.ui.roster_export_profiles import render_roster_export_profiles
                render_roster_export_profiles(workflow)
            with ui.tab_panel("maintenance").classes("px-0").props("data-testid=settings-maintenance-panel") as maintenance_root:
                if guest:
                    snapshot_policy_notice = L(
                        "演示模式只保留本次練習的記憶體檢查點，不是實體備份。",
                        "Demo checkpoints stay in memory for this practice session only.")
                elif repair_pending and not manual_snapshot_supported:
                    snapshot_policy_notice = L(
                        "資料已儲存，備份待修復。請主機負責人檢查備份位置及寫入權限，修復後按程序重啟服務。系統會再次嘗試備份，毋須重做原操作。",
                        "A change was saved, but its backup is pending. Ask the host operator to check the backup location and write access. "
                        "They can then restart the service to retry the backup. Please don’t resubmit the change.")
                elif repair_pending:
                    snapshot_policy_notice = L(
                        "資料已儲存，備份待修復。檢查備份位置及寫入權限後，請在下方建立已驗證的備份，毋須重做原操作。",
                        "Your change was saved. Check the backup location and write access, then create a verified backup below. No need to submit again.")
                elif not manual_snapshot_supported:
                    snapshot_policy_notice = L(
                        "此站只可使用已有的備份。日常儲存不會另建備份。",
                        "You can check and restore existing copies here. Routine saves do not create backups.")
                else:
                    snapshot_policy_notice = t("create_verified_backup_notice")
                async def create_verified_backup() -> None:
                    result = await _run_with_progress(
                        workflow.create_verified_backup,
                        title_key="progress_manual_backup_title",
                        working_key="progress_manual_backup_working",
                        icon="add_to_drive",
                    )
                    if result is not _OPERATION_FAILED and not maintenance_root.is_deleted:
                        saved = L("已建立演示模式檢查點。", "Demo checkpoint created.") if guest else t("verified_backup_created")
                        ui.notify(saved, type="positive")
                        await show_backup_result(saved + L(" 重新載入清單即可查看。", " Reload the list to see it."))

                with ui.element("section").classes(
                    "sy-settings-overview sy-settings-continuity sy-operations-panel w-full"
                ):
                    with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                        with ui.column().classes("gap-1") as previous_status:
                            ui.label(L("演示模式檢查點", "Demo checkpoint") if guest else t("handover_backup_ready")).classes(
                                "text-sm text-[var(--sy-muted)]")
                            ui.label(_latest_backup_text(overview, guest)).classes("text-xl font-semibold").props(
                                "role=heading aria-level=2 data-testid=settings-backup-result")
                            ui.label(_backup_time_text(overview)).classes(
                                "sy-backup-time text-xs text-[var(--sy-muted)]"
                            ).props("data-testid=settings-backup-evidence-time")
                        recheck_receipt = ui.label().classes('whitespace-pre-line break-words').props(
                            'role=status aria-live=polite data-testid=settings-recheck-result')
                        recheck_receipt.set_visibility(False)
                        recheck_button = ui.button(
                            t("backup_recheck_now"), icon="refresh", on_click=recheck_backups,
                        ).props("outline data-testid=settings-backup-recheck")
                    reload_reviewed = ui.button(L('重新載入最新清單', 'Reload latest list'), icon='refresh',
                        on_click=reload_reviewed_backups).props('outline data-testid=settings-reload-reviewed')
                    reload_reviewed.set_visibility(False)
                    ui.label(snapshot_policy_notice).classes(
                        "text-sm sy-fg-attention" if repair_pending else "text-sm text-[var(--sy-muted)]"
                    ).props("role=note data-testid=settings-manual-snapshot-policy")
                    if manual_snapshot_supported:
                        ui.button(manual_snapshot_label, icon="add_to_drive", on_click=create_verified_backup).props(
                            "outline data-testid=create-verified-backup-action")

                with ui.column().classes("w-full gap-4").props("data-testid=settings-backup-list") as previous_inventory:
                    with ui.row().classes("sy-backup-counts w-full items-center justify-between gap-3 flex-wrap"):
                        if backup_options:
                            count = len(backup_options)
                            summary = L(f"可供復原 {count} 份", f"Available to restore · {count}")
                        else:
                            summary = L("未有可用的檢查點", "No checkpoint to restore") if guest else t("no_verified_backup_title")
                        ui.label(summary).classes("text-base font-semibold").props(
                            "id=settings-backup-availability data-testid=settings-backup-available")
                        if backup_inventory.get("uncheckedCount"):
                            ui.label(t("backup_unchecked_count", count=backup_inventory["uncheckedCount"])).props(
                                "role=status data-testid=backup-unchecked-count"
                            ).classes("text-sm")
                    invalid_backup_count = int(backup_inventory["invalidCount"])
                    if invalid_backup_count:
                        reason_keys = {
                            "missing_file": "backup_issue_file",
                            "invalid_extension": "backup_issue_file",
                            "manifest_missing": "backup_issue_manifest",
                            "manifest_unreadable": "backup_issue_manifest",
                            "checksum_mismatch": "backup_issue_checksum",
                            "sqlite_unreadable": "backup_issue_database",
                            "integrity_failed": "backup_issue_database",
                            "schema_incomplete": "backup_issue_schema",
                            "unknown": "backup_issue_unknown",
                        }
                        with ui.element("section").classes("sy-backup-integrity-warning w-full mt-4").props(
                            'role=status aria-live=polite data-testid=invalid-backup-summary'
                        ):
                            with ui.row().classes("items-start gap-3 no-wrap"):
                                ui.icon("gpp_maybe").classes("sy-backup-integrity-warning-icon").props("aria-hidden=true")
                                with ui.column().classes("gap-1 grow"):
                                    ui.label(t("invalid_backup_summary_title", count=invalid_backup_count)).classes(
                                        "font-semibold"
                                    )
                                    ui.label(t("invalid_backup_summary_body")).classes(
                                        "text-sm leading-6 text-[var(--sy-muted)]"
                                    )
                                    with ui.row().classes("gap-2 flex-wrap mt-1"):
                                        for reason_code, count in dict(backup_inventory["invalidReasonCounts"]).items():
                                            message_key = reason_keys.get(str(reason_code), "backup_issue_unknown")
                                            _tone_badge(f"{t(message_key)} × {count}", "attention")

                    if not guest:
                        with ui.expansion(t("persistence_notice"), icon="folder_open").classes(
                            "sy-settings-continuity sy-backup-details w-full"
                        ).props("data-testid=settings-backup-details"):
                            ui.label(t("backup_last_observed_notice")).classes("text-sm text-[var(--sy-muted)]")
                            for label, path in (("database", status["databasePath"]),
                                                ("backup_directory", status["backupDirectory"]),
                                                ("handover_backup_ready", status["latestPath"])):
                                if path:
                                    ui.label(t(label)).classes("text-sm font-semibold")
                                    ui.label(str(path)).classes("sy-path-value text-sm text-[var(--sy-muted)]")
                            if backup_options:
                                ui.label(L("可用備份（檔案修改時間）", "Usable copies by file modification time")).classes(
                                    "text-sm font-semibold")
                                for name, label in backup_options.items():
                                    ui.label(f"{label} · {Path(name).name}").classes(
                                        "sy-path-value text-sm text-[var(--sy-muted)]")

                    with ui.element("section").classes(
                        "sy-operations-panel sy-settings-continuity sy-backup-package w-full"
                    ):
                        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                            ui.label(L("交接備份", "Handover copy")).classes("text-lg font-semibold").props(
                                "role=heading aria-level=2")
                            ui.button(t("handover"), icon="handshake", on_click=lambda: navigate_to("/handover")).props("flat")
                        package_label = L("下載演示說明", "Download sample note") if guest else t("handover_backup_package")
                        if backup_options:
                            ui.label(L("只下載演示說明，不包含任何資料。", "Download a sample note with no records.")
                                     if guest else t("handover_backup_package_notice")).classes("text-sm text-[var(--sy-muted)]")
                            with ui.dialog() as handover_package_dialog, ui.card().classes("sy-surface w-full max-w-md p-6"):
                                ui.label(package_label).classes("text-lg font-semibold")
                                ui.label(L("檔案只包含演示說明。", "This file contains a sample note only.")
                                         if guest else t("handover_backup_package_warning")).classes("text-sm leading-6 text-[var(--sy-muted)] mt-2")

                                async def download_handover_package() -> None:
                                    package = await _run_with_progress(
                                        workflow.build_verified_handover_package,
                                        title_key="progress_handover_title",
                                        working_key="progress_handover_working",
                                        icon="archive",
                                    )
                                    if package is not _OPERATION_FAILED:
                                        if not deliver_generated_download(
                                            package.content,
                                            package.filename,
                                            media_type="application/json" if guest else "application/zip",
                                        ):
                                            return
                                        ui.notify(L("演示說明已備妥。", "Sample note ready.") if guest
                                                  else t("handover_backup_package_ready"), type="positive")
                                        handover_package_dialog.close()

                                with ui.row().classes("sy-mobile-actions w-full justify-end gap-3 mt-5"):
                                    ui.button(t("cancel"), icon="close", on_click=handover_package_dialog.close).props("flat")
                                    ui.button(package_label if guest else t("confirm_handover_backup_package"),
                                              icon="download", on_click=download_handover_package).props("color=primary")
                            ui.button(
                                package_label,
                                icon="archive",
                                on_click=handover_package_dialog.open,
                            ).props("outline color=primary data-testid=handover-package-ready-action").classes("mt-4")
                        else:
                            ui.button(package_label, icon="archive").props(
                                "outline disable aria-disabled=true aria-describedby=settings-backup-availability "
                                "data-testid=handover-package-disabled-no-backup"
                            ).classes("mt-3")

                    with ui.element("section").classes("sy-operations-panel sy-settings-recovery w-full"):
                        ui.label(t("backup_restore")).classes("text-lg font-semibold").props("role=heading aria-level=2")
                        if backup_options:
                            ui.label(t("restore_demo_warning" if guest else "restore_warning")).classes(
                                "text-sm text-[var(--sy-muted)]")
                            restore_owner[0] = RestoreControls(workflow, backup_options, guest=guest)
                        else:
                            ui.button(t("restore_selected_backup"), icon="restore").props(
                                "outline disable aria-disabled=true aria-describedby=settings-backup-availability "
                                "data-testid=restore-disabled-no-backup"
                            ).classes("mt-3")
            with ui.tab_panel("music").classes("px-0").props("data-testid=settings-music-panel"):
                if _is_guest_mode():
                    render_guest_music_settings()
                else:
                    render_music_library_settings()
