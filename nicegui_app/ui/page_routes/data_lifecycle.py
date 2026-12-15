"""Current-SA preview/holds/disposal through the existing captured-command UI."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
from nicegui import ui,run
from nicegui_app.data_lifecycle_contract import canonical,decode,digest
from nicegui_app.runtime import get_member_portal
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
        describe=lambda _:L('操作已提交；請重新載入核對持久結果。','Operation committed; reload to review persisted state.'))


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
        ui.label(L('問卷保留三個學年。每個學年的結束日期須經確認。隊籍、已生效的可當值日及必要的操作紀錄會另行保留。',
            'Questionnaires retain three academic years; each exact year endpoint needs approved configuration. Membership, effective availability and minimum command proof are retained separately.'))
        ui.label(L('本功能不刪除外部備份、日誌或支援檔。副本、來源不明或目錄核對不完整時維持 HOLD；原文邏輯處置不代表所有副本或儲存殘留已清除。',
            'This feature does not delete external backup, log or support files. Copies, unknown owners and incomplete inventory stay on HOLD. Logical content disposal does not mean all copies or storage remnants were purged.'))
        ui.button(L('重新載入持久紀錄','Reload persisted records'),on_click=ui.navigate.reload).props('outline')
        with ui.expansion(L('版本化分類政策','Versioned category policy')).classes('w-full'):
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
            for item in cohorts['items']:
                with ui.column().classes('w-full border-b py-3'):
                    ui.label(f"{item['currentPersonName']} · {item['collectionId']} · v{item['responseRevision']}")
                    detail = ui.column().classes('w-full')
                    async def review(selected=deepcopy(item),body=detail):
                        body.clear()
                        try:
                            data = await run.io_bound(lambda:service.preview(selected['collectionId'],selected['personId'],policy_revision=policy['policyRevision']))
                        except PermissionError:
                            denied()
                            return
                        except Exception:
                            with body:
                                ui.label(L('目前權限、政策或資料未能核對；維持保留。','Current authority, policy or data could not be verified; held.'))
                            return
                        if body.is_deleted:
                            return
                        with body:
                            ui.label(L('到期界線：','Due boundary: ')+str(data['dueAt']))
                            for blocker in data['blockers']:
                                labels = {
                                    'approved_academic_year_end_missing':L('尚欠該學年的核准結束時間','Approved endpoint for this academic year is missing'),
                                    'three_academic_years_not_due':L('尚未到三個學年的保留期限','Three-academic-year retention has not ended'),
                                    'collection_still_open':L('問卷仍然開放','Questionnaire remains open'),
                                    'current_retention_hold':L('目前有有效保留令','A current retention hold applies'),
                                    'owner_inventory_not_configured':L('尚未配置受控資料目錄及副本核對','Owned data and copy inventory is not configured'),
                                    'production_copy_owner_catalog_required':L('正式環境仍須核准完整的副本擁有者核對','Production still needs a qualified copy-owner catalog'),
                                    'external_category_retention_hold':L('備份、日誌、支援或 captured intent 副本仍須保留','Backup, log, support or captured-intent copies remain retained'),
                                    'owner_inventory_unavailable_or_incomplete':L('目錄身份或副本清單未能完整核對','Directory identity or copy inventory could not be fully verified'),
                                    'active_file_log_owner':L('檔案日誌仍在運作，副本來源尚未關閉','A file-log writer remains active and has not been quiesced'),
                                    'browser_capture_owner_active':L('仍有其他瀏覽器頁面可能持有問卷原文','Another browser page may retain questionnaire content'),
                                    'unresolved_application':L('尚有待處理的可當值日申請','An availability application remains unresolved'),
                                    'already_logically_erased':L('這組問卷原文已完成邏輯處置','This content cohort was already logically disposed'),
                                }
                                ui.label(L('維持保留：','Held: ')+labels.get(blocker,L('需要核對資料或副本來源','Data or copy ownership needs review')))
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
                            ui.button(L('新增此回覆的保留令','Hold this response cohort'),on_click=add_hold)
                            confirm = ui.checkbox(L('我確認只處置此處原文，並知悉另行保留的證據及副本限制',
                                'I confirm primary-content disposal and understand retained-proof and copy limits'))
                            dispose_owner = mutation(protected,'lifecycle-dispose-'+selected['personId'][:8])
                            async def dispose():
                                if not confirm.value or dispose_owner.blocked():
                                    return
                                await dispose_owner.submit(service.dispose,[selected['collectionId'],selected['personId']],
                                    dict(expected_response_revision=data['responseRevision'],policy_revision=policy['policyRevision'],
                                        preview_fingerprint=data['previewFingerprint'],confirmed=True,command_id='lifecycle-dispose:'+uuid4().hex),
                                    expected={'kind':'dispose','collectionId':selected['collectionId'],'personId':selected['personId'],
                                        'revision':data['responseRevision']},result_path=None)
                            button = ui.button(L('確認原文邏輯處置','Confirm primary logical-content disposal'),on_click=dispose)
                            button.set_enabled(data['canDispose'])
                    ui.button(L('核對到期、保留令及副本','Review due date, holds and copies'),on_click=review)
        for row in governance['disposals']:
            ui.label(L('原文邏輯處置紀錄：','Primary logical-content disposal record: ')+row['commandId'])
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
