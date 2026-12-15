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
from nicegui_app.ui.html_safety import attr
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
    if 'approved' in attempt['kwargs']:
        statuses = ('REVIEWED',) if attempt['kwargs']['approved'] else ('REJECTED',)
    else:
        statuses = ('PENDING_REVIEW', 'RECORDED')
    return (result.get('exceptionId') == expected['identity'] and type(result.get('version')) is int
        and result.get('version') == expected['version'] + 1
        and result.get('target') == expected['target'] and result.get('effect') == 'RECORD_ONLY'
        and result.get('status') in statuses)


def history_caption(row):
    label = row['stateLabel']
    status = {
        'PENDING_REVIEW': L('待覆核', 'Awaiting review'),
        'REVIEWED': L('覆核通過', 'Accepted'),
        'REJECTED': L('覆核不通過', 'Rejected'),
        'RECORDED': L('已記錄', 'Recorded'),
    }[row['status']]
    return f"{L(label['zh-HK'], label['en'])} · {status} · v{row['version']}"


def attendance_back(reviewer):
    ui.link(L('返回系統管理', 'Back to system administration') if reviewer else
        L('返回已發布更表', 'Back to published rosters'),
        '/members/security/manage' if reviewer else '/members/rosters').classes('min-h-11')


def mutation(protected, prefix, *, describe=None):
    status = ui.label().props(f'role=status aria-live=polite tabindex=-1 data-testid={prefix}-status')
    return MemberMutation(protected, status, describe=describe or (lambda value: L('紀錄已保存，請重新載入核對。',
        'Record saved; reload to review.')), test_id=prefix, validator=receipt_matches, concise=True)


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
                    ui.label(L('現時無法查看這份紀錄，請核對閱表權限及更表是否仍然有效。',
                        'You cannot view this record. Check your access and whether the roster is still published.')).props('role=alert')
                    attendance_back(reviewer)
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
        if not rows:
            ui.label(L('沒有可查看的紀錄。', 'There are no records to show.')).props('role=status')
        else:
            ui.label(L('更表版本 ', 'Roster version ') + str(rows[0]['target']['publicationVersion']))
            with ui.element('ol').classes('attendance-history').props('role=list'):
                for row in rows:
                    with ui.element('li'):
                        ui.label(history_caption(row)).classes('font-semibold')
                        if row.get('reviewReason'):
                            ui.label(L('覆核原因', 'Reason for review')).classes('attendance-review-label')
                        ui.label(row.get('reviewReason') or row['reason']).style('white-space:pre-wrap;overflow-wrap:anywhere')
        async def changed(_revision):
            ui.navigate.reload()
        MemberLive(SimpleNamespace(home_revision=lambda: service.revision(reviewer=reviewer)), initial,
            home=False, on_change=changed, on_denied=denied,
            on_stale=lambda: status.set_text(L('未能重新核對，請重新載入。', 'Could not recheck; reload.')))


async def attendance_page(*, reviewer, page=1):
    with surface(L('出席例外紀錄', 'Attendance exception records')) as protected:
        signals = {'stale': False, 'denied': False}
        owners = []

        def denied():
            signals['denied'] = True
            for owner in owners:
                owner.denied = True
            if not protected.is_deleted:
                protected.clear()
                with protected:
                    ui.label(L('登入或權限已失效，請重新登入。', 'Your access has expired. Sign in again.')).props('role=alert')
                    ui.link(L('重新登入', 'Sign in again'), '/auth/member').classes('min-h-11')

        ui.label(L('出席例外紀錄', 'Attendance exception records')).classes('text-2xl font-semibold').props('role=heading aria-level=1')
        ui.label(L('記錄出席例外不會改動更表、已編排時數、公平排序或補當值紀錄。',
            'Recording an exception leaves the roster, scheduled hours, fairness ranking and make-up duties unchanged.'))
        if not reviewer or not getattr(protected, '_trial_navigation_enabled', False):
            attendance_back(reviewer)
        service = get_member_portal().attendance_exceptions()
        if reviewer:
            try:
                policy_data = await run.io_bound(service.policy)
            except PermissionError:
                ui.label(L('只有現任 Head 可使用此功能。',
                    'Only a current Head can use this feature.')).props('role=alert')
                return
            except Exception:
                ui.label(L('未能核對政策；請稍後重新載入。', 'Policy could not be verified; reload later.')).props('role=alert')
                return
            if protected.is_deleted:
                return
            if policy_data['policy'] is None:
                ui.label(L('請先設定出席例外規則，才可授權老師記錄。',
                    'Set the attendance policy before granting teachers access.')).props('role=status')
            with ui.expansion(L('設定出席例外規則', 'Attendance policy')).classes('w-full'):
                editor = ui.textarea(L('出席例外規則（JSON）', 'Attendance policy (JSON)'),
                    value=canonical(policy_data['policy']) if policy_data['policy'] else '').classes('w-full')
                ui.button(L('填入模擬範例', 'Insert sample policy'),
                    on_click=lambda: editor.set_value(canonical(synthetic_policy()))).classes('min-h-11')
                ui.label(L('範例只供模擬。正式使用時，規則須與校方已批准的設定完全相符。',
                    'Use the example for practice only. Live use requires the exact policy approved by the school.'))
                confirmed = ui.checkbox(L('我已核對規則及適用範圍', 'I have checked the policy and its scope'))
                policy_owner = mutation(protected, 'attendance-policy')
                owners.append(policy_owner)
                async def save_policy():
                    if policy_owner.blocked() or signals['stale'] or signals['denied']:
                        return
                    if not confirmed.value:
                        policy_owner.note(L('請先核對規則及適用範圍，再勾選確認。', 'Check the policy and its scope, then tick to confirm.'))
                        return
                    try:
                        document = decode(editor.value)
                    except (TypeError, ValueError):
                        policy_owner.note(L('政策 JSON 無效。', 'Invalid policy JSON.'))
                        return
                    await policy_owner.submit(service.save_policy, [deepcopy(document)], dict(
                        expected_revision=policy_data['policyRevision'], confirmed=True, command_id=str(uuid4())),
                        expected={'kind': 'policy', 'version': policy_data['policyRevision']}, result_path=None)
                ui.button(L('儲存規則', 'Save policy'), on_click=save_policy).classes('min-h-11')
            if policy_data['policy'] is None:
                return
            try:
                grants = await run.io_bound(service.grant_directory)
            except PermissionError:
                denied()
                return
            except Exception:
                if not protected.is_deleted:
                    ui.label(L('無法核對獨立權限。', 'Separate capabilities could not be verified.')).props('role=alert')
                return
            if protected.is_deleted:
                return
        try:
            data = await run.io_bound(lambda: service.choices(reviewer=reviewer, page=page))
        except PermissionError:
            if reviewer:
                # An inactive attendance policy can deny records while the Head can still edit the policy.
                try:
                    current = await run.io_bound(service.policy)
                except Exception:
                    current = None
                if current != policy_data:
                    denied()
                elif not protected.is_deleted:
                    ui.label(L('請核對出席例外規則，暫時無法開啟紀錄。',
                               'Check the attendance policy. Records are unavailable.')).props('role=alert')
            elif not protected.is_deleted:
                protected.clear()
                with protected:
                    ui.label(L('暫時無法記錄出席例外。請聯絡 Head 核對閱表及出席紀錄權限。',
                               'Attendance recording is unavailable. Ask a Head to check your roster and attendance access.')).props('role=alert')
                    attendance_back(False)
            return
        except Exception:
            if not protected.is_deleted:
                ui.label(L('未能核對目前紀錄；請重新載入。', 'Current records could not be verified; reload.')).props('role=alert')
            return
        if protected.is_deleted:
            return
        if reviewer:
            with ui.expansion(L('管理老師的出席紀錄權限', 'Teacher attendance access')).classes('w-full'):
                for row in grants['items']:
                    owners.append(grant_form(service, protected, row, grants['policyRevision'], signals))
        if data['policy']['context'] == 'local_synthetic':
            ui.label(L('模擬資料，不能用作出席證明。', 'Sample data only. These are not school attendance records.')).props('role=note')
        if reviewer:
            ui.label(L(f"規則版本 {data['policyRevision']}", f"Policy version {data['policyRevision']}"))
        ui.button(L('重新載入紀錄', 'Reload records'), on_click=ui.navigate.reload).props('outline').classes('min-h-11')
        stale_status = ui.label().props('role=status aria-live=polite')
        items = [item for item in data['items'] if not reviewer or item['history'] or item['auditHistories']]
        if not items:
            if reviewer:
                ui.label(L('本頁暫時沒有出席例外紀錄。', 'No attendance exceptions on this page.')).props('role=status')
            else:
                ui.label(L('本頁沒有可記錄的當值。', 'There are no assigned duties on this page.')).props('role=status')
        else:
            with ui.column().classes('attendance-list w-full'):
                for item in items:
                    item_owner = exception_form(service, protected, item, data, reviewer=reviewer, signals=signals)
                    if item_owner is not None:
                        owners.append(item_owner)
        if data['page'] > 1 or data['page'] < data['pages']:
            path = '/members/security/attendance' if reviewer else '/members/attendance'
            if data['page'] > 1:
                ui.link(L('上一頁', 'Previous'), path + '?page=' + str(data['page'] - 1)).classes('min-h-11')
            if data['page'] < data['pages']:
                ui.link(L('下一頁', 'Next'), path + '?page=' + str(data['page'] + 1)).classes('min-h-11')
        def stale():
            signals['stale'] = True
            if not protected.is_deleted and not signals['denied']:
                stale_status.set_text(L('資料或連線有變。請先複製需要保留的內容，再重新載入。重試只會提交原來的內容。',
                    'Data or connection changed. Copy any edits you want to keep before reloading. Retry uses the original details.'))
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
        ui.label(L('可記錄出席例外', 'Can record attendance exceptions') if row['attendanceActive'] else
            L('尚未授權', 'Access not granted'))
        reason = ui.input(L('原因', 'Reason')).classes('w-full')
        confirmed = ui.checkbox(L('我已核對老師身份及權限變更', 'I have checked the teacher and the change in access'))
        owner = mutation(protected, 'attendance-grant-' + row['readerId'])
        async def change():
            if owner.blocked() or signals['stale'] or signals['denied']:
                return
            if not (reason.value or '').strip():
                owner.note(L('請填寫更改權限的原因。', 'Enter a reason for the change in access.'))
                return
            if not confirmed.value:
                owner.note(L('請先核對老師身份及權限變更，再勾選確認。', 'Check the teacher and the change in access, then tick to confirm.'))
                return
            active = not row['attendanceActive']
            await owner.submit(service.change_grant, [row['accountId']], dict(active=active,
                expected_version=row['grantVersion'], policy_revision=policy_revision,
                reason=reason.value, confirmed=True, command_id=str(uuid4())), expected={'kind': 'grant',
                    'after': {'accountId': row['accountId'], 'capability': 'teacher_attendance_exception',
                        'active': active, 'version': row['grantVersion'] + 1}}, result_path=None)
        ui.button(L('撤銷出席紀錄權限', 'Revoke attendance access') if row['attendanceActive'] else
            L('授權記錄出席例外', 'Grant attendance access'), on_click=change).classes('min-h-11')
        return owner


def exception_form(service, protected, item, data, *, reviewer, signals):
    with ui.column().classes('attendance-entry w-full') as entry:
        target = item['target']
        day = date_range_text(item['date'], item['date'])
        post = business_label(parse_business_id(item['post']), item.get('postLabel'), item.get('postLabelZh'))
        place = post + (f" · {item['room']}" if item['room'] else '')
        seat = L(f"第 {item['seatIndex']} 席", f"Seat {item['seatIndex']}")
        with ui.column().classes('attendance-duty-line w-full'):
            ui.label(item['name'] + ' · ' + day).classes('font-semibold')
            ui.label(f"{item['serviceStart']}–{item['serviceEnd']} · {place} · {seat}").classes('attendance-place')
            ui.label(L('更表', 'Roster') + f" v{target['publicationVersion']}").classes('attendance-version')
        history = item['history']
        path = '/members/security/attendance/history/' if reviewer else '/members/attendance/history/'
        def show_record(row, *, saved=False):
            if row:
                ui.label(history_caption(row)).classes('font-medium')
                ui.label(row['reason']).style('white-space:pre-wrap;overflow-wrap:anywhere')
                if row.get('reviewReason'):
                    ui.label(L('覆核原因', 'Reason for review')).classes('text-sm')
                    ui.label(row['reviewReason']).style('white-space:pre-wrap;overflow-wrap:anywhere')
            if saved:
                ui.link(L('核對紀錄（新分頁）', 'Check history (new tab)'),
                    path + item['exceptionId'], new_tab=True).classes('min-h-11')
            for audit in item['auditHistories']:
                if saved and audit['identity'] == item['exceptionId']:
                    continue
                ui.link(L(f"查看更表 v{audit['publicationVersion']} 的紀錄", f"View records for roster v{audit['publicationVersion']}"),
                    path + audit['identity']).classes('min-h-11')

        with ui.column().classes('w-full gap-1') as current:
            show_record(history[-1] if history else None)
        current.set_visibility(bool(history or item['auditHistories']))
        version = len(history)
        if reviewer and (not history or history[-1]['status'] != 'PENDING_REVIEW'):
            return
        if not reviewer and not item['canCorrect']:
            ui.label(L('只有最初記錄的老師可更正。', 'Only the teacher who made this record can correct it.'))
            return
        if reviewer:
            editor = form = ui.column().classes('attendance-editor-fields w-full gap-3')
        else:
            editor = form = ui.element('details').classes('w-full').props('data-testid=attendance-editor')
            action = L('更正出席紀錄', 'Correct record') if history else L('記錄出席例外', 'Record exception')
            with form:
                name = f"{action} · {item['name']} · {day} · {place} · {seat}"
                with ui.element('summary').props(f'aria-label="{attr(name)}"').classes('cursor-pointer min-h-11 py-2 font-medium'):
                    ui.label(action).style('display:inline')
                form = ui.column().classes('attendance-editor-fields w-full gap-3 pt-3')
        owner = mutation(protected, 'attendance-exception-' + item['exceptionId'],
            describe=lambda value: L('紀錄已保存。', 'Record saved.'))
        with form:
            if reviewer:
                decision = ui.select({'accept': L('接受', 'Accept'), 'reject': L('不接受', 'Reject')},
                    label=L('覆核決定', 'Review decision')).classes('w-full')
            else:
                decision = ui.select({key: L(value['zh-HK'], value['en']) for key, value in data['policy']['states'].items()},
                    label=L('出席例外類別', 'Exception type')).classes('w-full')
            reason = ui.textarea(L('原因', 'Reason')).props('autogrow rows=2 maxlength=1000').classes('w-full')
            confirmed = ui.checkbox(L('我已核對人員、當值及更表版本', 'I have checked the person, duty and roster version'))
            async def save():
                if owner.blocked() or signals['stale'] or signals['denied']:
                    return
                if not decision.value:
                    owner.note(L('請選擇覆核決定。', 'Choose a review decision.') if reviewer else
                        L('請選擇出席例外類別。', 'Choose an exception type.'))
                    return
                if not (reason.value or '').strip():
                    owner.note(L('請填寫原因。', 'Enter a reason.'))
                    return
                if not confirmed.value:
                    owner.note(L('請先核對人員、當值及版本，再勾選確認。', 'Check the person, duty and version, then tick to confirm.'))
                    return
                kwargs = dict(expected_version=version, policy_revision=data['policyRevision'],
                    reason=reason.value, confirmed=True, command_id=str(uuid4()))
                if reviewer:
                    kwargs['approved'] = decision.value == 'accept'
                else:
                    kwargs['state'] = decision.value
                # The validated receipt supplies the outcome, even after an unknown-result retry.
                # Use the captured command for the submitted fields, never the live editor.
                def saved(receipt):
                    if reviewer:
                        row = {**history[-1], 'reviewReason': kwargs['reason']}
                    else:
                        row = {'stateLabel': data['policy']['states'][kwargs['state']], 'reason': kwargs['reason']}
                    current.clear()
                    with current:
                        show_record({**row, 'status': receipt['status'], 'version': receipt['version']}, saved=True)
                    current.set_visibility(True)
                    editor.set_visibility(False)

                await owner.submit(service.review if reviewer else service.record,
                    [target['publicationId'], target['publicationVersion'], target['cell']], kwargs,
                    expected={'kind': 'exception', 'identity': item['exceptionId'], 'version': version,
                        'target': deepcopy(target)}, result_path=None, after=saved)
            ui.button(L('儲存覆核決定', 'Save review') if reviewer else L('儲存出席例外', 'Save attendance exception'),
                on_click=save).classes('min-h-11')
        return owner
