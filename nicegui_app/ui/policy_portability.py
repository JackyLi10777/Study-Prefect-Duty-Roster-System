"""Review portable settings, then stage them in the existing policy editor."""
from nicegui import ui
from roster_core.policy_portability import export_operational_policy, import_operational_policy, MAX_BYTES
from roster_policy.configurable import ConfigurationError
from nicegui_app.services.policy_form import policy_form_values
from nicegui_app.ui.components import dialog
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.page_shared import _OPERATION_FAILED


def open_policy_portability(workflow, base, *, run_action, stage):
    from nicegui_app.ui.policy_settings import L, FIELD_LABELS, field_value
    with dialog(title=L('匯入／匯出排表設定','Import / export roster settings'),
                description=L('包含崗位、地點、人數、開放星期與時段；人選及當值紀錄留在原網站。',
                              'Includes posts, locations, staffing, weekdays and hours. People and duty records stay in the original site.'),
                presentation='sheet',test_id='policy-profile-dialog') as modal:
        async def download():
            current=await run_action(lambda:workflow.policy_current(base.year_start))
            if current is _OPERATION_FAILED or modal.is_deleted:return
            ui.download.content(export_operational_policy(current.policy).encode('utf8'),
                f'service-weave-settings-{current.year_start}-v{current.revision}.json',media_type='application/json')
        ui.button(L('下載已儲存設定','Download saved settings'),icon='download',on_click=download).props('outline data-testid=policy-profile-download')
        ui.separator()
        feedback=ui.label().props('role=status aria-live=polite data-testid=policy-profile-status')
        preview=ui.column().classes('w-full').style('min-width:0').props('data-testid=policy-profile-preview')
        pending={'policy':None}
        async def uploaded(event):
            pending['policy']=None;apply.disable();preview.clear()
            try:
                data=await event.file.read()
                policy=import_operational_policy(data.decode('utf-8-sig'),base.policy)
            except (UnicodeError,ConfigurationError):
                feedback.set_text(L('未能匯入。請使用支援的設定檔，並核對人數、時段是否與本學年固定人選相容。',
                    'Could not import. Use a supported profile and check staffing and hours against this year’s fixed assignments.'))
                return
            if modal.is_deleted:return
            before,after=policy_form_values(base.policy),policy_form_values(policy)
            rows=[]
            previous_locations = {location.id: location for location in base.policy.locations}
            def location_text(location):
                return location.name + (L(' · 已封存', ' · Archived') if location.archived else '')
            for location in policy.locations:
                previous_location = previous_locations.get(location.id)
                if previous_location != location:
                    rows.append({'post': L('地點清單', 'Location directory'), 'field': L('地點', 'Location'),
                                 'before': location_text(previous_location) if previous_location else L('新增', 'New'),
                                 'after': location_text(location)})
            for post in policy.businesses:
                key=post.business.value
                previous = before.get(key, {})
                for field,value in after[key].items():
                    if value != previous.get(field):
                        rows.append({'post':business_label(post.business, post.display_name, post.display_name_zh),'field':L(*FIELD_LABELS[field]),
                                     'before':field_value(field,previous[field]) if field in previous else L('新增','New'),'after':field_value(field,value)})
            if not rows:
                feedback.set_text(L('設定與本學年相同，毋須更改。','These settings match this year; no changes are needed.'))
                return
            with preview:
                columns=[{'name':key,'field':key,'label':L(*label),'align':'left'} for key,label in (
                    ('post',('崗位','Post')),('field',('設定','Setting')),('before',('目前','Current')),('after',('匯入後','Imported')))]
                ui.table(columns=columns,rows=[dict(row,id=index) for index,row in enumerate(rows)],row_key='id').classes('w-full sy-settings-diff').props('flat dense hide-bottom wrap-cells')
            pending['policy']=policy;apply.enable()
            feedback.set_text(L(f'{len(rows)} 項設定有變更。人選保留；載入後仍須儲存。',
                               f'{len(rows)} settings differ. People are retained; save after loading.'))
        ui.upload(label=L('選擇設定檔（JSON，最多 100 KB）','Choose settings file (JSON, up to 100 KB)'),
            auto_upload=True,max_file_size=MAX_BYTES,max_files=1,on_upload=uploaded,
            on_rejected=lambda:feedback.set_text(L('請選擇一份不超過 100 KB 的 JSON 檔案。','Choose one JSON file no larger than 100 KB.'))
            ).props('accept=.json data-testid=policy-profile-upload').classes('w-full')
        def apply_preview():
            if pending['policy'] is not None and stage(pending['policy']):modal.close()
        with ui.row().classes('w-full gap-2'):
            apply=ui.button(L('載入編輯頁','Load into editor'),on_click=apply_preview).props('data-testid=policy-profile-apply')
            apply.disable()
            ui.button(L('取消','Cancel'),on_click=modal.close).props('flat')
    modal.on('hide',modal.delete)
    modal.open()
