"""Review portable settings, then stage them in the existing policy editor."""
from nicegui import ui

from roster_core.policy_portability import export_operational_policy, import_operational_policy, MAX_BYTES
from nicegui_app.ui.components import dialog, list_upload_button
from nicegui_app.ui.page_shared import _OPERATION_FAILED


def profile_import(modal, *, prefix, review, stage, invalid):
    from nicegui_app.ui.policy_settings import L

    pending = None
    selection = 0

    def reset(message):
        nonlocal pending, selection
        selection += 1
        pending = None
        apply.disable()
        preview.clear()
        feedback.set_text(message)

    def interrupted():
        reset(L('未能上載，請重新選擇設定檔。', 'Upload interrupted. Choose the settings file again.'))
        uploader.reset()

    async def uploaded(event):
        nonlocal pending
        token = selection
        try:
            document = (await event.file.read()).decode('utf-8-sig')
            policy, rows = await review(document)
        except (ValueError, TypeError, TimeoutError):
            if token == selection and not modal.is_deleted:
                feedback.set_text(invalid)
            return
        finally:
            if token == selection and not modal.is_deleted:
                uploader.reset()
        if token != selection or modal.is_deleted:
            return
        if not rows:
            feedback.set_text(L('設定相同，毋須更改。', 'No changes. The settings match.'))
            return
        with preview:
            columns = [dict(name=key, field=key, label=L(*label), align='left') for key, label in (
                ('setting', ('崗位及設定', 'Setting')),
                ('before', ('目前', 'Current')), ('after', ('匯入後', 'Imported')))]
            changes = [dict(id=i, setting=f"{row['post']} · {row['field']}",
                            before=row['before'], after=row['after']) for i, row in enumerate(rows)]
            ui.table(columns=columns, rows=changes, row_key='id').classes('w-full sy-settings-diff').props('flat dense hide-bottom wrap-cells')
        pending = policy
        apply.enable()
        feedback.set_text(event.file.name + ' · ' + L(f'{len(rows)} 項變更，尚未載入。', '1 change. Not loaded yet.' if len(rows) == 1
                            else f'{len(rows)} changes. Not loaded yet.'))

    async def apply_preview():
        if pending is None or not apply.enabled:
            return
        apply.disable()
        if await stage(pending):
            modal.close()
        elif not modal.is_deleted:
            reset(L('編輯頁已更新，請重新選擇設定檔。', 'The form changed. Choose the file again.'))

    choose = L('選擇 JSON 檔案（上限 100 KB）', 'Choose JSON (max 100 KB)')
    uploader = ui.upload(auto_upload=True, max_file_size=MAX_BYTES, max_files=1, on_upload=uploaded,
                         on_begin_upload=lambda: reset(L('正在核對設定…', 'Checking settings…')),
                         on_rejected=lambda: reset(L('請選擇一份不超過 100 KB 的 JSON 檔案。',
                                                     'Choose one JSON file up to 100 KB.'))
                         ).props(f'accept=.json data-testid={prefix}-upload').classes('w-full mt-2 mb-2')
    uploader.on('failed', interrupted, args=[])
    list_upload_button(uploader, choose=choose, cancel=L('取消上載', 'Cancel upload'), test_id=prefix+'-picker')
    feedback = ui.label().style('overflow-wrap:anywhere;max-width:100%').props(f'role=status aria-live=polite data-testid={prefix}-status')
    preview = ui.column().classes('w-full').style('min-width:0').props(f'data-testid={prefix}-preview')
    with ui.row().classes('w-full gap-2 mt-2'):
        apply = ui.button(L('載入編輯頁', 'Load into editor'), on_click=apply_preview).props(f'data-testid={prefix}-apply')
        apply.disable()
        ui.button(L('取消', 'Cancel'), on_click=modal.close).props('flat')
    return feedback


def open_policy_portability(workflow, base, *, run_action, stage):
    from nicegui_app.ui.policy_settings import L, post_setting_changes

    with dialog(title=L('匯入／匯出排表設定', 'Import / export roster settings'),
                description=L('保留本學年人選。載入設定後，按「儲存學年規則」才會生效。',
                              'Your team stays the same. Choose Save year rules to apply the changes.'),
                presentation='sheet', test_id='policy-profile-dialog') as modal:
        async def download():
            current = await run_action(lambda: workflow.policy_current(base.year_start))
            if current is _OPERATION_FAILED or modal.is_deleted:
                return
            ui.download.content(export_operational_policy(current.policy).encode('utf8'),
                                f'service-weave-settings-{current.year_start}-v{current.revision}.json',
                                media_type='application/json')

        async def review(document):
            policy = import_operational_policy(document, base.policy)
            rows = []
            previous = {location.id: location for location in base.policy.locations}

            def location_text(location):
                return location.name + (L(' · 已封存', ' · Archived') if location.archived else '')

            for location in policy.locations:
                old = previous.get(location.id)
                if old != location:
                    rows.append(dict(post=L('地點清單', 'Location directory'), field=L('地點', 'Location'),
                                     before=location_text(old) if old else L('新增', 'New'), after=location_text(location)))
            for post, changes in post_setting_changes(base.policy, policy):
                rows.extend(dict(post=post, field=field, before=before, after=after)
                            for field, before, after in changes)
            return policy, rows

        ui.button(L('下載已儲存設定', 'Download settings'), icon='download', on_click=download).classes('w-full').props(
            'outline no-caps data-testid=policy-profile-download')
        profile_import(modal, prefix='policy-profile', review=review, stage=stage,
                       invalid=L('未能匯入。請核對檔案格式、人數及時段是否與本學年固定人選相容。',
                                 'Check the file format, staffing and hours against this year’s fixed assignments.'))
        modal.on('hide', modal.delete)
    modal.open()
