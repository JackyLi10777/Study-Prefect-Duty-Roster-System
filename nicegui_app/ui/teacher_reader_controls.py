"""Small reader capability editor within the existing SA security page."""
from copy import deepcopy
from uuid import uuid4
from nicegui import run, ui
from nicegui_app.member_identity import SchoolLoginEmailError
from nicegui_app.teacher_reader_contract import change_receipt_matches, digest, SCOPE
from nicegui_app.ui.account_mutation import AccountMutation
from nicegui_app.ui.member_surface import L
from nicegui_app.ui.person_labels import person_options


async def reader_controls(service, security, protected, *, section=None):
    ui.label(L('老師以指定電郵登入，只可查閱已發布的更表。授權不包括下載、查閱私人資料、管理隊伍或取得隊籍。',
        'Teachers sign in with the chosen email to view published rosters only. No downloads, private records, team management or membership.'))
    status = ui.label().props('role=status aria-live=polite tabindex=-1 data-testid=reader-command-status')
    state = {'rows': {}, 'generation': 0, 'loading': True, 'busy': False, 'review': None,
             'command': None, 'newId': str(uuid4()), 'account': None, 'needs_refresh': False}
    controls = []
    def access_state(record):
        return L('有效', 'Active') if record['active'] else L('已撤銷', 'Revoked')
    def sync():
        if not mutation.alive():
            return
        locked = state['loading'] or state['busy'] or mutation.navigation_locked()
        for control in controls:
            if not control.is_deleted:
                control.set_enabled(not locked)
        if controls:
            record = state['rows'].get(selected.value)
            if record:
                selected.props['display-value'] = record['name'] + ' · ' + access_state(record)
                mailbox.set_text(record['email'])
            else:
                selected.props.pop('display-value', None)
                mailbox.set_text('')
            saved = mutation.settled_receipt is not None
            stale = saved and state['needs_refresh']
            selected.set_visibility(not stale)
            mailbox.set_visibility(record is not None and not stale)
            for control in (lookup, existing, name, email):
                control.set_visibility(record is None and not saved)
            reload_record.set_visibility(stale and not locked)
            if stale and not locked:
                mutation.note(reload_message)
            for control in (action_label, action, reason, preview_button, consent, submit):
                control.set_visibility(not saved)
            next_steps.set_visibility(saved and not locked and not mutation.blocked())
            # Only the opposite of the current grant is a valid change.
            action.props[':option-disable'] = ('opt => opt.value !== 1' if record and record['active']
                                               else 'opt => opt.value !== 0')
            preview_button.set_enabled(not locked and not mutation.blocked())
            reviewed = not locked and not mutation.blocked() and state['review'] is not None
            consent.set_enabled(reviewed)
            submit.set_enabled(reviewed and consent.value is True)
    def outcome(receipt):
        message = (L('唯讀授權已保存。', 'Reader access saved.') if receipt['active']
                   else L('唯讀授權已撤銷。', 'Reader access revoked.'))
        current = state['rows'].get(receipt['readerId'])
        if current and current['version'] > receipt['version']:
            return message + L('這是較早的操作。最新狀態為「', ' This is an earlier change. Current status is ') + access_state(current) + L('」。', '.')
        if receipt['active'] and receipt['accountId'] and receipt['version'] >= 3:
            message += L('請老師等一分鐘再重新登入，原有登入不能閱表。',
                         ' Ask the teacher to sign in again in a minute. The old session cannot view rosters.')
        return message
    mutation = AccountMutation(protected, status, on_idle=sync, test_id='reader-command', concise=True, retry_backup=True,
        validator=change_receipt_matches, describe=outcome)
    if section is not None:
        from nicegui_app.ui.head_workbench import keep_recovery_visible
        keep_recovery_visible(section, mutation)
    def changed():
        if not mutation.alive() or state['loading']:
            return
        state.update(review=None, command=None, generation=state['generation'] + 1)
        consent.set_value(False)
        mutation.note('')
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
                row['id']: row['name'] + ' · ' + row['email'] + ' · ' + access_state(row)
                for row in rows}}, value=selected.value or 'new')
        finally:
            state['loading'] = False
    def selected_changed():
        if state['loading'] or mutation.blocked() or state['busy']:
            return
        mutation.settled_receipt = None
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
                options = person_options((row['id'], row['name'], row['className']) for row in accounts)
                existing.set_options(options, value=None)
                mutation.note('' if options else L('找不到相符的帳戶。請核對姓名。', 'No accounts found. Check the name.'))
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
        address = email.value or ''
        return (row['id'] if row else state['newId'], dict(expected_version=row['version'] if row else 0,
            action=action.value, name=(name.value or '').strip(),
            email=address.strip().lower() if address.isascii() else address,
            target_account_id=row['account_id'] if row else existing.value or None, reason=(reason.value or '').strip()))
    async def preview():
        if not mutation.alive() or state['busy'] or mutation.blocked():
            return
        state.update(review=None, command=None)
        consent.set_value(False)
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
        except SchoolLoginEmailError:
            if mutation.alive() and state['generation'] == generation:
                mutation.note(L('請使用 @syss.edu.hk 或 @singyin.edu.hk 的校內電郵。',
                                'Use a school email ending in @syss.edu.hk or @singyin.edu.hk.'))
        except Exception:
            mutation.note(L('未能完成核對，輸入已保留。請檢查身份、信箱及目前版本。',
                'Review failed; input retained. Check the identity, mailbox and current version.'))
        finally:
            state['busy'] = False
            sync()
    reload_message = L('暫未能讀取最新授權記錄。', 'The latest access record could not be loaded.')
    async def present_saved(receipt, generation):
        # A backup check can require another read after the original form was cleared.
        state['needs_refresh'] = True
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
            ui.run_javascript("document.body.dataset.syFormDirty = 'false'")
        mutation.projection_loaded()
        state['needs_refresh'] = False
        mutation.note('')
        if not status.is_deleted:
            await ui.run_javascript(f"document.getElementById('{status.html_id}')?.focus()")
    async def reload_saved():
        receipt = mutation.settled_receipt
        if not mutation.alive() or mutation.navigation_locked() or state['busy'] or not receipt or not state['needs_refresh']:
            return
        state['busy'] = True
        sync()
        try:
            await present_saved(receipt, state['generation'])
        except PermissionError:
            mutation.deny()
        except Exception:
            if state['needs_refresh']:
                mutation.note(reload_message)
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
            await present_saved(receipt, generation)
        try:
            await mutation.submit(service.apply, (), dict(review=captured['review'], fingerprint=captured['fingerprint'],
                confirmed=True, command_id=state['command']), expected={'kind': 'reader-change'}, after=presented, result_path=None)
        finally:
            state['busy'] = False
            sync()
    selected = ui.select({'new': L('準備新的唯讀授權', 'Prepare new reader access')}, value='new',
        label=L('授權記錄', 'Reader record'), on_change=selected_changed).classes('sy-choice-wrap w-full').props('data-testid=reader-record data-sy-browse-only')
    mailbox = ui.label().classes('w-full text-sm').style('overflow-wrap:anywhere').props('data-testid=reader-mailbox')
    with ui.row().classes('sy-person-search w-full items-center gap-3') as lookup:
        search = ui.input(L('搜尋姓名', 'Search names')).classes('w-full').props('data-sy-browse-only')
        search_button = ui.button(L('搜尋帳戶', 'Search accounts'), on_click=search_accounts).props('outline data-testid=reader-search')
    existing = ui.select({}, label=L('現有帳戶（新帳戶留空）', 'Existing account (blank for new accounts)'),
        on_change=account_changed).classes('sy-choice-wrap w-full').props('label-slot data-testid=reader-account')
    with existing.add_slot('label'):
        ui.label(L('現有帳戶', 'Existing account'))
    existing.props['hint'] = L('新帳戶請留空。', 'Leave blank for a new account.')
    name = ui.input(L('姓名', 'Name'), on_change=changed).classes('w-full').props('data-testid=reader-name-input')
    email = ui.input(L('登入電郵', 'Sign-in email'), on_change=changed).classes('w-full').props('type=email data-testid=reader-email')
    action_label = ui.label(L('這次更改', 'Proposed change')).classes('font-medium').props('id=reader-action-label')
    action = ui.radio({'grant': L('授權唯讀', 'Grant read-only access'), 'revoke': L('撤銷唯讀授權', 'Revoke reader access')},
        value='grant', on_change=changed).props('inline aria-labelledby=reader-action-label data-testid=reader-action')
    reason = ui.textarea(L('原因（選填）', 'Reason (optional)'), on_change=changed).classes('w-full').props(
        'autogrow rows=2 maxlength=1000 data-testid=reader-reason')
    preview_button = ui.button(L('預覽授權變更', 'Review access change'), on_click=preview).props('outline data-testid=reader-preview')
    mutation.move_feedback(ui.context.slot.parent)
    reload_record = ui.button(L('重新讀取授權記錄', 'Reload access record'), on_click=reload_saved).props(
        'outline data-testid=reader-reload-record')
    reload_record.set_visibility(False)
    consent = ui.checkbox(L('我確認以上身份及授權變更', 'I confirm this identity and access change'), on_change=sync).props('data-testid=reader-confirm')
    submit = ui.button(L('確認保存', 'Confirm and save'), on_click=apply).props('data-testid=reader-submit')
    def another_teacher():
        if mutation.alive() and not mutation.navigation_locked() and not state['busy']:
            search.set_value('')
            selected.set_value('new')
    with ui.row().classes('w-full items-center gap-2') as next_steps:
        ui.button(L('授權其他老師', 'Add another teacher'), on_click=another_teacher).props('outline data-testid=reader-add-next')
        ui.button(L('更改閱表權', 'Edit access'), on_click=selected_changed).props('flat data-testid=reader-edit-again')
    next_steps.set_visibility(False)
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
