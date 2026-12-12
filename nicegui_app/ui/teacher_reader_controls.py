"""Small reader capability editor within the existing SA security page."""
from copy import deepcopy
from uuid import uuid4
from nicegui import run, ui
from nicegui_app.teacher_reader_contract import change_receipt_matches, digest, SCOPE
from nicegui_app.ui.account_mutation import AccountMutation
from nicegui_app.ui.member_surface import L


async def reader_controls(service, security, protected, *, section=None):
    ui.separator()
    ui.label(L('已發布更表唯讀授權', 'Published-roster reader access')).classes('text-lg font-semibold')
    ui.label(L('由 System Administrator 授權或撤銷；不建立 prefect 隊籍，也不授予下載、私隱資料或管理權限。新信箱須經可信登入後才會啟用。',
        'System Administrators grant or revoke this access. It creates no prefect membership, download, private-data or management permissions. A prepared mailbox must complete trusted sign-in before activation.'))
    status = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=reader-command-status')
    state = {'rows': {}, 'generation': 0, 'loading': True, 'busy': False, 'review': None,
             'command': None, 'newId': str(uuid4()), 'account': None}
    controls = []
    def sync():
        if not mutation.alive():
            return
        locked = state['loading'] or state['busy'] or mutation.busy or mutation.unresolved()
        for control in controls:
            if not control.is_deleted:
                control.set_enabled(not locked)
        if controls:
            preview_button.set_enabled(not locked and not mutation.blocked())
            submit.set_enabled(not locked and not mutation.blocked() and state['review'] is not None and consent.value is True)
    mutation = AccountMutation(protected, status, on_idle=sync, test_id='reader-command', concise=True,
        validator=change_receipt_matches,
        describe=lambda receipt: L('唯讀授權已保存。', 'Reader access saved.') if receipt['active'] else L('唯讀授權已撤銷。', 'Reader access revoked.'),
        describe_details=lambda receipt: f"{receipt['readerId']} · v{receipt['version']} · {receipt['commandId']}")
    if section is not None:
        from nicegui_app.ui.head_workbench import keep_recovery_visible
        keep_recovery_visible(section, mutation)
    def changed():
        if not mutation.alive() or state['loading']:
            return
        state.update(review=None, command=None, generation=state['generation'] + 1)
        consent.set_value(False)
        sync()
    async def load_rows():
        rows = await run.io_bound(service.directory)
        if not mutation.alive():
            return
        previous = state['rows']
        if any(row['id'] in previous and row['version'] < previous[row['id']]['version'] for row in rows):
            raise ValueError('Reader authority projection regressed.')
        state['rows'] = {row['id']: row for row in rows}
        state['loading'] = True
        try:
            selected.set_options({'new': L('準備新的唯讀授權', 'Prepare new reader access'), **{
                row['id']: row['name'] + ' · ' + row['email'] + ' · ' + (L('有效', 'Active') if row['active'] else L('已撤銷', 'Revoked'))
                for row in rows}}, value=selected.value or 'new')
        finally:
            state['loading'] = False
    def selected_changed():
        if state['loading'] or not mutation.alive() or mutation.unresolved() or state['busy']:
            return
        changed()
        row = state['rows'].get(selected.value)
        state['loading'] = True
        try:
            state['account'] = None
            existing.set_options({}, value=None)
            if row:
                name.set_value(row['name'])
                email.set_value(row['email'])
                action.set_value('revoke' if row['active'] else 'grant')
            else:
                state['newId'] = str(uuid4())
                name.set_value('')
                email.set_value('')
                action.set_value('grant')
            reason.set_value('')
        finally:
            state['loading'] = False
        mutation.projection_loaded()
        sync()
    async def search_accounts():
        if not mutation.alive() or state['busy'] or mutation.busy or mutation.unresolved():
            return
        generation, term = state['generation'], search.value or ''
        try:
            accounts = await run.io_bound(lambda: security.accounts(query=term))
            if mutation.alive() and generation == state['generation'] and term == (search.value or ''):
                existing.set_options({row['id']: row['name'] + ' · ' + row['personId'] for row in accounts}, value=None)
        except PermissionError:
            mutation.deny()
        except Exception:
            mutation.note(L('帳戶搜尋未完成；請以確切姓名重試。', 'Account search failed; retry with the exact name.'))
    async def account_changed():
        if state['loading'] or state['busy'] or not mutation.alive() or mutation.unresolved():
            return
        changed()
        target, generation = existing.value, state['generation']
        state['account'] = None
        if not target:
            return
        try:
            account = await run.io_bound(lambda: security.account(target))
            if not mutation.alive() or generation != state['generation'] or existing.value != target:
                return
            if account['id'] != target:
                raise ValueError('Account identity mismatch.')
            state['account'] = account
            state['loading'] = True
            try:
                name.set_value(account['name'])
                usable = [item['email'] for item in account['logins'] if item['verified'] and item['enabled'] and item['bound']]
                email.set_value(usable[0] if len(usable) == 1 else '')
            finally:
                state['loading'] = False
        except PermissionError:
            mutation.deny()
        except Exception:
            mutation.note(L('帳戶未能核對；請重新選擇。', 'Account could not be verified; select it again.'))
    def intent():
        row = state['rows'].get(selected.value)
        return (row['id'] if row else state['newId'], dict(expected_version=row['version'] if row else 0,
            action=action.value, name=name.value or '', email=email.value or '',
            target_account_id=row['account_id'] if row else existing.value or None, reason=reason.value or ''))
    async def preview():
        if not mutation.alive() or state['busy'] or mutation.blocked():
            return
        generation, captured = state['generation'], deepcopy(intent())
        state['busy'] = True
        sync()
        try:
            result = await run.io_bound(lambda: service.preview(captured[0], **captured[1]))
            if not mutation.alive() or generation != state['generation'] or intent() != captured:
                return
            review = result['review']
            if result['scope'] != SCOPE or result['fingerprint'] != digest(review) or review['readerId'] != captured[0]:
                raise ValueError('Review does not match the selected capability.')
            state.update(review=deepcopy(result), command='teacher-reader:' + uuid4().hex)
            mutation.note(L('已核對指定身份及唯讀範圍；確認後才會保存。', 'Identity and read-only scope reviewed; confirm to save.'))
        except PermissionError:
            mutation.deny()
        except Exception:
            mutation.note(L('未能完成核對，輸入已保留。請檢查身份、信箱及目前版本。',
                'Review failed; input retained. Check the identity, mailbox and current version.'))
        finally:
            state['busy'] = False
            sync()
    async def apply():
        if not mutation.alive() or state['busy'] or mutation.blocked() or state['review'] is None or consent.value is not True:
            return
        captured, generation = deepcopy(state['review']), state['generation']
        reader_id, current = intent()
        review = captured['review']
        if (reader_id != review['readerId'] or current != dict(expected_version=review['expectedVersion'],
                action=review['action'], name=review['name'], email=review['email'],
                target_account_id=review['targetAccountId'], reason=review['reason'])):
            changed()
            mutation.note(L('內容已改變，請重新核對。', 'Input changed; review again.'))
            return
        state['busy'] = True
        sync()
        async def presented(receipt):
            await load_rows()
            if not mutation.alive():
                return
            observed = state['rows'].get(receipt['readerId'])
            if observed is None or observed['version'] < receipt['version']:
                raise ValueError('Reader command lacks current readback.')
            # Original replay never overwrites later intent or a newer current row.
            if generation == state['generation']:
                state.update(review=None, command=None)
                state['loading'] = True
                try:
                    selected.set_value(observed['id'])
                    name.set_value(observed['name'])
                    email.set_value(observed['email'])
                    action.set_value('revoke' if observed['active'] else 'grant')
                    reason.set_value('')
                    consent.set_value(False)
                    existing.set_options({}, value=None)
                    state['account'] = None
                finally:
                    state['loading'] = False
            mutation.projection_loaded()
            if not status.is_deleted:
                await ui.run_javascript(f"document.getElementById('{status.html_id}')?.focus()")
        try:
            await mutation.submit(service.apply, (), dict(review=captured['review'], fingerprint=captured['fingerprint'],
                confirmed=True, command_id=state['command']), expected={'kind': 'reader-change'}, after=presented, result_path=None)
        finally:
            state['busy'] = False
            sync()
    selected = ui.select({'new': L('準備新的唯讀授權', 'Prepare new reader access')}, value='new',
        label=L('授權記錄', 'Reader record'), on_change=selected_changed).classes('w-full').props('data-testid=reader-record')
    search = ui.input(L('搜尋既有帳戶（確切姓名）', 'Find existing account (exact name)')).classes('w-full')
    search_button = ui.button(L('搜尋帳戶', 'Search accounts'), on_click=search_accounts).props('outline data-testid=reader-search')
    existing = ui.select({}, label=L('既有帳戶（沒有帳戶才留空）', 'Existing account (leave empty only for a new account)'),
        on_change=account_changed).classes('w-full').props('data-testid=reader-account')
    name = ui.input(L('姓名', 'Name'), on_change=changed).classes('w-full').props('data-testid=reader-name-input')
    email = ui.input(L('可信登入信箱', 'Trusted sign-in email'), on_change=changed).classes('w-full').props('type=email data-testid=reader-email')
    action = ui.radio({'grant': L('授權唯讀', 'Grant read-only access'), 'revoke': L('撤銷唯讀授權', 'Revoke reader access')},
        value='grant', on_change=changed).props('data-testid=reader-action')
    reason = ui.textarea(L('原因（必填）', 'Reason (required)'), on_change=changed).classes('w-full').props('data-testid=reader-reason')
    consent = ui.checkbox(L('我確認以上身份及授權變更', 'I confirm this identity and access change'), on_change=sync).props('data-testid=reader-confirm')
    preview_button = ui.button(L('預覽授權變更', 'Review access change'), on_click=preview).props('outline data-testid=reader-preview')
    submit = ui.button(L('確認保存', 'Confirm and save'), on_click=apply).props('data-testid=reader-submit')
    controls.extend((selected, search, search_button, existing, name, email, action, reason, consent, preview_button, submit))
    try:
        await load_rows()
    except PermissionError:
        mutation.deny()
    except Exception:
        mutation.note(L('授權記錄未能載入；請重新載入本頁。', 'Reader records could not load; reload this page.'))
    finally:
        state['loading'] = False
        sync()
    return mutation
