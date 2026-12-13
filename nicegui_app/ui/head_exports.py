"""Page-owned Head download dialog; no publishing, native share or mutation."""
from nicegui_app.ui.date_display import date_range_text
from nicegui import run,ui
from nicegui_app.ui.date_display import date_selection_text
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.downloads import single_use_download_script,DownloadFailureTarget
from nicegui_app.services.roster_export_session import RosterExportSession
from nicegui_app.services.workflow_types import WorkflowConflictError
from nicegui_app.services.head_roster_exports import HeadRosterExportOptions, prepare, supports_workbook
from nicegui_app.ui.export_appearance import AppearanceInput, ExportAppearanceEditor
import json
from nicegui_app.ui.components import native_dialog
from nicegui_app.ui.roster_themes import DEFAULT_THEME, current_roster_theme, roster_theme_appearance, roster_theme_options
from html import escape


def _bind_export_cleanup(owner,callback):
    """One client hook per page owner; never retain every closed dialog."""
    owner._head_export_cleanup=callback
    if not getattr(owner,'_head_export_cleanup_registered',False):
        owner._head_export_cleanup_registered=True
        def close_active():
            active=getattr(owner,'_head_export_cleanup',None)
            if active is not None:active()
        owner.client.on_disconnect(close_active)


async def open_head_exports(portal,identity,version,owner, *, reload_publication=None):
    if not owner.alive() or owner.unresolved() or owner.busy:return
    if getattr(owner,'_head_export_request',None) is not None:return
    marker=object();owner._head_export_request=marker
    try:
        initial=await run.io_bound(lambda:portal.head_export_document(identity,expected_version=version))
        catalog=await run.io_bound(lambda:portal.roster_workspace().export_profiles())
    except PermissionError:
        owner._head_export_request=None;owner.deny();return
    except Exception:
        owner._head_export_request=None
        owner.note(L('此版本已變更或無法匯出，請先重新載入。','This version changed or is unavailable. Reload before exporting.'));return
    if not owner.alive():owner._head_export_request=None;return
    session=RosterExportSession();session.open();state=dict(busy=False,disposed=False,zoomed=False)
    with native_dialog(title=L('預覽及下載當值表','Preview and download roster'), description='',
            test_id='head-export-dialog') as dialog:
        dialog.classes('sy-roster-export-dialog')
        draft = hasattr(initial.snapshot, 'draft')
        with ui.row().classes('sy-export-period'):
            ui.label(date_selection_text(day.duty_date for day in initial.presentation.days)).style(
                'white-space:pre-line').props('data-testid=head-export-source').props(f'data-source={identity}')
            with ui.row().classes('items-baseline gap-1'):
                source_state = ui.label(L('已儲存草稿', 'Saved draft') if draft else L('已發布', 'Published'))
                ui.label(f'v{version}').props('data-testid=head-export-version')
        weekly = initial.presentation.mode == 'weekly'
        plan = initial.snapshot.draft if draft else initial.snapshot.plan
        dates = [day.duty_date.isoformat() for day in initial.presentation.days]
        theme = current_roster_theme()
        profiles = {item.profile.profile_id: item for item in catalog.profiles}
        profile_labels = {key: item.profile.name for key, item in profiles.items()}
        for key, chinese, english in (('classic_blue', '經典深藍', 'Classic Blue'),
                                      ('monochrome_print', '黑白列印', 'Monochrome Print')):
            if key in profile_labels:
                profile_labels[key] = L(chinese, english)
        choices = dict(language='en', format='pdf', variant='whatsapp', page='1', limit='10',
                       style=theme if theme != DEFAULT_THEME else catalog.default_id)
        option_values = {}
        def select(name,label,options):
            option_values[name] = options
            identifier='head-export-'+name
            markup=f'<label for="{identifier}">{escape(label)}</label><select id="{identifier}" data-testid="{identifier}" class="sy-native-select w-full">'
            markup+=''.join(f'<option value="{escape(k)}"{" selected" if k == choices[name] else ""}>{escape(v)}</option>'
                            for k,v in options.items())+'</select>'
            control=ui.html(markup).classes('w-full sy-export-field')
            def receive(event):
                value=event.args.get('value') if type(event.args) is dict else None
                if isinstance(value, str) and value in option_values[name]:
                    choices[name] = value
                    if name == 'limit':
                        choices['page'] = '1'
                    changed()
            control.on('change', receive, js_handler="""event => {
                const status = event.target.closest('dialog')?.querySelector('[data-testid="head-export-status"]');
                if (status) status.dataset.exportOptionsRevision = String(Number(status.dataset.exportOptionsRevision || '0') + 1);
                if (event.target.id === 'head-export-limit') {
                    const days = DATE_LIST;
                    const page = event.target.closest('dialog').querySelector('#head-export-page');
                    const count = Number(event.target.value);
                    if (page && Number.isInteger(count) && count >= 1 && count <= 10) {
                        const pages = Math.ceil(days.length/count);
                        page.replaceChildren(...Array.from({length:pages}, (_, i) => {
                            const from = days[i*count], to = days[Math.min(days.length, (i+1)*count)-1];
                            return new Option(`${i+1}/${pages} · ${from}${from === to ? '' : ' – ' + to}`, String(i+1));
                        }));
                    }
                }
                emit({value:event.target.value});
            }""".replace("DATE_LIST", json.dumps(dates)))
            return control
        language_control = select('language',L('檔案語言','File language'),{'en':'English'})
        formats = {'pdf': 'PDF', 'png': 'PNG', 'jpg': 'JPG'}
        if supports_workbook(initial.presentation):
            formats['xlsx'] = 'Excel (XLSX)'
        select('format',L('格式','Format'),formats)
        theme_styles = roster_theme_options(include_default=False)
        styles = {**profile_labels, **theme_styles, 'custom': L('本次自訂配色', 'Colors for this export')}
        if weekly:
            styles = {'fixed': L('固定校方版式', 'Fixed school layout'), **styles}
        style = select('style', L('輸出版式', 'Output style'), styles)
        workbook_note = ui.label(L('Excel 只包含「值班表」；未安排的格子留白。',
                                  'Excel contains only the duty roster. Unassigned cells are blank.')).classes('text-sm')
        fixed_note = ui.label(L('固定校方版式保留本更表的崗位及地點，沿用校方配色。',
                               'The fixed school layout keeps this roster’s posts and locations and uses the school colors.')).classes('text-sm')
        pdf_note = ui.label().classes('text-sm')
        variant = page_control = limit_control = None
        if weekly:
            variant = select('variant',L('圖片版式','Image layout'),
                {'whatsapp':L('完整當值表','Full roster'),'avatar':L('群組頭像版','Group avatar')})
        else:
            limit_control = select('limit', L('圖片每頁日期數', 'Dates per image'), {str(i): str(i) for i in range(10, 0, -1)})
        sections = initial.presentation.date_pages()
        pages = {str(i): f"{i}/{len(sections)} · " + date_selection_text(day.duty_date for day in section.days).replace('\n', ' · ')
                 for i, section in enumerate(sections, 1)}
        page_control = select('page', L('圖片頁面', 'Image page'), pages)
        option_values['page'] = {str(i): '' for i in range(1, len(dates) + 1)}
        workbook_note.set_visibility(False)
        fixed_note.set_visibility(weekly)
        for control in (variant, page_control, limit_control):
            if control is not None:
                control.set_visibility(False)
        from nicegui_app.ui.i18n import current_locale
        palette_mode = f'custom-{plan.schedule.mode.value}' if initial.presentation.mode == 'custom' else initial.presentation.mode
        appearance = AppearanceInput()
        def appearance_changed(event):
            if not alive():
                return
            try:
                if appearance.accept(event.args):
                    palette.acknowledge(appearance)
                    changed()
            except ValueError:
                message(L('配色未能讀取，請重新選擇。', 'Could not read the colors. Choose them again.'))
        palette = ExportAppearanceEditor(english=current_locale() == 'en', on_change=appearance_changed, mode=palette_mode).props(
            'data-head-export-appearance')
        palette.set_visibility(choices['style'] == 'custom')
        status=ui.element('div').props('role=status aria-live=polite tabindex=-1 data-testid=head-export-status')
        actions = ui.row().classes('w-full gap-2 flex-wrap sy-export-actions')
        preview_area = ui.column().classes('w-full').style('min-width:0;overflow:auto').props(
            'data-testid=head-export-preview-image')
        preview_area.set_visibility(False)
        def zoom_preview():
            state['zoomed'] = not state['zoomed']
            preview_area.classes(add='sy-roster-preview-zoom' if state['zoomed'] else '',
                                 remove='' if state['zoomed'] else 'sy-roster-preview-zoom')
            zoom_button.set_text(L('顯示整頁','Fit page') if state['zoomed'] else L('放大預覽','Enlarge preview'))
        zoom_button = ui.button(L('放大預覽','Enlarge preview'),on_click=zoom_preview).props(
            'flat data-testid=head-export-zoom')
        zoom_button.move(actions)
        zoom_button.set_visibility(False)
        def alive():return not state['disposed'] and session.opened and owner.alive() and not status.is_deleted
        def message(text, *, error=False):
            if not alive():return
            status.run_method('setAttribute', 'role', 'alert' if error else 'status')
            status.run_method('setAttribute', 'aria-live', 'assertive' if error else 'polite')
            status.run_method('replaceChildren', text)

        async def check_source(generation, *, preview=False):
            # The file can become obsolete between preparation and the browser GET.
            # Re-read only on failure and never switch or download another version here.
            if not alive() or generation != str(session.generation):return
            try:
                current = await run.io_bound(lambda: portal.head_roster_draft(identity) if draft
                                             else portal.head_roster_publication(identity))
            except PermissionError:
                if alive():
                    dialog.run_method('close')
                    owner.deny()
                return
            except Exception:
                return  # Keep the original failure and support reference.
            if not alive() or generation != str(session.generation):return
            if not draft and current.status != 'published':
                reason = L('這份更表已撤回。', 'This roster has been withdrawn.')
            elif current.version > version:
                reason = L(f'草稿已更新至 v{current.version}。請關閉並重新開啟草稿。',
                           f'The draft is now at v{current.version}. Close and reopen the draft.') if draft else L(
                           f'更表已更新至 v{current.version}。', f'The roster is now at v{current.version}.')
                if not draft and reload_publication is not None and not owner.navigation_locked():
                    latest.set_visibility(True)
                elif not draft:
                    reason += L('請關閉並重新載入更表。', ' Close and reload the roster.')
            else:
                return
            source_state.set_text(L('原選版本', 'Selected version'))
            session.invalidate_source()
            dialog.classes(add='sy-export-stale')
            preview_area.clear()
            preview_area.set_visibility(False)
            for control in (button, preview_button, zoom_button):
                control.set_visibility(False)
            prefix = (L('未能預覽此版本。', 'Could not preview this version. ') if preview
                      else L('未能下載此版本。', 'Could not download this version. '))
            message(prefix + reason, error=True)

        async def view_latest():
            if alive() and reload_publication is not None and not owner.navigation_locked():
                # Reloading removes the original launch slot. Release its session
                # now, even if the browser's close event arrives after the redraw.
                with owner.client:
                    dialog.run_method('close')
                    dispose()
                    await reload_publication()
                    if owner.alive():
                        ui.run_javascript("if (document.activeElement === document.body) "
                                          "document.querySelector('[data-testid=head-registration-export]')?.focus()")

        status.on('download-unavailable', lambda event: check_source(event.args['detail']), ['detail'])

        def changed():
            if not alive() or session.phase == 'stale':return
            session.invalidate_options()
            workbook = choices['format'] == 'xlsx'
            if workbook and choices['style'] not in profiles:
                choices['style'] = catalog.default_id
                ui.run_javascript('document.getElementById("head-export-style").value=' + json.dumps(catalog.default_id))
            ui.run_javascript('document.querySelectorAll("#head-export-style option").forEach(o => o.disabled = '
                              + json.dumps(workbook) + ' && !' + json.dumps(list(profiles)) + '.includes(o.value))')
            selected = profiles.get(choices['style'])
            visible_dates = dates
            page_values = []
            if selected or not weekly:
                from nicegui_app.services.weekly_output import profile_date_limit
                visible_dates = [day.duty_date.isoformat() for day in initial.presentation.days
                    if selected is None or day.duty_date.weekday() in selected.profile.visible_weekdays]
                count = profile_date_limit(selected.profile) if selected else int(choices['limit'])
                page_values = [(str(i // count + 1), f'{i // count + 1} · ' + date_selection_text(visible_dates[i:i + count]).replace('\n', ' · '))
                               for i in range(0, len(visible_dates), count)]
                if choices['page'] not in dict(page_values):choices['page'] = '1'
                ui.run_javascript('document.getElementById("head-export-page").replaceChildren(...'
                    + json.dumps(page_values) + '.map(([key,label]) => new Option(label,key,false,key==='
                    + json.dumps(choices['page']) + ')))')
            preview_area.clear()
            preview_area.set_visibility(False)
            button.set_visibility(True)
            zoom_button.set_visibility(False)
            language_control.set_visibility(False)
            workbook_note.set_visibility(workbook)
            fixed_note.set_visibility(not workbook and choices['style'] == 'fixed')
            palette.set_visibility(not workbook and choices['style'] == 'custom')
            pdf_note.set_visibility(choices['format'] == 'pdf' and len(visible_dates) < len(dates))
            pdf_note.set_text(L(f'此版式只匯出 {len(dates)} 日中的 {len(visible_dates)} 日。',
                                f'This layout includes only {len(visible_dates)} of {len(dates)} days.'))
            for control in (variant, page_control, limit_control):
                if control is not None:
                    control.set_visibility(choices['format'] in ('png','jpg'))
            page_control.set_visibility(choices['format'] in ('png','jpg') and len(page_values) > 1)
            if limit_control is not None:
                limit_control.set_visibility(choices['format'] in ('png','jpg') and selected is None)
            status.run_method('setAttribute','data-export-generation',str(session.generation))
            message('')
        async def download(event, *, preview=False):
            if not alive() or state['busy'] or session.phase == 'stale':return
            packet = event.args if isinstance(event.args, dict) else {}
            selected = packet.get('options')
            revision = packet.get('revision')
            if (not isinstance(selected, dict) or selected.keys() != option_values.keys()
                    or any(not isinstance(value, str) or value not in option_values[name]
                           for name, value in selected.items())
                    or not isinstance(revision, str) or not 1 <= len(revision) <= 16
                    or not revision.isascii() or not revision.isdecimal()):
                message(L('未能讀取匯出選項，請重新選擇後下載。',
                          'Could not read the export options. Select them again before downloading.'))
                return
            state['busy']=True;button.disable();preview_button.disable()
            request=session.begin()
            output_format=selected['format']
            image = output_format in ('png', 'jpg')
            selected_profile = profiles.get(selected['style'])
            if output_format == 'xlsx' and selected_profile is None:
                selected_profile = profiles[catalog.default_id]
            style_choice = 'saved' if selected_profile else selected['style']
            selected_theme = style_choice if style_choice in theme_styles else None
            status.run_method('setAttribute','data-export-generation',str(session.generation))
            message(L('正在準備預覽…','Preparing preview…') if preview else L('正在準備檔案…','Preparing file…'))
            try:
                colors = roster_theme_appearance(selected_theme) if selected_theme else None
                if selected_theme:
                    style_choice = 'custom'
                elif style_choice == 'custom':
                    selected_palette = AppearanceInput()
                    selected_palette.accept(packet.get('appearance'))
                    if selected_palette.error:
                        session.fail(request)
                        message(L('請先調整配色對比。', 'Adjust the color contrast before downloading.'))
                        return
                    colors = selected_palette.value
                options = HeadRosterExportOptions(output_format,
                    variant=selected.get('variant', 'whatsapp') if image else 'whatsapp',
                    language=selected['language'],
                    page=int(selected['page']) if image and (selected_profile or not weekly) else 1,
                    limit=31 if selected_profile else int(selected['limit']) if image and not weekly else 10,
                    style=style_choice, appearance=colors,
                    profile=selected_profile.profile if selected_profile else None,
                    profile_version=selected_profile.version if selected_profile else None)
                section, pages = options.section(initial)
                start, end = section.days[0].duty_date, section.days[-1].duty_date
                pagination = f'{options.page}/{pages} · ' if image and pages > 1 else ''
                layout = L('固定校方版式', 'Fixed school layout')
                if selected_profile:
                    layout = profile_labels[selected_profile.profile.profile_id]
                elif selected_theme:
                    layout = theme_styles[selected_theme]
                elif options.appearance:
                    layout = {
                        'classic': L('經典彩色', 'Classic color'), 'minimal': L('簡約留白', 'Minimal'),
                        'banded': L('分組間色', 'Banded'), 'excel_v5': L('Excel v5 參考款式', 'Excel v5 reference'),
                    }[options.appearance.layout]
                if image and weekly:
                    layout += ' · ' + option_values['variant'][options.variant]
                output_language = options.profile.language if options.profile else options.language
                summary = f'v{version} · {formats[output_format]} · {output_language.upper()} · {layout} · {pagination}{date_range_text(start, end)}'
                document=await run.io_bound(lambda:portal.head_export_document(identity,expected_version=version))
                if not alive() or not session.accepts(request):return
                if preview:
                    if output_format == 'pdf':
                        from nicegui_app.ui.service_reports import ReportPdfPreview
                        prepared = await run.io_bound(lambda: prepare(document, options))
                        if not alive() or not session.accepts(request):return
                        ticket = await run.io_bound(lambda: portal.head_issue_export(document, prepared))
                        if not alive() or not session.complete(request, document):return
                        preview_area.clear()
                        with preview_area:
                            pdf = ReportPdfPreview('/api/generated-download/' + ticket.token, prepared.file[0],
                                page_label=L('當值表 PDF 頁面', 'Duty roster PDF page')).classes('w-full')
                            pdf.on('unavailable', lambda: check_source(str(request.generation), preview=True))
                        preview_area.set_visibility(True)
                        zoom_button.set_visibility(True)
                        button.set_visibility(False)
                        message(layout + ' · PDF ' + L('預覽', 'preview'))
                        return
                    if options.profile is not None:
                        from nicegui_app.services.weekly_output import preview_roster_svg, normalize_roster, profile_date_limit
                        def profile_preview():
                            if image:
                                return preview_roster_svg(document, options.profile, page=options.page, limit=options.limit, variant=options.variant)
                            days = normalize_roster(document.presentation, options.profile).dates
                            count = profile_date_limit(options.profile, options.limit)
                            pages = (len(days) + count - 1) // count
                            return ''.join((f'<p>{i} / {pages}</p>' if pages > 1 else '')
                                + preview_roster_svg(document, options.profile, page=i, limit=options.limit) for i in range(1, pages + 1))
                        markup = await run.io_bound(profile_preview)
                    else:
                        from base64 import b64encode
                        from nicegui_app.services.head_roster_exports import render
                        image_file = await run.io_bound(lambda: render(document, format='png',
                            variant=options.variant, language=options.language, page=options.page,
                            limit=options.limit, style=options.style, appearance=options.appearance))
                        markup = '<img alt="' + escape(L('當值表預覽', 'Roster preview')) + '" style="max-width:100%" src="data:image/png;base64,' + b64encode(image_file[2]).decode() + '">'
                    if not alive() or not session.complete(request, document):return
                    preview_area.clear()
                    with preview_area:
                        ui.html(markup, sanitize=False).classes('w-full').style('min-width:0')
                    preview_area.set_visibility(True)
                    zoom_button.set_visibility(True)
                    message(layout + ' · ' + L('預覽', 'Preview'))
                    return
                prepared = await run.io_bound(lambda: prepare(document, options))
                if not alive() or not session.accepts(request):return
                ticket=await run.io_bound(lambda:portal.head_issue_export(document,prepared))
                file = prepared.file
                if not alive() or not session.complete(request,document):return
                target=DownloadFailureTarget(status.html_id, str(session.generation), revision)
                ui.run_javascript(single_use_download_script('/api/generated-download/'+ticket.token,file[0],
                    L('下載未完成。請再按「下載此版本」取得新連結。',
                      'Download did not finish. Select “Download this version” for a new link.'),
                    expected_media_type=file[1],failure_target=target))
                message(summary + ' · ' + L('檔案已準備，請查看下載。','File prepared. Check browser downloads.'))
            except PermissionError:
                dialog.run_method('close');owner.deny()
            except (ValueError, WorkflowConflictError):
                if alive() and session.accepts(request):
                    session.fail(request)
                    message(L('未能預覽。請核對更表和輸出版式。', 'Could not preview. Check the roster and output style.')
                            if preview else L('未能下載此版本。請核對更表和輸出版式。',
                                              'Could not download this version. Check the roster and output style.'), error=True)
                    await check_source(str(request.generation), preview=preview)
            except Exception:
                if alive() and session.accepts(request):
                    session.fail(request)
                    message(L('未能預覽。請再試一次。', 'Could not preview. Try again.') if preview else
                            L('未能下載此版本。請再試一次。', 'Could not download this version. Try again.'), error=True)
            finally:
                state['busy']=False
                if alive():button.enable();preview_button.enable()
        read_options = """event => {
            const dialog = event.currentTarget.closest('dialog');
            const status = dialog?.querySelector('[data-testid="head-export-status"]');
            if (!status) return;
            const options = Object.fromEntries(Array.from(dialog.querySelectorAll('select[id^="head-export-"]'),
                element => [element.id.slice('head-export-'.length), element.value]));
            const palette = dialog.querySelector('[data-head-export-appearance]');
            let appearance = null;
            try {appearance = JSON.parse(palette?.dataset.exportAppearance || 'null');} catch (_) {}
            emit({options, appearance, revision:status.dataset.exportOptionsRevision || '0'});
        }"""
        async def show_preview(event):
            await download(event, preview=True)
        preview_button=ui.button(L('預覽款式','Preview style')).props('outline data-testid=head-export-preview')
        preview_button.move(actions,0)
        preview_button.on('click', show_preview, js_handler=read_options)
        button=ui.button(L('下載此版本','Download this version')).props('data-testid=head-export-download')
        button.move(actions,1)
        button.on('click', download, js_handler=read_options)
        latest=ui.button(L('查看最新更表', 'View latest roster'), on_click=view_latest).props(
            'no-caps data-testid=head-export-latest')
        latest.move(actions, 0)
        latest.set_visibility(False)
        ui.button(L('關閉','Close'),on_click=lambda:dialog.run_method('close')).props('flat data-testid=head-export-close').move(actions)
    def dispose():
        state['disposed']=True;session.close()
        if getattr(owner,'_head_export_request',None) is marker:owner._head_export_request=None
        if getattr(owner,'_head_export_cleanup',None) is dispose:owner._head_export_cleanup=None
        if not dialog.is_deleted:dialog.delete()
    dialog.on('close',dispose)
    _bind_export_cleanup(owner,dispose)
    dialog.run_method('showModal');changed()
