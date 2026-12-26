"""NiceGUI route registrations grouped by operator domain."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
import asyncio
from dataclasses import dataclass
from datetime import date
import hashlib
import inspect
import json
from uuid import uuid4

from nicegui import app, events, run, ui

from nicegui_app.access_context import AccessMode, Capability, PageContext
from nicegui_app.observability import record_operator_failure
from nicegui_app.runtime import current_page_context, get_workflow, require_runtime_principal_active
from nicegui_app.services.roster_workflow import (
    PrefectInput,
    PrefectPatch,
    WorkflowConflictError,
    WorkflowError,
)
from nicegui_app.ui.service_reports import render_service_reports
from nicegui_app.ui.import_identities import review_import_identities
from nicegui_app.ui.directory_import_attempt import DirectoryImportAttempt
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.downloads import deliver_generated_download
from nicegui_app.ui.edit_sessions import (
    PrefectDirectoryFilter,
    PrefectEditSession,
    class_order_key,
    filter_prefect_directory,
)
from nicegui_app.ui.components import dialog as semantic_dialog, list_upload_button
from nicegui_app.ui.person_editor import PersonEditor
from nicegui_app.ui.search_suggestions import attach_loaded_suggestions
from nicegui_app.ui.person_editor_state import EditorSnapshotRejected, PersonEditorState
from nicegui_app.ui.prefect_editor_adapter import (
    PREFECT_EDITOR_SCHEMA, prefect_editor_values, validate_prefect_editor_values,
)
from nicegui_app.ui.html_safety import attr, text as html_text
from nicegui_app.ui.i18n import day_label, role_label, t
from nicegui_app.ui.navigation import navigate_to
from nicegui_app.ui.lazy_sections import ResponsiveTabs, render_lazy_tab
from nicegui_app.ui.page_access import (
    allows as _allows,
    render_restricted_capability as _render_restricted_capability,
)
from nicegui_app.ui.page_shared import (
    _OPERATION_FAILED,
    _delete_dialog_after_close,
    _render_responsive_table,
    _run_with_progress,
)
from nicegui_app.ui.shell import page_shell
from nicegui_app.ui.theme import current_theme
from nicegui_app.ui.preferences import directory_preference_key, personal_preference_store
from nicegui_app.ui.workflow_navigation import render_back_action
from nicegui_app.utils.prefect_file_import import (
    read_prefect_upload as _read_prefect_upload_with_limit,
    ParsedImportFile,
    PrefectFileImportError,
    WorksheetProblem,
    TARGET_FIELDS,
    parse_prefect_file,
    suggest_local_column_mapping,
    validate_target_mapping,
)
from nicegui_app.utils.prefect_import_limits import MAX_IMPORT_BYTES
from nicegui_app.utils.prefect_import import (
    ImportPreview,
    parse_prefect_import_rows,
    parse_prefect_import_text,
    prefect_import_template_csv,
)
from roster_policy import SchoolDay, is_chinese_display_name


_INLINE_FIELD_LABEL_KEYS = {
    "nameEn": "name_en",
    "form": "form",
    "className": "class_name",
    "availableDays": "availability",
    "needsMentoring": "needs_mentoring",
    "fixedGeneralDuty": "fixed_assist_day",
    "remarks": "remarks",
}


def _prefect_directory_view(
    prefects: list[dict[str, object]],
    *,
    query: str = "",
    form_filter: str = "all",
    role_filter: str = "all",
    support_filter: str = "all",
    sort_code: str = "name_asc",
) -> list[dict[str, object]]:
    """Filter and stably sort one shared desktop/mobile directory model."""

    return filter_prefect_directory(
        prefects,
        PrefectDirectoryFilter(
            query=query,
            form=form_filter,
            role=role_filter,
            support=support_filter,
            sort=sort_code,
        ),
    )


def _apply_prefect_patch_batch(
    workflow: object,
    patches: tuple[PrefectPatch, ...],
    *,
    command_id: str,
) -> dict[str, object]:
    """Delegate one user intent to the adapter's atomic transaction boundary."""

    return workflow.patch_prefects_batch(  # type: ignore[attr-defined, no-any-return]
        patches,
        command_id=command_id,
    )


def _prefect_file_preview_fingerprint(
    *,
    filename: str,
    content: bytes,
    sheet_name: str | None,
    mapping: Mapping[str, str],
) -> str:
    """Bind an approved preview to the exact file, worksheet, and mapping."""
    payload = json.dumps(
        {
            "filename": filename.casefold(),
            "content_sha256": hashlib.sha256(content).hexdigest(),
            "sheet_name": sheet_name or "",
            "mapping": sorted((str(target), str(source)) for target, source in mapping.items()),
        },
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _prefect_text_preview_fingerprint(text: str) -> str:
    """Bind a pasted-directory preview to the exact text the operator reviewed."""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _require_import_effect(context: PageContext, *capabilities: Capability) -> None:
    """Check the captured authority at the actual ingestion/worker entry."""
    context.require_all(capabilities)
    require_runtime_principal_active(context.principal)


def _require_import_callback(context: PageContext, *capabilities: Capability) -> None:
    if current_page_context() is not context:
        raise PermissionError("import controls belong to a different page context")
    _require_import_effect(context, *capabilities)


async def _parse_pasted_prefects_off_loop(text: str, *, page_context: PageContext | None = None) -> ImportPreview:
    """Keep authorized, bounded paste parsing away from NiceGUI's event loop."""
    page_context = page_context or current_page_context()
    _require_import_callback(page_context, Capability.CLIPBOARD_INGEST)

    def parse():
        _require_import_effect(page_context, Capability.CLIPBOARD_INGEST)
        return parse_prefect_import_text(text)

    return await run.io_bound(parse)


def _require_clipboard_ingest(on_denied: Callable[[], None]) -> bool:
    """Re-evaluate the active principal before parsing or persisting pasted data."""

    if _allows(Capability.CLIPBOARD_INGEST):
        return True
    on_denied()
    ui.notify(t("access_restricted_title"), type="warning")
    return False


def _prefect_upload_read_failure_text(error: BaseException) -> str:
    """Log only safe failure metadata and return a retryable support message."""

    reference = record_operator_failure(error, action="prefect_file_upload_read")
    return t("prefect_file_read_failed", reference=reference)


async def _show_prefect_dialog(existing: dict[str, object] | None = None, *, on_saved=None, on_first_return=None) -> None:
    workflow = get_workflow()
    parent_client = ui.context.client
    parent = await ui.run_javascript("""(() => ({dirty:document.body.dataset.syFormDirty==='true',
      focus:document.activeElement?.closest('button,a,input,textarea,select,[tabindex][id]')?.id || null,
      x:scrollX, y:scrollY}))()""")
    if not isinstance(parent, dict) or type(parent.get('dirty')) is not bool:
        return
    title_key = 'edit_prefect' if existing else 'add_prefect'
    save_command_id = f"prefect-{'update' if existing else 'create'}-ui:{uuid4().hex}"
    day_options = {day.name: day_label(day) for day in SchoolDay}
    role_options = {code: role_label(code) for code in ('head', 'assistant_head', 'study_prefect')}
    state = dict(busy=False, confirming=False, closing=False, dirty=False, saved=False,
                 intent=None, result=None, unresolved=False, in_flight=False, notification_task=None)
    with semantic_dialog(title=t(title_key), description=L('核對姓名、班別及職務。','Check the name, class and role.'),
            presentation='sheet', persistent=True, test_id='prefect-full-editor') as dialog:
        dialog.classes("sy-directory-editor")
        dialog._sy_prefect_submission_state = state
        with ui.element("div").classes("sy-directory-fields w-full") as fields:
            with ui.row().classes("sy-mobile-field-row w-full gap-3 flex-wrap"):
                name_zh = ui.input(label=t("name_zh"), value=existing["nameZh"] if existing else "").props(
                    "name=name-zh autocomplete=off"
                ).classes("grow")
                name_en = ui.input(label=t("name_en"), value=existing["nameEn"] if existing else "").props(
                    "name=name-en autocomplete=off"
                ).classes("grow")
            with ui.row().classes("sy-mobile-field-row w-full gap-3 flex-wrap"):
                form = ui.select(label=t("form"), options=["F.3", "F.4", "F.5", "F.6"], value=existing["form"] if existing else "F.3").classes("grow")
                class_name = ui.input(label=t("class_name"), value=existing["className"] if existing else "").props(
                    "name=class-name autocomplete=off"
                ).classes("grow")
            ui.label(t("role")).classes("text-sm")
            role = ui.radio(options=role_options, value=existing["roleCode"] if existing else "study_prefect").classes("w-full").props(f'inline data-testid=prefect-role aria-label="{attr(t("role"))}"')
            term = None
            if existing is None and current_page_context().principal.mode is AccessMode.LOCAL_MAINTENANCE:
                current_year = workflow.directory_school_year()
                title = L("Head 任期", "Head’s term")
                with ui.column().classes("w-full gap-0") as head_term:
                    ui.label(title).classes("text-sm")
                    term = ui.radio({y: f"{y}/{y + 1}" for y in (current_year, current_year + 1)},
                                    value=current_year).props(
                        f'inline role=radiogroup aria-label="{attr(title)}" data-testid=prefect-head-term'
                    ).classes("w-full")
                head_term.bind_visibility_from(role, "value", backward=lambda value: value == "head")
            availability = ui.select(
                label=t("availability"),
                options=day_options,
                value=list(existing["availableDays"]) if existing else [],
                multiple=True,
            ).classes("w-full")
            with ui.element("details").classes("sy-directory-availability"):
                with ui.element("summary").classes("cursor-pointer text-sm"):
                    ui.label(L("可當值日未定，怎樣排更？", "What if availability is unknown?")).classes("inline")
                ui.label(t("availability_assignment_help")).classes("text-sm leading-5 text-[var(--sy-muted)]")
            fixed_assist_day = ui.select(
                label=t("fixed_assist_day"),
                options={"NONE": t("fixed_assist_day_auto"), **day_options},
                value=(
                    str(existing.get("fixedGeneralDuty", "NONE") or "NONE")
                    if existing
                    else "NONE"
                ),
            ).props("aria-describedby=fixed-assist-day-help").classes("w-full")
            fixed_assist_help = ui.label(t("fixed_assist_day_help")).classes(
                "text-sm leading-5 text-[var(--sy-muted)]"
            )
            fixed_assist_help.props("id=fixed-assist-day-help")

            def refresh_fixed_assist_visibility() -> None:
                visible = str(role.value) == "assistant_head"
                fixed_assist_day.set_visibility(visible)
                fixed_assist_help.set_visibility(visible)

            role.on_value_change(lambda _event: refresh_fixed_assist_visibility())
            refresh_fixed_assist_visibility()
            mentoring = ui.switch(t("needs_mentoring"), value=bool(existing["needsMentoring"]) if existing else False)
            remarks = ui.textarea(label=t("remarks"), value=existing["remarks"] if existing else "").props(
                "name=prefect-remarks autocomplete=off rows=2 autogrow"
            ).classes("w-full")
        controls = (name_zh, name_en, form, class_name, role, availability, fixed_assist_day, mentoring, remarks)
        if term is not None:
            controls += (term,)
        status = ui.label().classes('w-full whitespace-pre-line break-words').props(
            'role=status aria-live=polite tabindex=-1 data-testid=prefect-full-editor-status')
        saved_message = L('資料已儲存。返回名冊後，按「重新讀取最新名冊」查看更新。',
                          'Person saved. Return to the directory and select Reload latest directory to see the update.')
        refresh_first = on_first_return is not None and not parent['dirty']

        def show_saved():
            intent = state['intent']
            person = state['result']
            name = person.get('nameZh') or intent.name_zh.strip()
            school_class = person.get('className') or intent.class_name.strip()
            dialog._sy_dialog_title.set_text(f"{name} · {school_class}")
            dialog._sy_dialog_description.set_text(role_label(intent.role_code))
            fields.set_visibility(False)
            save_button.set_visibility(False)
            if term is not None and intent.role_code == 'head':
                year = person['yearStart']
                saved = L(f'{year}/{year + 1} 學年 · 已儲存', f'{year}/{year + 1} · Saved')
                status.set_text(f"{year}/{year + 1} · {saved_message}" if parent['dirty'] else saved)
                setup_button.set_visibility(not parent['dirty'])
            else:
                status.set_text(L('已儲存。', 'Saved.') if refresh_first else saved_message)
            ui.run_javascript(f"""requestAnimationFrame(() => {{
              const root = document.getElementById('c{dialog.id}');
              if (!root) return;
              root.dataset.dirty = 'false';
              document.body.dataset.syFormDirty = String({str(parent['dirty']).lower()} || window.__syDraftDirty === true);
              document.getElementById('c{status.id}')?.focus();
            }})""")

        def changed(_=None):
            state['dirty'] = True
        for control in controls:
            control.on_value_change(changed)

        async def close_now():
            if state['busy'] or state['in_flight'] or state['closing'] or dialog.is_deleted:
                return
            state['closing'] = True
            await ui.run_javascript(f"document.getElementById('c{dialog.id}')?.__syPrefectCleanup?.();")
            dialog.close()

        def restore_parent():
            # Wait for Quasar to release modal focus containment before return.
            ui.run_javascript(f"""requestAnimationFrame(() => {{
              document.body.dataset.syFormDirty=String({str(parent['dirty']).lower()} || window.__syDraftDirty===true);
              scrollTo({float(parent['x'])},{float(parent['y'])});
              document.getElementById({json.dumps(parent['focus'])})?.focus({{preventScroll:true}});
            }});""")

        async def request_close():
            if state['busy'] or state['in_flight'] or state['confirming'] or state['closing'] or dialog.is_deleted:
                return
            flags = await ui.run_javascript(f"""(() => {{const r=document.getElementById('c{dialog.id}');
              return r ? {{dirty:r.dataset.dirty==='true',composing:r.dataset.composing==='true'}} : null;}})()""")
            if state['busy'] or state['in_flight'] or state['confirming'] or state['closing'] or dialog.is_deleted:
                return
            if not isinstance(flags, dict) or flags.get('composing'):
                status.set_text(L('請先完成輸入法文字；內容仍保留。','Finish composing text first. Input is retained.'))
                return
            if state['saved'] or not (state['dirty'] or flags.get('dirty')):
                await close_now()
                if state['saved'] and refresh_first:
                    await on_first_return()
                return
            state['confirming'] = True
            with semantic_dialog(title=L('放棄本次人員修改？','Discard these person edits?'),
                    description=L('只放棄這個表單尚未提交的輸入；原名冊及其他分區輸入保持不變。離開不會取消已派發的指令。',
                      'Only unsubmitted input in this form is discarded. Other directory and task input remains. Leaving does not cancel a dispatched command.'),
                    presentation='alert',test_id='prefect-full-discard-confirm') as confirm:
                async def discard():
                    if not state['busy'] and not state['in_flight']:
                        confirm.close()
                        await close_now()
                ui.button(L('放棄並返回','Discard and return'),on_click=discard).props('data-testid=prefect-full-discard')
                ui.button(t('cancel'),on_click=confirm.close).props('flat data-testid=prefect-full-keep-editing')
            def closed():
                state['confirming'] = False
                if not confirm.is_deleted:confirm.delete()
            confirm.on('hide',closed)
            confirm.open()

        async def notify_parent_saved():
            if parent_client.is_deleted or parent_client.content.is_deleted:
                return
            try:
                # A closed one-shot dialog does not end its page's readback notice.
                with parent_client.content:
                    notification = on_saved() if on_saved is not None else None
                    if inspect.isawaitable(notification):
                        await notification
            except Exception as error:
                reference = record_operator_failure(error, action='prefect_editor_result_presentation')
                if not parent_client.is_deleted and not dialog.is_deleted:
                    with dialog:
                        status.set_text(L('資料已儲存，但畫面未能更新；請返回核對，勿重複儲存。',
                            'The person was saved but the view could not update. Return to review; do not save again.')+'\n'+reference)

        def start_saved_notification():
            if state['saved'] and state['notification_task'] is None:
                state['notification_task'] = asyncio.create_task(notify_parent_saved())
            return state['notification_task']

        def retain_result(value):
            state['in_flight'] = False
            if value is not _OPERATION_FAILED:
                state.update(saved=True,result=value,unresolved=False)
            else:
                state['unresolved'] = True
            if state['saved'] and not state['busy']:
                start_saved_notification()
            if not dialog.is_deleted and not state['busy']:
                # A late IO completion does not inherit the click handler's slot.
                with dialog:
                    save_button.set_enabled(not state['saved'])
                    if state['saved']:
                        show_saved()
                    else:
                        save_button.set_text(L('重試原儲存','Retry original save'))
                        status.set_text(L('原儲存結果尚未確認；重試只沿用原指令與原內容。',
                            'Original save is unresolved. Retry uses only the original command and input.'))

        def focus_error(field, message):
            field.error = message
            field.run_method('focus')
            # Mobile browsers can reveal the input while clipping its label and hint.
            ui.run_javascript(f"requestAnimationFrame(() => document.getElementById('c{field.id}')"
                              "?.scrollIntoView({block:'center',behavior:'instant'}))")

        async def save_prefect():
            if state['busy'] or state['in_flight'] or state['saved'] or state['confirming'] or state['closing']:
                return
            state['busy'] = True
            save_button.disable()
            dispatched = [False]
            try:
                if state['intent'] is None:
                    captured = await ui.run_javascript(f"""(() => {{const r=document.getElementById('c{dialog.id}');
                      if(!r || r.dataset.composing==='true')return null;
                      const read=id=>{{const e=document.getElementById('c'+id);return(e?.matches('input,textarea')?e:e?.querySelector('input,textarea'))?.value;}};
                      return {{name:read({name_zh.id}),english:read({name_en.id}),className:read({class_name.id}),remarks:read({remarks.id})}};
                    }})()""")
                    if not isinstance(captured,dict) or set(captured) != {'name','english','className','remarks'} or not all(isinstance(v,str)for v in captured.values()):
                        status.set_text(L('請先完成輸入法文字，再儲存。','Finish composing text before saving.'))
                        return
                    if not is_chinese_display_name(captured['name']):
                        focus_error(name_zh, L('請輸入 2 至 8 個中文字。', 'Enter 2 to 8 Chinese characters.')
                                    if captured['name'].strip() else t('prefect_name_required'))
                        return
                    if not captured['className'].strip():
                        focus_error(class_name, t('prefect_class_required'))
                        return
                    fixed = str(fixed_assist_day.value or 'NONE')
                    if role.value=='assistant_head' and fixed!='NONE' and fixed not in set(availability.value or []):
                        ui.notify(t('fixed_assist_day_unavailable'),type='warning');fixed_assist_day.run_method('focus');return
                    state['intent'] = PrefectInput(name_zh=captured['name'], name_en=captured['english'] or None,
                        form=str(form.value),class_name=captured['className'],role_code=str(role.value),
                        available_days=tuple(availability.value or []),needs_mentoring=bool(mentoring.value),
                        fixed_general_duty=fixed if role.value=='assistant_head' else str(existing.get('fixedGeneralDuty','NONE') or 'NONE')if existing else 'NONE',
                        year_start=term.value if term is not None and role.value == 'head' else None,
                        remarks=captured['remarks'])
                for control in controls:control.disable()
                state['in_flight'] = True
                def write():
                    dispatched[0] = True
                    if existing:
                        return workflow.update_prefect(str(existing['id']),state['intent'],expected_version=int(existing['version']),command_id=save_command_id)
                    return workflow.create_prefect(state['intent'],command_id=save_command_id)
                result = await _run_with_progress(write,title_key='progress_prefect_save_title',
                    working_key='progress_prefect_save_working',icon='person_check',on_settled=retain_result,
                    on_conflict=lambda _error:ui.notify(t('prefect_write_conflict'),type='warning',timeout=8000))
                if result is not _OPERATION_FAILED:retain_result(result)
                if state['saved']:
                    show_saved()
                    await asyncio.shield(start_saved_notification())
                elif state['in_flight']:
                    status.set_text(L('原儲存仍在處理，結果尚未確認；請勿重新提交或更改原內容。',
                        'The original save is still in flight and unresolved. Do not resubmit or change its original input.'))
                elif dispatched[0] or state['unresolved']:
                    state['unresolved'] = True
                    status.set_text(L('原儲存結果尚未確認；重試只沿用原指令與原內容。不要以新輸入另存。',
                        'Original save is unresolved. Retry uses only its original command and input; do not submit different input.'))
                else:
                    state['intent'] = None
                    status.set_text(L('尚未派發儲存；原輸入保留。','Save was not dispatched; input is retained.'))
            except Exception as error:
                if state['saved']:
                    reference = record_operator_failure(error, action='prefect_editor_result_presentation')
                    status.set_text(L('資料已儲存，但畫面未能更新；請返回核對，勿重複儲存。',
                        'The person was saved but the view could not update. Return to review; do not save again.')+'\n'+reference)
                else:
                    raise
            finally:
                state['busy'] = False
                if state['saved']:
                    start_saved_notification()
                if not dialog.is_deleted:
                    if not state['saved'] and not state['unresolved'] and not state['in_flight']:
                        for control in controls:control.enable()
                        refresh_fixed_assist_visibility()
                    save_button.set_enabled(not state['saved'] and not state['in_flight'])
                    if state['unresolved']:save_button.set_text(L('重試原儲存','Retry original save'))

        async def open_setup():
            if not state['saved'] or state['busy'] or state['closing'] or state['in_flight']:
                return
            await close_now()
            ui.navigate.to('/members/setup')

        with ui.row().classes('sy-directory-editor-actions w-full justify-end gap-3'):
            ui.button(L('返回名冊','Return to directory'),icon='close',on_click=request_close).props('flat data-testid=prefect-full-return')
            if term is not None:
                setup_button = ui.button(L('設定校內電郵', 'Set up school email'), icon='mail',
                    on_click=open_setup).props('color=primary data-testid=prefect-setup-email')
                setup_button.set_visibility(False)
            save_button = ui.button(t('save'),icon='save',on_click=save_prefect).props('color=primary data-testid=prefect-full-save')
    dialog.on('keydown',request_close,js_handler="""event=>{if(event.key==='Escape'&&!event.isComposing&&!event.defaultPrevented){event.preventDefault();event.stopPropagation();emit();}}""")
    dialog.on('hide', restore_parent)
    dialog.on('show',js_handler=f"""()=>{{const r=document.getElementById('c{dialog.id}');if(!r || r.__syPrefectCleanup)return;
      const start=()=>r.dataset.composing='true',end=()=>r.dataset.composing='false';
      const dirty=e=>{{if(e.isTrusted){{r.dataset.dirty='true';document.body.dataset.syFormDirty='true';}}}};
      const click=e=>{{if(e.target.closest('[role=checkbox],[role=radio],[role=switch]'))dirty(e);}};
      const guard=e=>{{if(r.dataset.dirty==='true'){{e.preventDefault();e.returnValue='';}}}};
      const cleanup=()=>{{r.removeEventListener('compositionstart',start);r.removeEventListener('compositionend',end);
        r.removeEventListener('input',dirty,true);r.removeEventListener('change',dirty,true);r.removeEventListener('click',click,true);
        removeEventListener('beforeunload',guard);removeEventListener('pagehide',cleanup);delete r.__syPrefectCleanup;}};
      r.addEventListener('compositionstart',start);r.addEventListener('compositionend',end);r.addEventListener('input',dirty,true);
      r.addEventListener('change',dirty,true);r.addEventListener('click',click,true);addEventListener('beforeunload',guard);addEventListener('pagehide',cleanup,{{once:true}});r.__syPrefectCleanup=cleanup;
    }}""")
    _delete_dialog_after_close(dialog)
    dialog.open()



def _prefect_file_error_text(error: PrefectFileImportError) -> str:
    return t(f"prefect_file_error_{error.code}")


def _import_issue_text(issue: str, format_error: str | None) -> str:
    # Preview rows are numbered after parsing, so these are entries, not worksheet line numbers.
    prefix, _, detail = issue.partition(": ")
    if prefix.startswith("Row "):
        value = {
            "Supply a stable source namespace and row key together.": "來源系統與來源識別碼須一併填妥，或一併留空。",
            "The import repeats a source row key; correct the source first.": "同一來源系統的識別碼重複，請核對原名單。",
            "Use the Head questionnaire to review a school registration list.": "請在「風紀名單與問卷」匯入首次登記名單。",
            "Chinese name is required.": "請填寫中文姓名。",
            "The authoritative prefect display name must be Chinese.": "請使用中文姓名。",
            "Form must be F.3, F.4, F.5, or F.6.": "年級應為中三至中六（F.3 至 F.6）。",
            "Class is required.": "請填寫班別。",
        }.get(detail)
        if detail.startswith("Role must "):
            value = "請填寫導學風紀、助理首席導學風紀或首席導學風紀。"
        if detail.startswith("Unknown available day:"):
            value = "請核對可當值日，只填星期一至五。"
        return L(f"第 {prefix[4:]} 筆 · {value}", issue) if value else issue
    if detail.startswith("Two columns refer to the same field"):
        return L("兩欄代表同一項資料。請保留其中一欄，或上載檔案自行配對。", detail)
    if format_error == "json_too_deep":
        return L("JSON 層數過多。請改為每位風紀一筆資料。", detail)
    if format_error == "format":
        return L("未能讀取名單。請核對 CSV 欄名或 JSON 格式。", issue)
    if format_error:
        return t(f"prefect_file_error_{format_error}")
    if issue == "Import text is empty.":
        return L("請先貼上名單。", "Paste the list first.")
    return issue


def _render_import_preview_content(preview_area, preview: ImportPreview) -> None:  # type: ignore[no-untyped-def]
    preview_area.clear()
    with preview_area:
        if preview.issues:
            ui.label(t("import_issues")).classes("font-semibold sy-fg-danger")
            for i, issue in enumerate(preview.issues):
                line = ui.label(_import_issue_text(issue, preview.format_error)).classes("text-sm sy-fg-danger")
                if i == 0:
                    line.props("role=alert")
                    line.run_method("scrollIntoView", {"block": "nearest"})
        if not preview.rows:
            if not preview.issues:
                ui.label(t("prefect_file_error_no_data_rows")).classes("sy-fg-danger").props("role=alert")
            return
        if not preview.issues:
            ui.label(t("import_ready")).classes("font-semibold sy-fg-stable").props("role=status")
        count = len(preview.rows)
        title = L(f"名冊預覽（{count} 筆）", f"Directory preview ({count} rows)")
        preview_area.classes("sy-directory-preview-body")
        filter_id = f"{preview_area.html_id}-weekday"
        options = [(str(day.value), day_label(day)) for day in SchoolDay]
        options.insert(0, ("", L("不限星期", "Any weekday")))
        option_markup = "".join(f'<option value="{attr(value)}">{html_text(label)}</option>'
                                for value, label in options)
        with ui.row().classes("w-full items-end justify-between gap-2"):
            with ui.column().classes("gap-1"):
                ui.label(title).classes("font-semibold")
                ui.label(t("directory_scroll_hint")).classes("sy-directory-scroll-hint")
            with ui.column().classes("gap-1"):
                label = html_text(L("按可當值日篩選", "Filter by available weekday"))
                with ui.row().classes("items-end gap-2"):
                    weekday_filter = ui.html(
                        f'<label for="{attr(filter_id)}">{label}</label>'
                        f'<select id="{attr(filter_id)}" class="sy-native-select" data-testid="directory-preview-weekday">'
                        f'{option_markup}</select>'
                    ).classes("sy-directory-preview-filter")
                    reset_view = ui.button(L("還原檢視", "Reset view")).props(
                        "flat data-testid=directory-preview-reset"
                    ).classes("sy-directory-preview-reset")
                visible_count = ui.label().classes("text-sm").props(
                    "role=status aria-live=polite data-testid=directory-preview-filter-count"
                )
        filter_summary = L("符合篩選 {count} 筆。匯入仍核對全部 {total} 筆。",
                           "{count} matching rows. Import still reviews all {total} rows.").replace("{total}", str(count))
        weekday_filter.on("change", js_handler=f"""event => {{
            const preview = document.getElementById({json.dumps(preview_area.html_id)});
            const table = preview?.querySelector('table');
            const column = table?.querySelector('th[data-sy-table-field="availability"]')?.cellIndex;
            if (column == null) return;
            const weekday = event.target.value;
            event.target.toggleAttribute('data-sy-weekday-filtered', Boolean(weekday));
            let visible = 0;
            for (const row of table.tBodies[0].rows) {{
                const days = row.cells[column].dataset.syTableValue.split(' ');
                row.hidden = Boolean(weekday) && !days.includes(weekday);
                if (!row.hidden) visible++;
            }}
            const status = document.getElementById({json.dumps(visible_count.html_id)});
            status.textContent = weekday ? {json.dumps(filter_summary)}.replace('{{count}}', visible) : '';
        }}""")
        reset_view.on("click", js_handler=f"""() => {{
            const preview = document.getElementById({json.dumps(preview_area.html_id)});
            const filter = document.getElementById({json.dumps(filter_id)});
            filter.value = '';
            filter.dispatchEvent(new Event('change', {{bubbles: true}}));
            preview.querySelector('.sy-directory-preview').dispatchEvent(new Event('sy-reset-table-sort'));
            filter.focus({{preventScroll: true}});
        }}""")

        role_order = {"study_prefect": 1, "assistant_head": 2, "head": 3}
        _render_responsive_table(
            rows=[
                {"prefect": row.name_zh, "form": row.form, "class_name": row.class_name,
                 "class_order": class_order_key(row.class_name, row.form), "role": role_label(row.role_code), "role_order": role_order[row.role_code],
                 "availability": " / ".join(day_label(day) for day in row.available_days),
                 "availability_order": " ".join(str(day.value) for day in sorted(SchoolDay[key] for key in row.available_days))}
                for row in preview.rows
            ],
            columns=[
                {"field": "prefect", "label": t("prefect"), "sort_by": "prefect", "sort_locale": "zh-u-co-pinyin",
                 "sort_hint": L("按姓名拼音排列，再按反向排列，第三次還原",
                                "Sort names alphabetically by pinyin, click again to reverse, then click to restore source order")},
                {"field": "form", "label": t("form"), "sort_by": "form",
                 "sort_hint": L("年級由低至高排列，再按由高至低，第三次還原",
                                "Sort forms from low to high, click again to reverse, then click to restore source order")},
                {"field": "class_name", "label": t("class_name"), "sort_by": "class_order",
                 "sort_hint": L("先按班別字母排列，再按反向排列，第三次還原",
                                "Sort by class letter, click again to reverse, then click to restore source order")},
                {"field": "role", "label": t("role"), "sort_by": "role_order",
                 "sort_hint": L("職務由低至高排列，再按由高至低，第三次還原",
                                "Sort roles from junior to senior, click again to reverse, then click to restore source order")},
                {"field": "availability", "label": t("availability"), "sort_by": "availability_order"},
            ],
            label=title,
            classes="sy-directory-preview",
            test_id="directory-import-preview-table",
        )


def _render_fairness_panel(workflow) -> None:
    render_service_reports(workflow)


_PREFECT_FILTER_DEFAULTS = {"form": "all", "role": "all", "support": "all", "sort": "name_asc", "weekday": "all"}


def _prefect_filter_options():
    return (
        ("weekday", "availability", {"all": L("任何星期", "Any weekday"), **{day.name: day_label(day) for day in SchoolDay}}),
        ("form", "prefect_filter_form", {"all": t("all"), **{form: form for form in ("F.3", "F.4", "F.5", "F.6")}}),
        ("role", "prefect_filter_role", {"all": t("all"), **{code: role_label(code) for code in ("head", "assistant_head", "study_prefect")}}),
        ("support", "prefect_filter_support", {"all": t("all"), "needs_mentoring": t("needs_mentoring"), "new": t("new_prefect")}),
        ("sort", "prefect_sort", {
            "name_asc": t("sort_name_asc"), "name_desc": t("sort_name_desc"),
            "grade_asc": t("sort_grade_asc"), "grade_desc": t("sort_grade_desc"),
            "class_asc": t("sort_class_asc"), "class_desc": t("sort_class_desc"),
            "role_asc": t("sort_role_asc"), "role_desc": t("sort_role_desc"),
            "weight_asc": t("sort_weight_asc"), "weight_desc": t("sort_weight_desc"),
            "duties_asc": t("sort_duties_asc"), "duties_desc": t("sort_duties_desc"),
            "created_asc": t("sort_created_asc"), "created_desc": t("sort_created_desc"),
        }),
    )


def _prefect_active_filter_count(filters: PrefectDirectoryFilter) -> int:
    """Search is a separate persistent control, not one of the four sheet filters."""
    return sum(getattr(filters, key) != default for key, default in _PREFECT_FILTER_DEFAULTS.items())


@dataclass(frozen=True)
class PrefectDirectoryGuard:
    """Expose only the page's save barrier and reviewed versions to other actions."""

    flush: Callable[[], Awaitable[bool]]
    reviewed_version: Callable[[str], int]
    clean: Callable[[], bool]
    navigation_locked: Callable[[], bool] = lambda: False
    dirty: Callable[[], bool] = lambda: False


def _render_inline_prefect_directory(
    workflow: object,
    prefects: list[dict[str, object]],
    *,
    on_full_edit: Callable[[dict[str, object]], None],
) -> PrefectDirectoryGuard:
    """Render bounded read-only results and one lazy, generation-bound editor."""

    edit_session = PrefectEditSession.from_rows(prefects)
    filter_options = _prefect_filter_options()
    preference_key = directory_preference_key()
    if preference_key:
        try:
            saved_filters = personal_preference_store().get(preference_key)
        except (OSError, RuntimeError):
            saved_filters = None
            ui.notify(L('暫時無法讀取常用篩選。', 'Saved filters are unavailable.'), type='warning')
        if isinstance(saved_filters, dict):
            for key, _, choices in filter_options:
                value = saved_filters.get(key)
                if isinstance(value, str) and value in choices:
                    edit_session.update_filter(key, value)
    page_state = {"offset": 0, "saving": False, "save_intent": None, "save_result": None, "save_unresolved": False}
    editor_ref: dict[str, PersonEditor] = {}
    open_snapshot: dict[str, object] = {}
    status_refs: dict[str, object] = {}
    filter_controls: dict[str, object] = {}
    filter_state: dict[str, object] = {"dialog": None, "syncing": False}
    filter_summary_refs: dict[str, object] = {}
    day_options = {day.name: day_label(day) for day in SchoolDay}
    last_pending_count = -1

    def update_pending_status(*, edited: bool = False) -> None:
        nonlocal last_pending_count
        if edited and page_state.get("has_summary"):
            conflicts = len(edit_session.conflicts)
            status_refs["result"].set_text(t("prefect_inline_conflict_notice", count=conflicts) if conflicts else "")
            page_state["has_summary"] = bool(conflicts)
        count = edit_session.pending_count
        if count != last_pending_count:
            last_pending_count = count
            status_refs["label"].set_text(
                t("prefect_inline_pending", count=count) if count else t("prefect_inline_clean")
            )
        status_refs["dock"].set_visibility(bool(count or page_state["saving"] or page_state["save_unresolved"]))
        status_refs["save"].set_enabled(bool(count) and not page_state["saving"])
        status_refs["save"].set_text(L('重試原儲存', 'Retry original save') if page_state['save_unresolved'] else t('prefect_inline_save_all'))

    def stage_snapshot(prefect_id: str, values: Mapping[str, object]) -> None:
        if page_state['saving'] or page_state['save_intent'] is not None:
            return
        edited = False
        for field, value in values.items():
            edited |= edit_session.stage(prefect_id, field, value)
        update_pending_status(edited=edited)

    editor_state = PersonEditorState(stage_snapshot, validate_prefect_editor_values)

    def update_filter_summary() -> None:
        count = _prefect_active_filter_count(edit_session.filters)
        filter_summary_refs["summary"].set_text(t("prefect_filter_active_count", count=count))
        filter_summary_refs["summary"].set_visibility(count > 0)
        filter_summary_refs["clear"].set_visibility(count > 0)

    def update_filter(key: str, value: object) -> None:
        if filter_state["syncing"]:
            return
        edit_session.update_filter(key, value)
        page_state["offset"] = 0
        directory_rows.refresh()
        update_filter_summary()

    def clear_filters() -> None:
        filter_state["syncing"] = True
        try:
            for key, value in _PREFECT_FILTER_DEFAULTS.items():
                edit_session.update_filter(key, value)
                if key in filter_controls:
                    filter_controls[key].set_value(value)
        finally:
            filter_state["syncing"] = False
        page_state["offset"] = 0
        directory_rows.refresh()
        update_filter_summary()

    def remember_filters(*, reset: bool) -> None:
        try:
            if not preference_key or directory_preference_key() != preference_key:
                raise PermissionError
            if reset:
                personal_preference_store().pop(preference_key, None)
                clear_filters()
            else:
                values = {key: getattr(edit_session.filters, key) for key in _PREFECT_FILTER_DEFAULTS}
                if any(values[key] not in choices for key, _, choices in filter_options):
                    ui.notify(L('請重新選擇篩選條件。', 'Choose the filters again.'), type='warning')
                    return
                personal_preference_store()[preference_key] = values
        except (PermissionError, RuntimeError, OSError):
            ui.notify(L('無法更新常用篩選。請核對登入後再試。', 'Could not update saved filters. Check your sign-in and retry.'), type='warning')
            return
        ui.notify(L('已重設常用篩選。', 'Saved filters reset.') if reset else
                  L('此瀏覽器已記住常用篩選。', 'Filters saved for this browser.'))

    def discard_conflicted_row(prefect_id: str) -> None:
        if page_state['saving'] or page_state['save_intent'] is not None:
            return
        if edit_session.discard_conflict(prefect_id):
            directory_rows.refresh()
            update_pending_status(edited=True)

    def reapply_conflicted_row(prefect_id: str) -> None:
        if page_state['saving'] or page_state['save_intent'] is not None:
            return
        if edit_session.reapply_conflict(prefect_id):
            directory_rows.refresh()
            update_pending_status(edited=True)

    async def save_pending_prefect_rows() -> None:
        if page_state['saving'] or not editor_state.closed or not edit_session.dirty:
            return
        if page_state['save_intent'] is None:
            page_state['save_intent'] = (deepcopy(edit_session.patches()), edit_session.ensure_command_id())
        patches, command_id = page_state['save_intent']
        page_state['saving'] = True
        status_refs['save'].disable()
        settled = [False]

        def retain_result(result):
            if settled[0]:
                return
            settled[0] = True
            # Preserve the worker outcome before any page-owned presentation.
            page_state['save_result'] = result
            page_state['has_summary'] = False
            page_state['saving'] = False
            page_state['save_unresolved'] = result is _OPERATION_FAILED
            if result is not _OPERATION_FAILED:
                edit_session.apply_save_result(result)
                page_state['save_intent'] = None
            if editor_host.is_deleted:
                return
            with editor_host:
                try:
                    if result is _OPERATION_FAILED:
                        status_refs['result'].set_text(L(
                            '原儲存結果尚未確認；只可明確重試同一指令與原內容，其他修改暫停。',
                            'Original save is unresolved. Explicit retry uses the same command and input; other edits are paused.'))
                    else:
                        if result['errors']:
                            message = t('prefect_inline_validation_notice', count=len(result['errors']))
                        elif edit_session.conflicts:
                            message = t('prefect_inline_conflict_notice', count=len(edit_session.conflicts))
                        else:
                            message = t('prefect_inline_saved')
                        status_refs['result'].set_text(message)
                        directory_rows.refresh()
                    update_pending_status()
                    page_state['has_summary'] = not page_state['save_unresolved']
                except Exception as error:
                    reference = record_operator_failure(error, action='prefect_inline_result_presentation')
                    if page_state['save_unresolved']:
                        message = L('原儲存結果尚未確認，畫面亦未能更新；只可明確重試原指令與原內容。',
                            'The original save is still unresolved and the view could not update. Only explicitly retry the original command and input.')
                    else:
                        message = L('儲存結果已確認，但畫面未能更新；請重新讀取名冊核對，勿重送已完成儲存。',
                            'The save result is confirmed but the view could not update. Reload to review; do not resend a completed save.')
                    status_refs['result'].set_text(message+'\n'+reference)
                    status_refs['save'].set_enabled(edit_session.dirty and not page_state['saving'])

        result = await _run_with_progress(
            lambda: _apply_prefect_patch_batch(workflow, patches, command_id=command_id),
            title_key='progress_prefect_save_title', working_key='progress_prefect_save_working',
            icon='save', on_settled=retain_result,
        )
        # A progress-view failure can return before its worker settles.
        # Only on_settled may establish a failed terminal outcome.
        if result is not _OPERATION_FAILED:
            retain_result(result)

    async def flush_pending_prefect_rows() -> bool:
        # Import can be cancelled after preview. Never save directory edits on its behalf.
        return require_clean_directory()

    def require_clean_directory() -> bool:
        # Opening or cancelling another action must never save buffered edits.
        if not editor_state.closed or page_state['saving'] or page_state['save_intent'] is not None or edit_session.dirty:
            ui.notify(L('請先完成並明確儲存名冊修改，再進行此操作；原輸入仍保留。',
                        'Finish and explicitly save directory edits first. Your input is retained.'), type='warning')
            status_refs['save'].run_method('focus')
            return False
        return True

    async def open_full_editor(prefect_id: str) -> None:
        if require_clean_directory():
            try:
                opened = on_full_edit(workflow.prefect(prefect_id))
                if inspect.isawaitable(opened):
                    await opened
                return
            except WorkflowError:
                ui.notify(t("prefect_write_conflict"), type="warning")
        ui.run_javascript(
            "const search = document.querySelector('[data-testid=\"prefect-directory-search\"]');"
            "(search?.matches('input') ? search : search?.querySelector('input'))?.focus({preventScroll: true});"
        )

    async def receive_editor_snapshot(event: events.GenericEventArguments) -> None:
        editor = editor_ref["value"]
        try:
            receipt, fresh = editor_state.receive(event.args)
        except EditorSnapshotRejected:
            editor.reject(event.args, t("prefect_editor_retry_notice"))
            return
        prefect_id = str(receipt["personId"])
        if fresh and receipt["action"] != "change" and edit_session.merged_row(prefect_id) != open_snapshot:
            directory_rows.refresh()
            # Finish the changed card's browser patch while the editor still
            # owns focus. A close acknowledgement before this refresh can focus
            # the old card and then detach it, leaving focus on BODY.
            await ui.run_javascript("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))")
        editor.acknowledge(receipt)
        if not fresh or receipt["action"] == "change":
            return
        if receipt["action"] == "full_edit":
            await open_full_editor(prefect_id)

    def options(items: Mapping[str, str]) -> list[dict[str, str]]:
        return [{"value": value, "label": label} for value, label in items.items()]

    def open_editor(prefect_id: str) -> None:
        if page_state["saving"] or page_state['save_intent'] is not None or not editor_state.closed:
            return
        if "value" not in editor_ref:
            with editor_host:
                editor_ref["value"] = PersonEditor(
                    labels={
                        "close": t("close"), "done": t("prefect_editor_done"),
                        "fullEdit": t("prefect_inline_full_edit"),
                        "retry": t("prefect_editor_retry"),
                        "waiting": t("prefect_editor_waiting"),
                        "buffered": t("prefect_editor_buffered"),
                        "details": t("prefect_editor_details"),
                    },
                    fields=[
                        {"name": "nameEn", "kind": "text", "label": t("name_en"), "secondary": True},
                        {"name": "form", "kind": "choice", "label": t("form"), "secondary": True,
                         "options": options({form: form for form in ("F.3", "F.4", "F.5", "F.6")})},
                        {"name": "className", "kind": "text", "label": t("class_name"), "secondary": True},
                        {"name": "availableDays", "kind": "multiple", "label": t("availability"),
                         "options": [{"value": key, "label": label, "shortLabel": label[:3]}
                                     for key, label in day_options.items()]},
                        {"name": "needsMentoring", "kind": "boolean", "label": t("needs_mentoring"), "secondary": True},
                        {"name": "fixedGeneralDuty", "kind": "select", "label": t("fixed_assist_day"), "secondary": True,
                         "options": options({"NONE": t("fixed_assist_day_auto"), **day_options})},
                        {"name": "remarks", "kind": "text", "label": t("remarks")},
                    ],
                    on_snapshot=receive_editor_snapshot,
                )
        row = edit_session.merged_row(prefect_id)
        open_snapshot.clear()
        open_snapshot.update(row)
        binding = editor_state.bind(
            prefect_id, values=prefect_editor_values(row),
            base_version=int(edit_session.originals[prefect_id]["version"]),
            schema_revision=PREFECT_EDITOR_SCHEMA,
        )
        subtitle = f"{row['form']} {row['className']} · {role_label(str(row['roleCode']))}"
        if row["roleCode"] == "head":
            subtitle += " · " + t("head_availability_help")
        editor_ref["value"].open_person(binding, title=str(row["nameZh"]), subtitle=subtitle)

    def sort_directory(column: str, sort: str) -> None:
        filter_state["syncing"] = True
        try:
            if control := filter_controls.get("sort"):
                control.set_value(sort)
        finally:
            filter_state["syncing"] = False
        page_state["focus_sort"] = column
        update_filter("sort", sort)

    @ui.refreshable
    def directory_rows() -> None:
        visible = edit_session.visible_rows()
        query = edit_session.filters.query
        if query.strip():
            suggest_terms(query, (term for row in visible for key in ("nameZh", "nameEn", "className", "form")
                                  if (term := row.get(key)) and query.strip().casefold() in term.casefold()))
        else:
            clear_terms()
        offset = min(int(page_state["offset"]), max(0, ((len(visible) - 1) // 20) * 20))
        page_state["offset"] = offset
        shown = visible[offset : offset + 20]
        ui.label(t("prefect_filter_result_count", count=len(visible))).classes(
            "text-sm text-[var(--sy-muted)]"
        ).props("role=status aria-live=polite")
        if not visible:
            ui.label(t("prefect_filter_empty")).props("role=status")
        else:
            ui.label(t("directory_scroll_hint")).classes("sy-directory-scroll-hint")
        from nicegui_app.ui.directory_cards import DirectoryTable
        rows = [{
            "id": str(item["id"]), "name": str(item["nameZh"]), "nameEn": str(item.get("nameEn") or ""),
            "grade": str(item["form"]), "className": str(item["className"]), "role": role_label(str(item["roleCode"])),
            "availability": " / ".join(day_options[day] for day in day_options if day in (item.get("availableDays") or ())) or "—",
            "pending": str(item["id"]) in edit_session.pending,
            "conflict": t("prefect_inline_conflict_detail", version=edit_session.conflicts[str(item["id"])]["latest"]["version"])
                if str(item["id"]) in edit_session.conflicts else None,
        } for item in shown]
        DirectoryTable(rows, {
            "directory": L("名冊", "Directory"), "name": L("姓名", "Name"),
            "nameHint": L("有英文姓名時按英文排序，其餘按中文姓名排列。", "Sort by English name when available, otherwise by Chinese name."),
            "grade": L("年級", "Form"), "className": t("class_name"),
            "classHint": L("按班別字母排列，相同字母再按年級排列。", "Sort by class letter, then by form."),
            "role": L("職務", "Role"), "availability": t("availability"),
            "edit": t("edit_prefect"), "pending": t("prefect_inline_unsaved"), "conflict": t("prefect_inline_conflict"),
            "latest": t("prefect_inline_use_latest"), "reapply": t("prefect_inline_reapply"),
        }, sort=edit_session.filters.sort, focus_sort=page_state.pop("focus_sort", ""), on_sort=sort_directory,
            on_edit=open_editor, on_latest=discard_conflicted_row, on_reapply=reapply_conflicted_row).classes("w-full")
        if len(visible) > 20:
            def move_batch(delta: int) -> None:
                page_state["offset"] = offset + delta
                directory_rows.refresh()
            with ui.row().classes("w-full justify-between"):
                previous = ui.button(t("prefect_previous_batch"), on_click=lambda: move_batch(-20)).props(
                    "outline data-testid=prefect-previous-batch"
                )
                following = ui.button(t("prefect_next_batch"), on_click=lambda: move_batch(20)).props(
                    "outline data-testid=prefect-load-more"
                )
                previous.set_enabled(offset > 0)
                following.set_enabled(offset + 20 < len(visible))

    def open_filter_sheet() -> None:
        if filter_state["dialog"] is not None:
            filter_state["dialog"].open()
            return
        with semantic_dialog(
            title=t("prefect_filter_options"), description=t("prefect_filter_sheet_detail"),
            test_id="prefect-filter-sheet",
        ) as filter_dialog:
            for key, label, choices in filter_options:
                if key == "weekday":
                    continue
                control = ui.select(label=t(label), options=choices, value=getattr(edit_session.filters, key)).classes("w-full").props(f"data-testid=prefect-filter-{key}").on_value_change(
                    lambda event, filter_key=key: update_filter(filter_key, event.value)
                )
                filter_controls[key] = control
            if preference_key:
                with ui.row().classes('items-center gap-2 flex-wrap'):
                    ui.button(L('記住目前篩選', 'Remember these filters'),
                              on_click=lambda: remember_filters(reset=False)).props('outline')
                    ui.button(L('重設常用篩選', 'Reset saved filters'),
                              on_click=lambda: remember_filters(reset=True)).props('flat')
            ui.button(t("prefect_editor_done"), icon="done", on_click=filter_dialog.close).props(
                "color=primary data-testid=close-prefect-filters"
            )
        filter_dialog.props(f'position=bottom aria-modal=true aria-label="{attr(t("prefect_filter_options"))}"')
        filter_state["dialog"] = filter_dialog
        filter_dialog.open()

    editor_host = ui.column().classes("w-full gap-0 sy-people-editor")
    with ui.column().classes("w-full gap-3 sy-directory-tools"):
        directory_search = ui.input(label=t("prefect_search"), placeholder=t("prefect_search_hint")).props(
            "clearable debounce=180 data-testid=prefect-directory-search"
        ).classes("w-full").style("font-size:16px").on_value_change(
            lambda event: update_filter("query", event.value)
        )
        suggest_terms, clear_terms = attach_loaded_suggestions(directory_search)
        with ui.row().classes("w-full items-center gap-2 flex-wrap sy-directory-filters"):
            _, label, choices = next(option for option in filter_options if option[0] == "weekday")
            filter_controls["weekday"] = ui.select(choices, label=t(label), value=edit_session.filters.weekday).props(
                "data-testid=prefect-filter-weekday"
            ).on_value_change(lambda event: update_filter("weekday", event.value))
            ui.button(t("prefect_filter_options"), icon="filter_list", on_click=open_filter_sheet).props(
                "outline data-testid=open-prefect-filters"
            ).style("min-height:44px;max-width:100%")
            filter_summary_refs["summary"] = ui.label("").props(
                "role=status aria-live=polite data-testid=prefect-filter-summary"
            )
            filter_summary_refs["clear"] = ui.button(t("prefect_filter_clear"), icon="filter_alt_off",
                                                     on_click=clear_filters).props(
                "flat data-testid=clear-prefect-filters"
            ).style("min-height:44px;max-width:100%")
        update_filter_summary()
        with ui.row().classes("w-full items-center justify-between gap-3").props("data-testid=prefect-save-dock") as dock:
            status_refs["dock"] = dock
            status_refs["label"] = ui.label("").props("role=status aria-live=polite")
            status_refs["save"] = ui.button(t("prefect_inline_save_all"), icon="save",
                                           on_click=save_pending_prefect_rows).props(
                "color=primary data-testid=save-prefect-inline-changes"
            )
        status_refs['result'] = ui.label().classes('w-full whitespace-pre-line break-words').props(
            'role=status aria-live=polite data-testid=prefect-inline-save-result')
        update_pending_status()
    directory_rows()
    return PrefectDirectoryGuard(
        flush=flush_pending_prefect_rows,
        reviewed_version=lambda prefect_id: int(edit_session.originals[prefect_id]["version"]),
        clean=require_clean_directory,
        navigation_locked=lambda: page_state['saving'] or page_state['save_intent'] is not None,
        dirty=lambda: edit_session.dirty or not editor_state.closed,
    )


@ui.page("/prefects")
def prefects_page(task: str = "directory") -> None:
    workflow = get_workflow()
    page_context = current_page_context()
    prefects = workflow.prefects()
    pending_guard: dict[str, PrefectDirectoryGuard] = {}
    editor_opening = [False]
    active_task = task if task in {"directory", "ai_import", "fairness"} else "directory"
    task_copy = {
        "directory": L("編輯後按「核對並儲存所有修改」更新名單。", "Find or edit people. Changes stay on this page until saved."),
        "ai_import": L("先選檔案或貼上名單，再核對欄位及預覽，最後才確認匯入。", "Choose a file or paste a list, review fields and preview, then confirm the import."),
        "fairness": L("查看服務次數、時數與公平報表；閱覽報表不會重排當值。", "Review duty counts, time and fairness reports. Viewing a report does not regenerate duties."),
    }

    async def flush_directory() -> bool:
        guard = pending_guard.get("directory")
        return await guard.flush() if guard is not None else True

    async def add_prefect() -> None:
        if await clean_directory():
            await show_full_editor()

    async def clean_directory() -> bool:
        guard = pending_guard.get('directory')
        return guard.clean() if guard is not None else True

    async def show_full_editor(existing=None) -> None:
        if editor_opening[0]:
            return
        editor_opening[0] = True
        try:
            await _show_prefect_dialog(existing, on_saved=directory_changed,
                                       on_first_return=reload_imported_directory if not prefects else None)
        finally:
            editor_opening[0] = False

    with page_shell("/prefects"):
        from nicegui_app.ui.trial_navigation import confirm_page_discard, register_page_leave_guard
        client = ui.context.client
        async def leave_people():
            def locked():
                from nicegui_app.ui.operation_gate import OPERATION_LOCK_KEY
                guard = pending_guard.get('directory')
                modal_busy = any(not item.is_deleted and bool(getattr(item, '_sy_prefect_submission_state', {}).get(key))
                    for item in client.elements.values() for key in ('busy', 'in_flight', 'unresolved'))
                return bool(app.storage.client.get(OPERATION_LOCK_KEY)) or modal_busy or editor_opening[0] or bool(guard and guard.navigation_locked()) or any(
                    owner.navigation_locked() for owner in tuple(getattr(client, '_sy_navigation_owners', ())))
            if locked():
                ui.notify(L('請先核對原儲存或匯入結果；原操作及輸入保留。',
                    'Reconcile the original save or import first. Its operation and input are retained.'), type='warning')
                return False
            guard = pending_guard.get('directory')
            pending = bool(guard and guard.dirty())
            pending = pending or any(not item.is_deleted and bool((state := getattr(item, '_sy_prefect_submission_state', {})).get('dirty'))
                and not state.get('saved') for item in client.elements.values())
            saved_inputs = next((owner.navigation_inputs for owner in tuple(getattr(client, '_sy_navigation_owners', ()))
                if isinstance(getattr(owner, 'navigation_inputs', None), dict)), {})
            saved_dialogs = [item.html_id for item in client.elements.values() if not item.is_deleted
                and getattr(item, '_sy_prefect_submission_state', {}).get('saved')]
            warning = L('此頁有尚未儲存的人員或匯入輸入。放棄這些輸入並離開？已儲存資料不受影響。',
                'Discard this page’s unsubmitted people or import inputs and leave? Saved data is unchanged.')
            dirty = await ui.run_javascript("""(() => {
              if(document.body.dataset.syFormComposing==='true'||document.querySelector('[data-setting-composing=true]')||
                document.querySelector('[data-testid=prefect-full-editor][data-composing=true]'))return null;
              const paste=document.querySelector('[data-testid=paste-prefect-import-input]');
              const text=paste?.matches('textarea')?paste:paste?.querySelector('textarea');
              const saved=""" + json.dumps(saved_inputs) + """;
              const savedDialogs=""" + json.dumps(saved_dialogs) + """;
              const file=document.querySelector('[data-testid=directory-import-form]');
              const revision=Number(file?.dataset.syImportFileRevision)||0;
              const mapping=!!document.querySelector('[data-testid=prefect-file-mapping] [role=combobox]');
              const fileDirty=saved.file ? !file || file.id!==saved.file.root || revision!==saved.file.revision : mapping || revision>0;
              const dirty=""" + json.dumps(pending) + """ || (!!text?.value && text.value!==saved.text) || fileDirty ||
                !!document.querySelector('[data-testid=prefect-editor-sheet][open]') ||
                Array.from(document.querySelectorAll('[data-testid=prefect-full-editor][data-dirty=true]')).some(dialog=>!savedDialogs.includes(dialog.id));
              return dirty;
            })()""")
            if type(dirty) is not bool or locked():
                return False
            if dirty and not await confirm_page_discard(warning):
                return False
            return not client.is_deleted and not locked()
        register_page_leave_guard(leave_people)
        with ui.column().classes("sy-task-heading w-full gap-2"):
            add_action = None
            with ui.row().classes("w-full items-center justify-between gap-2 sy-people-title"):
                ui.label(L("人員與公平", "People and fairness")).classes("text-2xl font-semibold").props("role=heading aria-level=1")
                if prefects:
                    add_action = ui.button(t("add_prefect"), icon="person_add", on_click=add_prefect).props("color=primary data-testid=people-add-person")
                    add_action.set_visibility(active_task == "directory")
            task_hint = ui.label(task_copy[active_task]).classes("text-sm text-[var(--sy-muted)]").props("data-testid=people-task-hint")
            task_hint.set_visibility(bool(prefects) or active_task != "directory")
        imported_navigation = [None]
        async def reload_imported_directory():
            if imported_navigation[0] is not None:
                await imported_navigation[0]()
                return
            if current_page_context() is not page_context:
                return
            require_runtime_principal_active(page_context.principal)
            if not await leave_people():
                return
            if current_page_context() is not page_context:
                return
            require_runtime_principal_active(page_context.principal)
            navigate_to('/prefects?task=directory')
        with ui.column().classes("sy-surface w-full p-4 gap-2").props(
                "role=status data-testid=people-import-refresh") as import_refresh:
            ui.label(L('名冊已更新。請重新讀取，查看最新名單及報表。',
                'The directory has changed. Reload to see the latest list and reports.'))
            ui.button(L("重新讀取最新名冊", "Reload latest directory"), on_click=reload_imported_directory).props(
                "outline data-testid=people-import-refresh-directory")
        import_refresh.set_visibility(False)
        empty_directory = None

        def directory_changed():
            if empty_directory is not None:
                empty_directory.set_visibility(False)
            import_refresh.set_visibility(imported_navigation[0] is None or tabs.value != "ai_import")
        def import_completed(navigate):
            imported_navigation[0] = navigate
            directory_changed()
        with ResponsiveTabs(value=active_task).classes("w-full sy-fg-action sy-task-tabs").props("data-testid=people-task-navigation") as tabs:
            directory_tab = ui.tab("directory", label=t("directory"), icon="groups").props("data-testid=people-task-directory")
            import_tab = ui.tab("ai_import", label=L("匯入名單", "Import people"), icon="upload_file").props("data-testid=people-task-import")
            fairness_tab = ui.tab("fairness", label=t("audit"), icon="balance").props(
                "data-testid=people-task-fairness "
                "data-sy-icon-motion-role=navigation "
                "data-sy-icon-story-to=fact_check "
                "data-sy-icon-story-category=preview"
            )

        def selected_task(event) -> None:
            selected = event.value
            if selected not in task_copy:
                return
            task_hint.set_text(task_copy[selected])
            task_hint.set_visibility(bool(prefects) or selected != "directory")
            if imported_navigation[0] is not None:
                import_refresh.set_visibility(selected != "ai_import")
            if add_action is not None:
                add_action.set_visibility(selected == "directory")
            # Only the current task is remembered; mounted editor/import state
            # stays in its original keep-alive panel and is never auto-saved.
            ui.run_javascript("const url=new URL(location.href);url.searchParams.set('task'," + json.dumps(selected) + ");history.replaceState(null,'',url.pathname+url.search+url.hash);")

        tabs.on_value_change(selected_task)
        with ui.tab_panels(tabs, value=active_task, animated=False, keep_alive=True).classes("w-full bg-transparent"):
            with ui.tab_panel("directory").classes("px-0 sy-directory-panel"):
                if not prefects:
                    with ui.element("section").classes("sy-empty-state sy-empty-state--illustrated w-full mb-5").props(
                        "data-testid=empty-prefect-directory role=status"
                    ) as empty_directory:
                        ui.icon("group_add").classes("sy-empty-state-icon").props("aria-hidden=true")
                        ui.label(t("empty_prefect_title")).classes("text-xl font-semibold")
                        ui.label(t("empty_prefect_detail")).classes(
                            "text-sm leading-6 text-[var(--sy-muted)] max-w-2xl text-center"
                        )
                        with ui.row().classes("sy-mobile-actions justify-center gap-3 flex-wrap mt-2"):
                            ui.button(
                                t("empty_prefect_add_action"),
                                icon="person_add",
                                on_click=add_prefect,
                            ).props("color=primary data-testid=empty-add-prefect")
                            ui.button(
                                t("empty_prefect_import_action"),
                                icon="upload_file",
                                on_click=lambda: tabs.set_value("ai_import"),
                            ).props("outline color=primary data-testid=empty-open-import")
                if prefects:
                    pending_guard["directory"] = _render_inline_prefect_directory(
                        workflow,
                        prefects,
                        on_full_edit=show_full_editor,
                    )
                    from nicegui_app.ui.directory_management import render_directory_management
                    render_directory_management(workflow, prefects, flush=clean_directory,
                        reviewed_version=pending_guard["directory"].reviewed_version, full_edit=show_full_editor,
                        on_archived=directory_changed)
            render_lazy_tab(tabs, "ai_import", lambda: _render_prefect_import(
                workflow, flush_directory, tabs, allow_leave=leave_people, on_imported=import_completed))
            render_lazy_tab(tabs, "fairness", lambda: _render_fairness_panel(workflow))


def _render_prefect_import(workflow, flush_directory, tabs, *, allow_leave, on_imported=None) -> None:
    with ui.element("div").classes("contents") as protected:
        _render_prefect_import_body(workflow, flush_directory, tabs, protected,
                                    allow_leave=allow_leave, on_imported=on_imported)


def _render_prefect_import_body(workflow, flush_directory, tabs, protected, *, allow_leave, on_imported=None) -> None:
    """Local file/text import with explicit mapping, preview and atomic save."""
    generation = [0]
    attempt = DirectoryImportAttempt(protected, workflow, current_page_context())
    protected.props('data-testid=directory-import-form')
    file_revision_handler = "() => {const root=document.getElementById(" + json.dumps(protected.html_id) + ");" + (
        "if(root)root.dataset.syImportFileRevision=String((Number(root.dataset.syImportFileRevision)||0)+1);}")
    file_added_handler = "files => {const root=document.getElementById(" + json.dumps(protected.html_id) + ");" + (
        "if(root){root.dataset.syImportFileRevision=String((Number(root.dataset.syImportFileRevision)||0)+1);root.dataset.syImportFilePending='true';}}")
    completion = ui.row().classes("w-full items-center justify-between gap-2").props(
        "data-testid=directory-import-completion role=region aria-label=\"" + L("已完成的匯入", "Completed import") + "\"")
    completion.set_visibility(False)

    async def view_imported_directory() -> None:
        if not attempt.authorize():
            return
        if attempt.blocked():
            attempt.note(L("請先核對原匯入結果或修復備份，再重新讀取名冊。",
                "Settle the original import or repair its backup before reloading the directory."))
            return
        if not await allow_leave():
            return
        if attempt.authorize() and not attempt.blocked():
            navigate_to("/prefects?task=directory")

    def show_completed_import() -> None:
        # DirectoryImportAttempt validates and retains the durable receipt before
        # calling this presentation hook. Do not clear a newer input generation.
        if not attempt.alive() or not attempt.receipt:
            return
        reviewed = attempt.receipt["identityReview"]["rows"]
        created = sum(row["effect"] == "create" for row in reviewed)
        reused = len(reviewed) - created
        completion.clear()
        with completion:
            ui.label(L(f"已核對 {len(reviewed)} 筆：新增 {created} 人，沿用既有人員 {reused} 人。",
                f"Reviewed {len(reviewed)} rows: {created} created, {reused} existing people reused.")).props(
                    "data-testid=directory-import-completion-counts")
            ui.button(L("查看最新名冊", "View latest directory"), on_click=view_imported_directory).props(
                "outline data-testid=directory-import-view-directory")
        completion.set_visibility(True)
        if on_imported is not None:
            on_imported(view_imported_directory)
        if tabs.value == "ai_import":
            completion.run_method("scrollIntoView", {"block": "center"})

    page_context = current_page_context()
    import_allowed = _allows(Capability.DATA_IMPORT) and _allows(Capability.FILE_UPLOAD)

    def require_file_import() -> None:
        if not attempt.alive():
            raise PermissionError("import page is closed")
        _require_import_callback(page_context, Capability.DATA_IMPORT, Capability.FILE_UPLOAD)
    if not import_allowed:
        _render_restricted_capability(icon="lock")
    with ui.column().classes("sy-operations-panel sy-operations-panel--flat w-full gap-3"):
        ui.label(t("file_import_title")).classes("text-lg font-semibold").props("role=heading aria-level=2")
        ui.label(t("ai_import_help")).classes("text-sm text-[var(--sy-muted)] max-w-3xl")
        upload_target = ui.column().classes("w-full gap-2")
        ui.label(t("file_import_intro")).classes("text-sm text-[var(--sy-muted)]")
        ui.button(
            t("download_import_template"),
            icon="download",
            on_click=lambda: ui.download(prefect_import_template_csv(), "sing-yin-prefect-import-template.csv"),
        ).props("outline color=primary")
        ui.label(t("import_template_notice")).classes("text-sm text-[var(--sy-muted)] max-w-3xl")
        file_state: dict[str, object | None] = {
            "filename": None,
            "content": None,
            "parsed": None,
            "revision": 0,
        }
        file_preview_state: dict[str, object | None] = {
            "value": None,
            "fingerprint": None,
            "command_id": None,
        }
        import_button_state: dict[str, object | None] = {"value": None}
        mapping_controls: dict[str, object] = {}
        mapping_area = ui.column().classes("w-full gap-3 mt-4").props(
            "data-testid=prefect-file-mapping"
        )
        file_preview_area = ui.column().classes("w-full gap-3 mt-4").props(
            "data-testid=prefect-file-preview"
        )

        def set_file_import_enabled(enabled: bool) -> None:
            if not attempt.alive():
                return
            button = import_button_state["value"]
            if button is None:
                return
            if enabled:
                button.enable()
            else:
                button.disable()

        def invalidate_file_preview() -> None:
            if not attempt.alive():
                return
            generation[0] += 1
            file_preview_state["value"] = None
            file_preview_state["fingerprint"] = None
            file_preview_state["command_id"] = None
            file_preview_state["identity"] = None
            file_preview_state["native_revision"] = None
            file_preview_area.clear()
            set_file_import_enabled(False)

        def reset_file_import_state() -> int:
            """Start a new upload generation and remove every stale write action."""
            if not attempt.alive():
                return int(file_state["revision"] or 0)
            file_state["revision"] = int(file_state["revision"] or 0) + 1
            invalidate_file_preview()
            mapping_controls.clear()
            mapping_area.clear()
            import_button_state["value"] = None
            file_state["filename"] = None
            file_state["content"] = None
            file_state["parsed"] = None
            return int(file_state["revision"])

        def current_mapping() -> dict[str, str]:
            return {
                target: str(control.value)
                for target, control in mapping_controls.items()
                if control.value
            }

        def current_file_fingerprint(
            parsed: ParsedImportFile,
            mapping: Mapping[str, str],
        ) -> str | None:
            filename = file_state["filename"]
            content = file_state["content"]
            if not isinstance(filename, str) or not isinstance(content, bytes):
                return None
            return _prefect_file_preview_fingerprint(
                filename=filename,
                content=content,
                sheet_name=parsed.sheet_name,
                mapping=mapping,
            )

        def safe_parse_file(filename: str, content: bytes, sheet_name: str | None = None):
            _require_import_effect(page_context, Capability.DATA_IMPORT, Capability.FILE_UPLOAD)
            try:
                return parse_prefect_file(filename, content, sheet_name=sheet_name), None
            except PrefectFileImportError as error:
                return None, error

        async def render_mapping(parsed: ParsedImportFile | None, *, revision: int,
                                 problem: WorksheetProblem | None = None) -> None:
            require_file_import()
            if revision != file_state["revision"]:
                return
            invalidate_file_preview()
            mapping_controls.clear()
            mapping_area.clear()
            import_button_state["value"] = None
            file_state["parsed"] = parsed
            sheet_names = problem.sheets if problem else parsed.sheet_names
            selected_sheet = problem.selected if problem else parsed.sheet_name
            with mapping_area:
                if parsed is not None:
                    ui.label(str(parsed.filename)).classes("w-full font-semibold break-words")
                    ui.label(t("file_import_detected", rows=len(parsed.rows), columns=len(parsed.headers))).classes(
                        "text-sm text-[var(--sy-muted)]")

                if len(sheet_names) > 1:
                    sheet_select = ui.select(
                        label=t("select_worksheet"),
                        options=list(sheet_names),
                        value=selected_sheet,
                    ).classes("w-full max-w-md").props("data-testid=prefect-worksheet")

                    async def change_sheet() -> None:
                        require_file_import()
                        file_state["revision"] = int(file_state["revision"] or 0) + 1
                        sheet_revision = int(file_state["revision"])
                        invalidate_file_preview()
                        file_state["parsed"] = None
                        filename = str(file_state["filename"] or "")
                        content = bytes(file_state["content"] or b"")
                        result = await _run_with_progress(
                            lambda: safe_parse_file(filename, content, str(sheet_select.value)),
                            title_key="progress_import_file_title",
                            working_key="progress_import_file_working",
                            icon="table_view",
                        )
                        if sheet_revision != file_state["revision"]:
                            return
                        if result is _OPERATION_FAILED:
                            return
                        reparsed, parse_error = result
                        if parse_error and not isinstance(parse_error, WorksheetProblem):
                            ui.notify(_prefect_file_error_text(parse_error), type="negative", timeout=8_000)
                            return
                        await render_mapping(reparsed, revision=sheet_revision, problem=parse_error)

                    sheet_select.on_value_change(lambda _event: change_sheet())
                    sheet_select.on('update:model-value', js_handler=file_revision_handler)

                if problem:
                    ui.label(_prefect_file_error_text(problem) + L("請選擇另一張工作表。", " Choose another worksheet.")).props(
                        "role=alert data-testid=prefect-worksheet-problem")
                    return
                local_mapping = suggest_local_column_mapping(parsed.headers)
                ui.label(t("column_mapping_title")).classes("font-semibold mt-2")
                ui.label(t("column_mapping_intro")).classes("text-sm text-[var(--sy-muted)]")
                target_labels = {
                    "source_namespace": L("來源系統（選填）", "Source namespace (optional)"),
                    "source_key": L("來源識別碼（選填）", "Source row key (optional)"),
                    "name_zh": t("name_zh"),
                    "form": t("form"),
                    "class_name": t("class_name"),
                    "role": t("role"),
                    "available_days": t("availability"),
                    "remarks": t("remarks"),
                }
                with ui.grid(columns=2).classes("w-full gap-3 sy-import-mapping-grid"):
                    for target in TARGET_FIELDS:
                        control = ui.select(
                            label=target_labels[target],
                            options=list(parsed.headers),
                            value=local_mapping.get(target),
                        ).props(f"clearable data-testid=prefect-mapping-{target}").classes("w-full")
                        control.on_value_change(lambda _event: invalidate_file_preview())
                        control.on('update:model-value', js_handler=file_revision_handler)
                        mapping_controls[target] = control


                async def preview_file_mapping() -> None:
                    require_file_import()
                    invalidate_file_preview()
                    preview_generation = generation[0]
                    native = await ui.run_javascript("(() => {const root=document.getElementById(" +
                        json.dumps(protected.html_id) + ");return root ? {revision:Number(root.dataset.syImportFileRevision)||0,pending:root.dataset.syImportFilePending==='true'} : null;})()")
                    if (not isinstance(native, dict) or type(native.get('revision')) is not int or native['revision'] < 0
                            or native.get('pending') is not False or generation[0] != preview_generation):
                        return
                    if revision != file_state["revision"] or file_state["parsed"] is not parsed:
                        ui.notify(t("operation_error"), type="negative")
                        return
                    mapping = current_mapping()
                    try:
                        validate_target_mapping(mapping, parsed.headers)
                    except PrefectFileImportError as error:
                        _render_import_preview_content(
                            file_preview_area, ImportPreview((), (str(error),), error.code))
                        return
                    preview = parse_prefect_import_rows(list(parsed.rows), target_to_source=mapping)
                    file_preview_state["value"] = preview
                    _render_import_preview_content(file_preview_area, preview)
                    if not preview.issues and preview.rows:
                        file_preview_state["fingerprint"] = current_file_fingerprint(parsed, mapping)
                        file_preview_state["command_id"] = f"prefect-file-import-ui:{uuid4().hex}"
                        file_preview_state["native_revision"] = native['revision']
                        set_file_import_enabled(file_preview_state["fingerprint"] is not None)

                async def import_file_preview() -> None:
                    require_file_import()
                    if attempt.blocked():
                        attempt.note()
                        return
                    preview = file_preview_state["value"]
                    if (
                        not isinstance(preview, ImportPreview)
                        or preview.issues
                        or not preview.rows
                        or revision != file_state["revision"]
                        or file_state["parsed"] is not parsed
                    ):
                        invalidate_file_preview()
                        ui.notify(t("operation_error"), type="negative")
                        return
                    mapping = current_mapping()
                    try:
                        validate_target_mapping(mapping, parsed.headers)
                    except PrefectFileImportError as error:
                        invalidate_file_preview()
                        _render_import_preview_content(
                            file_preview_area, ImportPreview((), (str(error),), error.code))
                        return
                    fingerprint = current_file_fingerprint(parsed, mapping)
                    if fingerprint is None or fingerprint != file_preview_state["fingerprint"]:
                        invalidate_file_preview()
                        ui.notify(t("operation_error"), type="negative")
                        return
                    fresh_preview = parse_prefect_import_rows(
                        list(parsed.rows),
                        target_to_source=mapping,
                    )
                    if fresh_preview.issues or not fresh_preview.rows:
                        invalidate_file_preview()
                        ui.notify(t("operation_error"), type="negative")
                        return
                    if not await flush_directory():
                        ui.notify(t("prefect_import_pending_blocked"), type="warning")
                        return
                    if (file_preview_state["value"] is not preview
                            or current_file_fingerprint(parsed, current_mapping()) != fingerprint):
                        invalidate_file_preview()
                        return
                    import_command = str(file_preview_state["command_id"])
                    identity = file_preview_state.get("identity") or await review_import_identities(workflow, fresh_preview.rows, lifetime=attempt)
                    if identity is None:
                        return
                    if file_preview_state["value"] is not preview or current_file_fingerprint(parsed, current_mapping()) != fingerprint:
                        invalidate_file_preview()
                        return
                    file_preview_state["identity"] = identity
                    current_generation = generation[0]
                    native = await ui.run_javascript("(() => {const root=document.getElementById(" +
                        json.dumps(protected.html_id) + ");return root ? {revision:Number(root.dataset.syImportFileRevision)||0,pending:root.dataset.syImportFilePending==='true'} : null;})()")
                    if (not isinstance(native, dict) or type(native.get('revision')) is not int or native['revision'] < 0
                            or native.get('pending') is not False or native['revision'] != file_preview_state.get('native_revision')
                            or generation[0] != current_generation
                            or file_preview_state['value'] is not preview or current_file_fingerprint(parsed, current_mapping()) != fingerprint):
                        return
                    native_revision = native['revision']
                    def completed_file():
                        if generation[0] == current_generation:
                            attempt.navigation_inputs['file'] = {'root': protected.html_id, 'revision': native_revision}
                            set_file_import_enabled(False)
                        show_completed_import()
                    await attempt.submit(fresh_preview.rows, identity, import_command,
                        after=completed_file)

                with ui.row().classes("w-full gap-3 flex-wrap mt-2"):
                    ui.button(
                        t("preview_mapped_file"),
                        icon="fact_check",
                        on_click=preview_file_mapping,
                    ).props("outline color=primary data-testid=preview-prefect-file")
                    import_button = ui.button(
                        t("import_prefects"),
                        icon="upload",
                        on_click=import_file_preview,
                    ).props("color=primary data-testid=import-prefect-file")
                    import_button.disable()
                    import_button_state["value"] = import_button

        async def upload_prefect_file(event: events.UploadEventArguments) -> None:
            if not import_allowed:
                ui.notify(t("access_restricted_title"), type="warning")
                return
            require_file_import()
            revision = reset_file_import_state()
            try:
                native_upload_revision = await ui.run_javascript("(() => {const root=document.getElementById(" +
                    json.dumps(protected.html_id) + ");return root ? Number(root.dataset.syImportFileRevision)||0 : null;})()")
                if type(native_upload_revision) is not int or native_upload_revision < 0:
                    return
                try:
                    content = await _read_prefect_upload_with_limit(event.file)
                except PrefectFileImportError as error:
                    if not attempt.alive():
                        return
                    ui.notify(_prefect_file_error_text(error), type="negative", timeout=8_000)
                    return
                except Exception as error:
                    if not attempt.alive():
                        return
                    ui.notify(
                        _prefect_upload_read_failure_text(error),
                        type="negative",
                        timeout=8_000,
                    )
                    return
                require_file_import()
                filename = event.file.name
                if revision != file_state["revision"]:
                    return
                file_state["filename"] = filename
                file_state["content"] = content
                result = await _run_with_progress(
                    lambda: safe_parse_file(filename, content),
                    title_key="progress_import_file_title",
                    working_key="progress_import_file_working",
                    icon="table_view",
                )
                if revision != file_state["revision"]:
                    return
                if result is _OPERATION_FAILED:
                    return
                parsed, parse_error = result
                if parse_error and not isinstance(parse_error, WorksheetProblem):
                    ui.notify(_prefect_file_error_text(parse_error), type="negative", timeout=8_000)
                    return
                await render_mapping(parsed, revision=revision, problem=parse_error)
                if revision == file_state['revision'] and file_state['parsed'] is parsed:
                    await ui.run_javascript("(() => {const root=document.getElementById(" + json.dumps(protected.html_id) +
                        ");if(root&&Number(root.dataset.syImportFileRevision)===" + str(native_upload_revision) +
                        ")root.dataset.syImportFilePending='false';})()")
            finally:
                if attempt.alive() and not upload_control.is_deleted:
                    upload_control.reset()

        def reject_prefect_file() -> None:
            if not attempt.alive():
                return
            reset_file_import_state()
            upload_control.reset()
            ui.notify(t("prefect_file_rejected"), type="negative")

        with upload_target:
            upload_control = ui.upload(
                label=t("choose_prefect_file"),
                max_file_size=MAX_IMPORT_BYTES,
                max_files=1,
                on_upload=upload_prefect_file,
                on_rejected=reject_prefect_file,
                auto_upload=True,
            ).props("accept=.csv,.xlsx data-testid=prefect-file-upload").classes("w-full")

        def upload_interrupted():
            if attempt.alive():
                reset_file_import_state()
                upload_control.reset()
                ui.notify(L("上載中斷，請重新選擇檔案。", "Upload interrupted. Choose the file again."), type="warning")

        upload_control.on('added', js_handler=file_added_handler)
        upload_control.on('failed', upload_interrupted, args=[])
        list_upload_button(upload_control, choose=t("choose_prefect_file"), cancel=L("取消上載", "Cancel upload"),
                           test_id="prefect-file-picker")
        if not import_allowed:
            upload_control.disable()

    ui.separator()
    ui.label(t("paste_import_fallback")).classes("text-lg font-semibold").props("role=heading aria-level=2")
    ui.label(t("paste_import_fallback_detail")).classes("text-sm text-[var(--sy-muted)]")
    import_text = ui.textarea(label=t("ai_import_input")).props(
        f"name=prefect-import autocomplete=off maxlength={MAX_IMPORT_BYTES} "
        "data-testid=paste-prefect-import-input"
    ).classes("w-full")
    if not _allows(Capability.CLIPBOARD_INGEST):
        import_text.disable()
    preview_state: dict[str, ImportPreview | None] = {"value": None}
    preview_fingerprint: dict[str, str | None] = {"value": None}
    text_import_command: dict[str, str | None] = {"value": None}
    text_import_button_state: dict[str, object | None] = {"value": None}
    preview_area = ui.column().classes("w-full gap-3 mt-4").props("data-testid=prefect-paste-preview")

    def set_text_import_enabled(enabled: bool) -> None:
        if not attempt.alive():
            return
        button = text_import_button_state["value"]
        if button is None:
            return
        if enabled:
            button.enable()
        else:
            button.disable()

    def invalidate_text_preview() -> None:
        if not attempt.alive():
            return
        generation[0] += 1
        preview_state["value"] = None
        preview_state["identity"] = None
        preview_fingerprint["value"] = None
        text_import_command["value"] = None
        preview_area.clear()
        set_text_import_enabled(False)

    def handle_text_change(event: object) -> None:
        if preview_state["value"] is None:
            return
        text = str(getattr(event, "value", "") or "")
        approved_fingerprint = preview_fingerprint["value"]
        if (
            approved_fingerprint is None
            or _prefect_text_preview_fingerprint(text) != approved_fingerprint
        ):
            invalidate_text_preview()

    import_text.on_value_change(handle_text_change)

    async def current_import_text() -> str:
        if not attempt.alive():
            raise PermissionError("import page is closed")
        value = await ui.run_javascript("""(() => {
            const el=document.querySelector('[data-testid=paste-prefect-import-input]');
            return (el?.matches('textarea')?el:el?.querySelector('textarea'))?.value;
        })()""", timeout=5)
        if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_IMPORT_BYTES:
            raise ValueError("Import text is unavailable or exceeds the limit.")
        return value


    async def preview_import() -> None:
        if not attempt.alive():
            return
        if not _require_clipboard_ingest(invalidate_text_preview):
            return
        try:
            text = await current_import_text()
        except (ValueError, TimeoutError):
            ui.notify(t("operation_error"), type="warning")
            return
        if not attempt.alive():
            return
        preview_import_button.disable()
        try:
            preview = await _parse_pasted_prefects_off_loop(text, page_context=page_context)
        except Exception as error:
            if not attempt.alive():
                return
            reference = record_operator_failure(
                error,
                action="prefect_paste_preview",
            )
            invalidate_text_preview()
            ui.notify(
                t("prefect_paste_parse_failed", reference=reference),
                type="negative",
                timeout=8_000,
            )
            return
        finally:
            if attempt.alive() and _allows(Capability.CLIPBOARD_INGEST):
                preview_import_button.enable()
        if not attempt.alive():
            return
        try:
            unchanged = text == await current_import_text()
        except (ValueError, TimeoutError):
            unchanged = False
        if not unchanged:
            invalidate_text_preview()
            ui.notify(t("prefect_paste_changed_during_preview"), type="warning", timeout=6_000)
            return
        _require_import_callback(page_context, Capability.CLIPBOARD_INGEST)
        preview_state["value"] = preview
        preview_state["identity"] = None
        preview_fingerprint["value"] = None
        _render_import_preview_content(preview_area, preview)
        ready = not preview.issues and bool(preview.rows)
        if ready:
            preview_fingerprint["value"] = _prefect_text_preview_fingerprint(text)
            text_import_command["value"] = f"prefect-text-import-ui:{uuid4().hex}"
        set_text_import_enabled(ready)

    async def import_preview() -> None:
        if attempt.blocked():
            attempt.note()
            return
        preview = preview_state["value"]
        if preview is None or preview.issues or not preview.rows:
            ui.notify(t("operation_error"), type="negative")
            return
        try:
            text = await current_import_text()
        except (ValueError, TimeoutError):
            ui.notify(t("operation_error"), type="warning")
            return
        fingerprint = _prefect_text_preview_fingerprint(text)
        if fingerprint != preview_fingerprint["value"]:
            invalidate_text_preview()
            ui.notify(t("operation_error"), type="negative")
            return
        if not await flush_directory():
            ui.notify(t("prefect_import_pending_blocked"), type="warning")
            return
        try:
            unchanged = preview_state["value"] is preview and text == await current_import_text()
        except (ValueError, TimeoutError):
            unchanged = False
        if not unchanged:
            invalidate_text_preview()
            ui.notify(t("prefect_paste_changed_during_preview"), type="warning")
            return
        if not _require_clipboard_ingest(invalidate_text_preview):
            return
        import_command = str(text_import_command["value"])
        identity = preview_state.get("identity") or await review_import_identities(workflow, preview.rows, lifetime=attempt)
        if identity is None:
            return
        if preview_state["value"] is not preview or text != await current_import_text():
            invalidate_text_preview()
            return
        preview_state["identity"] = identity
        current_generation = generation[0]
        def completed_text():
            if generation[0] == current_generation:
                attempt.navigation_inputs['text'] = text
                set_text_import_enabled(False)
            show_completed_import()
        await attempt.submit(preview.rows, identity, import_command,
            after=completed_text)

    with ui.row().classes("sy-mobile-actions gap-3 mt-4"):
        preview_import_button = ui.button(t("preview_import"), icon="fact_check", on_click=preview_import).props(
            "outline color=primary data-testid=preview-pasted-prefects"
        )
        import_button = ui.button(t("import_prefects"), icon="upload", on_click=import_preview).props(
            "color=primary data-testid=import-pasted-prefects"
        )
        import_button.disable()
        text_import_button_state["value"] = import_button
        if not _allows(Capability.CLIPBOARD_INGEST):
            preview_import_button.disable()


@ui.page("/audit")
def audit_page() -> None:
    """Open fairness evidence directly without losing the caller's intent."""

    workflow = get_workflow()
    with page_shell("/prefects", compact=True):
        render_back_action(
            t("back_to_prefect_directory"),
            "/prefects",
            test_id="back-to-prefect-directory",
        )
        _render_fairness_panel(workflow)
