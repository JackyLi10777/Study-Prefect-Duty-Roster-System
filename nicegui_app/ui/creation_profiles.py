"""Portable post settings staged in the existing CP/Custom creation form."""
from dataclasses import replace
import json
from nicegui import ui
from roster_core.policy_portability import (
    MAX_BYTES, decode_operational_policy, export_operational_policy, import_operational_policy,
)
from roster_policy.configurable import WeeklyPolicy
from nicegui_app.services.custom_form import custom_rule_defaults
from nicegui_app.services.policy_form import owner_rows
from nicegui_app.ui.business_labels import business_label
from nicegui_app.ui.components import dialog
from nicegui_app.ui.roster_ui_common import L


def creation_profile_values(policy):
    values = custom_rule_defaults(policy)
    values.pop('rule_assist_owners', None)
    for i, post in enumerate(policy.businesses, 1):
        values.update({f'room_{i}': post.room or '', f'capacity_{i}': str(post.capacity)})
    values.update(service_start=policy.businesses[0].times.service.start,
                  service_end=policy.businesses[0].times.service.end)
    return values


def _profile_target(baseline, snapshot):
    if not isinstance(baseline, WeeklyPolicy):
        return baseline
    from nicegui_app.services.policy_form import (
        ELIGIBILITY_FIELDS, eligibility_from_form, allocation_from_native, allocation_orders_from_form,
    )
    posts = []
    for index, post in enumerate(baseline.businesses, 1):
        fields = {key: json.loads(snapshot[f'rule_{key}_{index}']) for key in ELIGIBILITY_FIELDS
                  if f'rule_{key}_{index}' in snapshot}
        if fields:
            post = replace(post, eligibility=eligibility_from_form(fields))
        if snapshot.get(f'rule_training_required_{index}') == 'true':
            post = replace(post, training_required=True)
        if f'rule_allocation_orders_{index}' in snapshot:
            post = replace(post, allocation_orders=allocation_orders_from_form(
                json.loads(snapshot[f'rule_allocation_orders_{index}'])))
        if index == 1:
            post = replace(post, assist_owners=owner_rows(snapshot['rule_assist_owners']))
        posts.append(post)
    return replace(baseline, businesses=tuple(posts), allocation=allocation_from_native(snapshot, previous=baseline.allocation))


def setting_rows(before, policy):
    from nicegui_app.ui.policy_settings import FIELD_LABELS, field_value
    from nicegui_app.services.policy_form import allocation_native_values
    allocation_defaults = allocation_native_values(None)
    rows = []
    for key, value in creation_profile_values(policy).items():
        scoped_order = key.startswith('rule_allocation_orders_')
        if scoped_order:
            previous = before.get(key, '[]')
        elif key.startswith('rule_allocation_'):
            previous = before.get(key, allocation_defaults[key])
        elif key.startswith(('rule_eligibility_enabled_', 'rule_training_required_')):
            previous = before.get(key, 'false')
        elif key.startswith(('rule_eligible_roles_', 'rule_eligible_members_', 'rule_excluded_members_')):
            previous = before.get(key, '["study_prefect"]' if key.startswith('rule_eligible_roles_') else '[]')
        else:
            previous = before.get(key, '[]') if key == 'rule_display_order' else before.get(key, '') if key.startswith(('rule_name_zh_', 'rule_workload_weight_')) else before[key]
        if scoped_order or key.startswith('rule_seats_') or key == 'rule_allocation_priorities':
            same = json.loads(value) == json.loads(previous)
        else:
            same = value == previous
        if same:
            continue
        if key == 'rule_display_order':
            names = {post.business.value: business_label(post.business, post.display_name, post.display_name_zh) for post in policy.businesses}
            def order_label(encoded):
                ids = json.loads(encoded) or list(names)
                return ' → '.join(names[identity] for identity in ids)
            rows.append(dict(id=key, post=L('整份更表', 'Whole roster'), field=L('服務排列次序', 'Service display order'),
                             before=order_label(previous), after=order_label(value)))
            continue
        if key.startswith('rule_allocation_') and not scoped_order:
            post = L('普通服務分配方式', 'Ordinary service allocation')
            field = key.removeprefix('rule_')
            label = L(*FIELD_LABELS[field])
        elif key in {'service_start', 'service_end', 'rule_individual_hours'}:
            post = L('共同設定', 'Shared settings')
            label = L('分別設定崗位時段', 'Hours per post') if key.startswith('rule_') else L(*FIELD_LABELS[key])
            field = key
        else:
            parts = key.removeprefix('rule_').split('_')
            if parts[0] == 'day':
                index, day = int(parts[1]), int(parts[2])
                label = L('開放星期' + '一二三四五'[day], 'Open on ' + ('Monday','Tuesday','Wednesday','Thursday','Friday')[day])
                field = 'enabled'
            else:
                index = int(parts[-1]);field = '_'.join(parts[:-1])
                field = {'name': 'display_name', 'name_zh': 'display_name_zh', 'seats': 'seat_display'}.get(field, field)
                label = L('地點', 'Location') if field == 'room' else L(*FIELD_LABELS[field])
            business = policy.businesses[index-1]
            post = business_label(business.business, business.display_name, business.display_name_zh)
        def display(item):
            if item == '' and field == 'room':
                return L('未填', 'Not entered')
            if item in {'true', 'false'}:
                return L('是', 'Yes') if item == 'true' else L('否', 'No')
            return field_value(field, item)
        rows.append(dict(id=key, post=post, field=label, before=display(previous), after=display(value)))
    return rows


def open_creation_profiles(*, baseline, snapshot, read_policy, stage):
    with dialog(title=L('匯入／匯出崗位設定', 'Import / export post settings'),
                description=L('保留本頁日期、停開日及人員例外；載入後須重新核對。',
                              'Keep this form’s dates, closures and personal exceptions. Review again after loading.'),
                presentation='sheet', test_id='creation-profile-dialog') as modal:
        feedback = ui.label().props('role=status aria-live=polite data-testid=creation-profile-status')
        async def download():
            try:
                policy = await read_policy()
            except (ValueError, TypeError, TimeoutError):
                feedback.set_text(L('請先完成日期及崗位設定，勾選核對後再下載。',
                                    'Complete dates and post settings, then confirm your review before downloading.'))
                return
            if modal.is_deleted or policy is None:
                return
            mode = 'weekly' if isinstance(policy, WeeklyPolicy) else 'cp'
            ui.download.content(export_operational_policy(policy).encode('utf8'),
                                f'service-weave-{mode}-settings.json', media_type='application/json')
        ui.button(L('下載目前設定', 'Download current settings'), icon='download', on_click=download).props('outline data-testid=creation-profile-download')
        preview = ui.column().classes('w-full').style('min-width:0').props('data-testid=creation-profile-preview')
        pending = {'policy': None}
        async def uploaded(event):
            pending['policy'] = None;apply.disable();preview.clear()
            try:
                before = await snapshot()
                target = _profile_target(baseline, before)
                document = (await event.file.read()).decode('utf-8-sig')
                policy = (import_operational_policy(document, target) if target is not None
                          else decode_operational_policy(document, profile='cp'))
                rows = setting_rows(before, policy)
            except (UnicodeError, ValueError, TypeError, TimeoutError):
                feedback.set_text(L('未能匯入。請選擇相同規則的設定檔，並核對地點、人數、時段及固定人選。',
                                    'Use a profile for the same rules and check locations, staffing, hours and fixed assignees.'))
                return
            if modal.is_deleted:
                return
            if not rows:
                feedback.set_text(L('設定與本頁相同，毋須更改。', 'These settings match this form.'))
                return
            with preview:
                ui.table(columns=[dict(name=k, field=k, label=L(*label), align='left') for k,label in (
                    ('post',('崗位','Post')),('field',('設定','Setting')),('before',('目前','Current')),('after',('匯入後','Imported')))],
                    rows=rows, row_key='id').classes('w-full sy-settings-diff').props('flat dense hide-bottom wrap-cells')
            pending['policy'] = policy;apply.enable()
            feedback.set_text(L(f'{len(rows)} 項設定有變更。尚未載入。', f'{len(rows)} settings differ. Not loaded yet.'))
        ui.upload(label=L('選擇設定檔（JSON，最多 100 KB）', 'Choose settings file (JSON, up to 100 KB)'),
                  auto_upload=True, max_file_size=MAX_BYTES, max_files=1, on_upload=uploaded,
                  on_rejected=lambda:feedback.set_text(L('請選擇不超過 100 KB 的 JSON 檔案。', 'Choose a JSON file no larger than 100 KB.'))
                  ).classes('w-full').props('accept=.json data-testid=creation-profile-upload')
        async def apply_preview():
            if pending['policy'] is not None and await stage(pending['policy']):
                modal.close()
        with ui.row().classes('w-full gap-2'):
            apply = ui.button(L('載入編輯頁', 'Load into editor'), on_click=apply_preview).props('data-testid=creation-profile-apply')
            apply.disable()
            ui.button(L('取消', 'Cancel'), on_click=modal.close).props('flat')
    modal.on('hide', modal.delete)
    modal.open()
