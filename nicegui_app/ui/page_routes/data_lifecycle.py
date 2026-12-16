"""Current-SA preview/holds/disposal through the existing captured-command UI."""
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
from nicegui import ui,run
from nicegui_app.data_lifecycle_contract import canonical,decode,digest
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.date_display import history_time_text
from nicegui_app.ui.member_surface import surface,L
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_live import MemberLive
from roster_core.command_backup_policy import receipt_backup_valid


def receipt_matches(result,attempt):
    if (type(result) is not dict or result.get('commandId')!=attempt['kwargs']['command_id']
            or type(result.get('replayed')) is not bool or not receipt_backup_valid(result)):
        return False
    expected = attempt['expected']
    if expected['kind']=='policy':
        return result.get('policyRevision')==expected['revision']+1 and result.get('policyDigest')==expected['digest']
    if expected['kind']=='hold':
        return result.get('holdId')==expected['holdId'] and result.get('holdVersion')==expected['version']+1 and result.get('active') is expected['active']
    return (result.get('collectionId')==expected['collectionId'] and result.get('personId')==expected['personId']
        and result.get('responseRevision')==expected['revision'] and result.get('primaryContentDisposition')=='LOGICALLY_ERASED'
        and result.get('allCopiesPurged') is False and type(result.get('disposalDigest')) is str)


def mutation(protected,prefix):
    status = ui.label().props(f'role=status aria-live=polite tabindex=-1 data-testid={prefix}-status')
    return MemberMutation(protected,status,test_id=prefix,validator=receipt_matches,concise=True,
        describe=lambda _:L('已儲存。請重新載入查看最新紀錄。','Operation committed. Reload to see the latest records.'))


@ui.page('/members/security/data-lifecycle')
async def lifecycle_page(page:int=1):
    with surface(L('資料保留及問卷原文處置','Data retention and questionnaire-content disposal')) as protected:
        service = get_member_portal().data_lifecycle()
        # The domain revision remains a bare digest. MemberLive owns a mapping
        # protocol, so adapt it here without changing the service contract.
        def live_revision():
            return {'readVersion': service.revision()}
        try:
            policy = await run.io_bound(service.policy)
            governance = await run.io_bound(service.governance)
            cohorts = await run.io_bound(lambda:service.cohorts(page=page))
            version = await run.io_bound(live_revision)
        except PermissionError:
            ui.label(L('只有現任 Head 可使用此功能。','Only a current Head can use this feature.')).props('role=alert')
            return
        except Exception:
            ui.label(L('資料證據未能核對，處置維持保留。','Data evidence could not be verified; disposal remains on hold.')).props('role=alert')
            return
        if protected.is_deleted:
            return
        ui.label(L('資料保留及問卷原文處置','Data retention and questionnaire-content disposal')).classes('text-2xl font-semibold').props('role=heading aria-level=1')
        if not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L('系統管理','System administration'),'/members/security/manage').classes('min-h-11')
        ui.label(L('問卷原文保留三個學年。學年結束日期尚未核准，或副本未核對清楚時，須繼續保留。',
            'Questionnaire responses are kept for three school years. Disposal stays on hold until the year-end date is approved and all copies are accounted for.'))
        ui.label(L('移除原文後，隊籍、已生效的可當值日及必要紀錄仍會保留。備份、日誌、支援檔案及儲存裝置上的殘留資料不會一併清除。',
            'Removing the original leaves memberships, current availability and required records in place. It does not erase backups, logs, support files or remaining copies on storage devices.'))
        ui.button(L('重新載入紀錄','Reload records'),on_click=ui.navigate.reload).props('outline')
        with ui.expansion(L('資料保留政策','Versioned category policy')).classes('w-full'):
            editor = ui.textarea(L('核准政策 JSON','Approved policy JSON'),value=canonical(policy['policy']) if policy['policy'] else '').classes('w-full')
            confirm = ui.checkbox(L('我已核對分類、用途及每學年實際截止設定','I reviewed categories, context and each exact academic-year endpoint'))
            owner = mutation(protected,'lifecycle-policy')
            async def save():
                if owner.blocked() or not confirm.value:
                    return
                try:
                    document = decode(editor.value)
                except (ValueError,TypeError):
                    owner.note(L('政策 JSON 無效。','Invalid policy JSON.'))
                    return
                await owner.submit(service.save_policy,[deepcopy(document)],dict(expected_revision=policy['policyRevision'],
                    confirmed=True,command_id='lifecycle-policy:'+uuid4().hex),
                    expected={'kind':'policy','revision':policy['policyRevision'],'digest':digest(document)},result_path=None)
            ui.button(L('保存核准政策','Save approved policy'),on_click=save).classes('min-h-11')
        if policy['policy'] is not None:
            for row in governance['holds']:
                if not row['active']:
                    continue
                with ui.column().classes('w-full border-b py-2'):
                    ui.label(L('保留令：','Hold: ')+row['reason'])
                    release_confirm = ui.checkbox(L('我已核對此保留令的解除依據','I reviewed the basis for releasing this exact hold'))
                    release_reason = ui.input(L('解除此保留令的依據','Basis for releasing this hold')).classes('w-full')
                    release_owner = mutation(protected,'lifecycle-release-'+row['holdId'][:8])
                    async def release(item=deepcopy(row),control=release_confirm,reason=release_reason,owner=release_owner):
                        if not control.value or not reason.value or owner.blocked():
                            return
                        await owner.submit(service.change_hold,[item['holdId']],dict(active=False,expected_version=item['version'],
                            policy_revision=policy['policyRevision'],collection_id=item['collectionId'],person_id=item['personId'],
                            reason=reason.value,confirmed=True,command_id='lifecycle-release:'+uuid4().hex),
                            expected={'kind':'hold','holdId':item['holdId'],'version':item['version'],'active':False},result_path=None)
                    ui.button(L('解除此保留令','Release this hold'),on_click=release).classes('min-h-11')
            if not cohorts['items']:
                ui.label(L('暫時沒有問卷回覆。','No questionnaire responses yet.'))
            reviewing = set()
            for item in cohorts['items']:
                with ui.column().classes('w-full border-b py-3 gap-2'):
                    with ui.row().classes('w-full items-center justify-between gap-2') as summary:
                        revision = item['responseRevision']
                        ui.label(item['currentPersonName'] + L(f' · 第 {revision} 次回覆', f' · Response {revision}'))
                    detail = ui.column().classes('w-full')
                    async def review(selected=deepcopy(item),body=detail):
                        key = selected['collectionId'], selected['personId']
                        if body.is_deleted or key in reviewing:
                            return
                        body.clear()
                        reviewing.add(key)
                        try:
                            data = await run.io_bound(lambda: service.preview(*key, policy_revision=policy['policyRevision']))
                            latest = data['responseRevision']
                            if 'cohort_review_bound_exceeded' in data['blockers']:
                                # A bounded preview reads only the first 101 revisions.
                                # The list reports the actual maximum for this person and questionnaire.
                                current = await run.io_bound(lambda: service.cohorts(page=cohorts['page']))
                                latest = next((row['responseRevision'] for row in current['items']
                                               if (row['collectionId'], row['personId']) == key), None)
                        except PermissionError:
                            denied()
                            return
                        except Exception:
                            with body:
                                ui.label(L('目前權限、政策或資料未能核對；維持保留。','Current authority, policy or data could not be verified; held.'))
                            return
                        finally:
                            reviewing.discard(key)
                        if body.is_deleted:
                            return
                        with body:
                            if latest != selected['responseRevision']:
                                ui.label(L('清單或回覆已更新。請重新載入紀錄再核對。',
                                    'The list or response has changed. Reload the records before reviewing it.')).props('role=alert')
                                ui.button(L('重新載入紀錄','Reload records'),on_click=ui.navigate.reload).props('outline')
                                return
                            year = data['collectionYear']
                            ui.label(L(f'{year}/{year+1} 學年', f'{year}/{year+1} school year')).classes('font-semibold')
                            if data['dueAt']:
                                ui.label(L('保留期屆滿時間 · ','Retention ends · ') + history_time_text(data['dueAt'], seconds=True))
                            if data['blockers']:
                                labels = {
                                    'approved_academic_year_end_missing':L('學年結束日期尚未核准','The school year end date has not been approved'),
                                    'three_academic_years_not_due':L('三個學年的保留期尚未屆滿','The three-year retention period is still in effect'),
                                    'collection_still_open':L('問卷尚未標示為已停止收集','The questionnaire has not been closed'),
                                    'current_retention_hold':L('保留令仍然有效','A retention hold is in effect'),
                                    'owner_inventory_not_configured':L('尚未設定資料及副本清單','The records and copies have not been listed'),
                                    'production_copy_owner_catalog_required':L('副本清單及負責人尚待核准','The list of copies and their owners needs approval'),
                                    'external_category_retention_hold':L('備份、日誌、支援檔案或操作副本仍須保留','Backups, logs, support files or action records must be kept'),
                                    'owner_inventory_unavailable_or_incomplete':L('未能核對所有副本及來源','Some copies or sources could not be verified'),
                                    'active_file_log_owner':L('系統仍在寫入日誌檔案','Log files are still being written'),
                                    'browser_capture_owner_active':L('其他瀏覽器分頁可能仍有問卷原文','Another browser tab may still contain the response'),
                                    'unresolved_application':L('有回覆版本尚未記錄處理結果','A response version has no recorded decision'),
                                    'cohort_review_bound_exceeded':L('回覆版本過多，未能一次核對','There are too many response versions to review together'),
                                    'unknown_captured_response_copy':L('有申請未能對應問卷回覆','An application could not be matched to a response'),
                                    'already_logically_erased':L('原文已從系統移除','The original response has already been removed'),
                                }
                                with ui.column().classes('w-full gap-1'):
                                    ui.label(L('暫時不能移除原文','Why the original cannot be removed')).classes('font-medium')
                                    with ui.element('ul').classes('list-disc pl-5'):
                                        for blocker in data['blockers']:
                                            with ui.element('li'):
                                                ui.label(labels.get(blocker,L('須核對資料或副本來源','Check the records or sources of copies')))
                            reason = ui.input(L('保留令依據','Hold basis')).classes('w-full')
                            hold_owner = mutation(protected,'lifecycle-hold-'+selected['personId'][:8])
                            async def add_hold():
                                if not reason.value or hold_owner.blocked():
                                    return
                                identity = digest({'nonce':uuid4().hex,'collection':selected['collectionId'],'person':selected['personId']})
                                await hold_owner.submit(service.change_hold,[identity],dict(active=True,expected_version=0,
                                    policy_revision=policy['policyRevision'],collection_id=selected['collectionId'],person_id=selected['personId'],
                                    reason=reason.value,confirmed=True,command_id='lifecycle-hold:'+uuid4().hex),
                                    expected={'kind':'hold','holdId':identity,'version':0,'active':True},result_path=None)
                            ui.button(L('新增此回覆的保留令','Place a hold on this response'),on_click=add_hold).props('outline')
                            if not data['canDispose']:
                                return
                            confirm = ui.checkbox(L('我確認只移除此問卷原文，其他紀錄及副本會另行保留。',
                                'I understand that only this response will be removed. Separate records and copies will remain.'))
                            dispose_owner = mutation(protected,'lifecycle-dispose-'+selected['personId'][:8])
                            async def dispose():
                                if not confirm.value or dispose_owner.blocked():
                                    return
                                await dispose_owner.submit(service.dispose,[selected['collectionId'],selected['personId']],
                                    dict(expected_response_revision=data['responseRevision'],policy_revision=policy['policyRevision'],
                                        preview_fingerprint=data['previewFingerprint'],confirmed=True,command_id='lifecycle-dispose:'+uuid4().hex),
                                    expected={'kind':'dispose','collectionId':selected['collectionId'],'personId':selected['personId'],
                                        'revision':data['responseRevision']},result_path=None)
                            ui.button(L('確認移除原文','Confirm primary logical-content disposal'),on_click=dispose).bind_enabled_from(confirm, 'value')
                    with summary:
                        ui.button(L('核對到期日、保留令及副本','Review due date, holds and copies'),on_click=review).props('outline')
        if governance['disposals']:
            ui.label(L('最近移除的問卷原文','Recently removed responses')).classes('font-semibold')
            times = Counter(history_time_text(row['createdAt'], seconds=True) for row in governance['disposals'])
            for when, count in times.items():
                ui.label(when + L(f' · {count} 項', ' · 1 response' if count == 1 else f' · {count} responses'))
        if cohorts['page']>1:
            ui.link(L('上一頁','Previous'),f"/members/security/data-lifecycle?page={cohorts['page']-1}")
        if cohorts['page']<cohorts['pages']:
            ui.link(L('下一頁','Next'),f"/members/security/data-lifecycle?page={cohorts['page']+1}")
        status = ui.label().props('role=status aria-live=polite')
        def denied():
            if not protected.is_deleted:
                protected.clear()
                with protected:
                    ui.label(L('權限已失效；受保護資料已移除。','Access expired; protected data removed.')).props('role=alert')
        async def changed(_revision):
            ui.navigate.reload()
        MemberLive(SimpleNamespace(home_revision=live_revision),version,home=False,on_denied=denied,
            on_change=changed,
            on_stale=lambda:status.set_text(L('未能重新核對；確認前請重新載入。','Recheck unavailable; reload before confirming.')))
