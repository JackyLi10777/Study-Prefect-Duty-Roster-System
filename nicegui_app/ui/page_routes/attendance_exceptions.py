"""A bounded record-only surface; uses the existing captured-command UI owner."""
from roster_policy.configurable import parse_business_id
from nicegui_app.ui.date_display import date_range_text
from copy import deepcopy
from uuid import uuid4
from types import SimpleNamespace
from nicegui import run, ui
from nicegui_app.attendance_contract import canonical, decode, synthetic_policy
from nicegui_app.runtime import get_member_portal
from nicegui_app.ui.member_surface import surface, L
from nicegui_app.ui.member_mutation import MemberMutation
from nicegui_app.ui.member_live import MemberLive
from nicegui_app.ui.business_labels import business_label
from roster_policy.configurable import BusinessId
from roster_core.command_backup_policy import receipt_backup_valid


def receipt_matches(result, attempt):
    if (type(result) is not dict or result.get('commandId') != attempt['kwargs']['command_id']
            or type(result.get('replayed')) is not bool or not receipt_backup_valid(result)):
        return False
    expected = attempt['expected']
    if expected['kind'] == 'policy':
        return (type(result.get('policyRevision')) is int and result.get('policyRevision') == expected['version'] + 1
            and result.get('effect') == 'RECORD_ONLY')
    if expected['kind'] == 'grant':
        grant = result.get('attendanceGrant')
        return (type(grant) is dict and type(grant.get('version')) is int and type(grant.get('active')) is bool
            and grant == expected['after'])
    return (result.get('exceptionId') == expected['identity'] and type(result.get('version')) is int
        and result.get('version') == expected['version'] + 1
        and result.get('target') == expected['target'] and result.get('effect') == 'RECORD_ONLY'
        and result.get('status') in ('PENDING_REVIEW', 'RECORDED', 'REVIEWED', 'REJECTED'))


def mutation(protected, prefix):
    status = ui.label().props(f'role=status aria-live=polite tabindex=-1 data-testid={prefix}-status')
    return MemberMutation(protected, status, describe=lambda value: L('紀錄已保存，請重新載入核對。',
        'Record saved; reload to review.'), test_id=prefix, validator=receipt_matches, concise=True)


@ui.page('/members/attendance')
async def teacher_attendance(page: int = 1):
    await attendance_page(reviewer=False, page=page)


@ui.page('/members/security/attendance')
async def system_attendance(page: int = 1):
    await attendance_page(reviewer=True, page=page)


@ui.page('/members/attendance/history/{identity}')
async def teacher_attendance_history(identity: str):
    await attendance_history_page(identity, reviewer=False)


@ui.page('/members/security/attendance/history/{identity}')
async def system_attendance_history(identity: str):
    await attendance_history_page(identity, reviewer=True)


async def attendance_history_page(identity, *, reviewer):
    with surface(L('例外紀錄歷史', 'Exception record history'), home=True) as protected:
        service = get_member_portal().attendance_exceptions()
        status = ui.label().props('role=status aria-live=polite')
        def denied():
            if not protected.is_deleted:
                protected.clear()
                with protected:
                    ui.label(L('目前權限或已發布表不可用；歷史已移除。',
                        'Current access or publication is unavailable; history removed.')).props('role=alert')
        try:
            initial = await run.io_bound(lambda: service.revision(reviewer=reviewer))
            rows = await run.io_bound(lambda: service.audit_history(identity, reviewer=reviewer))
            latest = await run.io_bound(lambda: service.revision(reviewer=reviewer))
        except PermissionError:
            denied()
            return
        except Exception:
            status.set_text(L('未能核對歷史，請重新載入。', 'History could not be verified; reload.'))
            return
        if protected.is_deleted:
            return
        if latest['readVersion'] != initial['readVersion']:
            status.set_text(L('資料已變更；請重新載入核對歷史。', 'Data changed; reload to verify history.'))
            return
        ui.label(L('例外紀錄歷史', 'Exception record history')).classes('text-2xl font-semibold').props('role=heading aria-level=1')
        ui.link(L('返回目前紀錄', 'Back to current records'),
            '/members/security/attendance' if reviewer else '/members/attendance').classes('min-h-11')
        for row in rows:
            ui.label(f"v{row['version']} · {row['state']} · {row['status']}")
            ui.label(L('原已發布表版本：', 'Original publication version: ') + str(row['target']['publicationVersion']))
            ui.label(row['reason']).style('white-space:pre-wrap;overflow-wrap:anywhere')
            if row.get('reviewReason'):
                ui.label(row['reviewReason']).style('white-space:pre-wrap;overflow-wrap:anywhere')
        async def changed(_revision):
            ui.navigate.reload()
        MemberLive(SimpleNamespace(home_revision=lambda: service.revision(reviewer=reviewer)), initial,
            home=False, on_change=changed, on_denied=denied,
            on_stale=lambda: status.set_text(L('未能重新核對，請重新載入。', 'Could not recheck; reload.')))


async def attendance_page(*, reviewer, page=1):
    with surface(L('出席例外紀錄', 'Attendance exception records')) as protected:
        signals = {'stale': False, 'denied': False}
        owners = []
        ui.label(L('出席例外紀錄', 'Attendance exception records')).classes('text-2xl font-semibold').props('role=heading aria-level=1')
        ui.label(L('此功能只記錄政策列明的例外；不改更表、服務分鐘、公平帳或補當值結算。',
            'Records only policy-defined exceptions; duties, scheduled minutes, fairness and reciprocal settlement stay unchanged.'))
        if not reviewer or not getattr(protected, '_trial_navigation_enabled', False):
            ui.link(L('系統管理', 'System administration') if reviewer else
                L('返回已發布表', 'Back to published rosters'),
                '/members/security/manage' if reviewer else '/members/rosters').classes('min-h-11')
        service = get_member_portal().attendance_exceptions()
        if reviewer:
            try:
                policy_data = await run.io_bound(service.policy)
            except PermissionError:
                ui.label(L('需要目前有效的 System Administrator 權限。',
                    'Current System Administrator authority is required.')).props('role=alert')
                return
            except Exception:
                ui.label(L('未能核對政策；請稍後重新載入。', 'Policy could not be verified; reload later.')).props('role=alert')
                return
            if protected.is_deleted:
                return
            with ui.expansion(L('明示政策設定', 'Explicit policy configuration')).classes('w-full'):
                editor = ui.textarea(L('版本化政策 JSON', 'Versioned policy JSON'),
                    value=canonical(policy_data['policy']) if policy_data['policy'] else '').classes('w-full')
                ui.button(L('填入明示的本地合成例子', 'Fill explicit local synthetic example'),
                    on_click=lambda: editor.set_value(canonical(synthetic_policy()))).classes('min-h-11')
                ui.label(L('合成例子不是學校規則；Production 另需精確批准政策設定。',
                    'The synthetic example is not school policy. Production requires the exact approved policy configuration.'))
                confirmed = ui.checkbox(L('我已核對此明示政策及用途', 'I reviewed this explicit policy and context'))
                policy_owner = mutation(protected, 'attendance-policy')
                owners.append(policy_owner)
                async def save_policy():
                    if policy_owner.blocked() or signals['stale'] or signals['denied'] or not confirmed.value:
                        return
                    try:
                        document = decode(editor.value)
                    except (TypeError, ValueError):
                        policy_owner.note(L('政策 JSON 無效。', 'Invalid policy JSON.'))
                        return
                    await policy_owner.submit(service.save_policy, [deepcopy(document)], dict(
                        expected_revision=policy_data['policyRevision'], confirmed=True, command_id=str(uuid4())),
                        expected={'kind': 'policy', 'version': policy_data['policyRevision']}, result_path=None)
                ui.button(L('保存明示政策', 'Save explicit policy'), on_click=save_policy).classes('min-h-11')
            if policy_data['policy'] is None:
                return
            try:
                grants = await run.io_bound(service.grant_directory)
            except Exception:
                if not protected.is_deleted:
                    ui.label(L('無法核對獨立權限。', 'Separate capabilities could not be verified.')).props('role=alert')
                return
            if protected.is_deleted:
                return
            with ui.expansion(L('獨立出席例外權限', 'Separate attendance-exception capabilities')).classes('w-full'):
                for row in grants['items']:
                    owners.append(grant_form(service, protected, row, grants['policyRevision'], signals))
        try:
            data = await run.io_bound(lambda: service.choices(reviewer=reviewer, page=page))
        except PermissionError:
            if not protected.is_deleted:
                if not reviewer:
                    protected.clear()
                with protected:
                    ui.label(L('需要目前有效的閱表及獨立出席例外權限，並已配置明示政策。',
                        'Current reader access, a separate attendance capability and an explicit policy are required.')).props('role=alert')
            return
        except Exception:
            if not protected.is_deleted:
                ui.label(L('未能核對目前紀錄；請重新載入。', 'Current records could not be verified; reload.')).props('role=alert')
            return
        if protected.is_deleted:
            return
        if data['policy']['context'] == 'local_synthetic':
            ui.label(L('本地合成紀錄；不是實際學校出席證明。',
                'Local synthetic records; not evidence of actual school attendance.')).props('role=note')
        ui.label(L(f"政策版本 {data['policyRevision']}", f"Policy version {data['policyRevision']}"))
        ui.button(L('重新載入目前紀錄', 'Reload current records'), on_click=ui.navigate.reload).classes('min-h-11')
        stale_status = ui.label().props('role=status aria-live=polite')
        for item in data['items']:
            item_owner = exception_form(service, protected, item, data, reviewer=reviewer, signals=signals)
            if item_owner is not None:
                owners.append(item_owner)
        with ui.row():
            path = '/members/security/attendance' if reviewer else '/members/attendance'
            if data['page'] > 1:
                ui.link(L('上一頁', 'Previous'), path + '?page=' + str(data['page'] - 1)).classes('min-h-11')
            if data['page'] < data['pages']:
                ui.link(L('下一頁', 'Next'), path + '?page=' + str(data['page'] + 1)).classes('min-h-11')
        def stale():
            signals['stale'] = True
            if not protected.is_deleted and not signals['denied']:
                stale_status.set_text(L('目前資料或連線已變更；輸入保留，請重新載入後再作新操作。原指令重試仍只沿用原內容。',
                    'Data or connectivity changed. Inputs retained; reload before a new action. Original retry keeps the original input.'))
        def denied():
            signals['denied'] = True
            for owner in owners:
                owner.denied = True
            if not protected.is_deleted:
                protected.clear()
                with protected:
                    ui.label(L('登入或權限已失效；受保護內容已移除。',
                        'Access expired or was revoked; protected content removed.')).props('role=alert')
        async def changed(_revision):
            stale()
        try:
            initial_revision = await run.io_bound(lambda: service.revision(reviewer=reviewer))
        except PermissionError:
            denied()
            return
        except Exception:
            stale()
            return
        if protected.is_deleted or signals['denied']:
            return
        if initial_revision['readVersion'] != data['readVersion']:
            stale()
        MemberLive(SimpleNamespace(home_revision=lambda: service.revision(reviewer=reviewer)), initial_revision,
            home=False, on_change=changed, on_denied=denied, on_stale=stale)


def grant_form(service, protected, row, policy_revision, signals):
    with ui.column().classes('w-full border-b py-3'):
        ui.label(row['name'] + ' · ' + row['email']).style('overflow-wrap:anywhere')
        ui.label(L(f"獨立權限版本 {row['grantVersion']}", f"Separate grant version {row['grantVersion']}"))
        reason = ui.input(L('原因', 'Reason')).classes('w-full')
        confirmed = ui.checkbox(L('明確確認獨立授權／撤銷', 'Explicitly confirm separate grant/revocation'))
        owner = mutation(protected, 'attendance-grant-' + row['readerId'])
        async def change():
            if owner.blocked() or signals['stale'] or signals['denied'] or not confirmed.value:
                return
            active = not row['attendanceActive']
            await owner.submit(service.change_grant, [row['accountId']], dict(active=active,
                expected_version=row['grantVersion'], policy_revision=policy_revision,
                reason=reason.value, confirmed=True, command_id=str(uuid4())), expected={'kind': 'grant',
                    'after': {'accountId': row['accountId'], 'capability': 'teacher_attendance_exception',
                        'active': active, 'version': row['grantVersion'] + 1}}, result_path=None)
        ui.button(L('撤銷獨立權限', 'Revoke separate capability') if row['attendanceActive'] else
            L('授予獨立權限', 'Grant separate capability'), on_click=change).classes('min-h-11')
        return owner


def exception_form(service, protected, item, data, *, reviewer, signals):
    with ui.column().classes('w-full border-b py-3'):
        target = item['target']
        ui.label(item['name'] + ' · ' + date_range_text(item['date'], item['date'])).classes('font-semibold').style('overflow-wrap:anywhere')
        ui.label(business_label(parse_business_id(item['post']), item.get('postLabel'), item.get('postLabelZh')) + ' · ' + str(item['seatIndex'])
            + f" · v{target['publicationVersion']}").style('overflow-wrap:anywhere')
        history = item['history']
        for row in history:
            ui.label(f"v{row['version']} · {row['state']} · {row['status']}")
            ui.label(row['reason']).style('white-space:pre-wrap;overflow-wrap:anywhere')
            if row.get('reviewReason'):
                ui.label(row['reviewReason']).style('white-space:pre-wrap;overflow-wrap:anywhere')
        for audit in item['auditHistories']:
            path = '/members/security/attendance/history/' if reviewer else '/members/attendance/history/'
            ui.link(L('查看已發布表版本 ', 'View publication version ') + str(audit['publicationVersion'])
                + L(' 的不可變紀錄', ' immutable records'), path + audit['identity']).classes('min-h-11')
        version = len(history)
        if reviewer and (not history or history[-1]['status'] != 'PENDING_REVIEW'):
            return
        selected = None if reviewer else ui.select({key: value['zh-HK'] + ' / ' + value['en']
            for key, value in data['policy']['states'].items()}, label=L('明示例外類別', 'Explicit exception state'))
        disposition = ui.checkbox(L('覆核接受此紀錄', 'Accept this record on review')) if reviewer else None
        reason = ui.textarea(L('原因', 'Reason')).classes('w-full')
        confirmed = ui.checkbox(L('我已核對此人、當值格及版本', 'I reviewed this person, duty cell and version'))
        owner = mutation(protected, 'attendance-exception-' + item['exceptionId'])
        async def save():
            if owner.blocked() or signals['stale'] or signals['denied'] or not confirmed.value:
                return
            kwargs = dict(expected_version=version, policy_revision=data['policyRevision'],
                reason=reason.value, confirmed=True, command_id=str(uuid4()))
            kwargs.update(approved=bool(disposition.value)) if reviewer else kwargs.update(state=selected.value)
            await owner.submit(service.review if reviewer else service.record,
                [target['publicationId'], target['publicationVersion'], target['cell']], kwargs,
                expected={'kind': 'exception', 'identity': item['exceptionId'], 'version': version,
                    'target': deepcopy(target)}, result_path=None)
        ui.button(L('保存覆核', 'Save review') if reviewer else L('保存例外／更正', 'Save exception/correction'),
            on_click=save).classes('min-h-11')
        return owner
