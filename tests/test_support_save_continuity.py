"""Support UI dispatch and receipt continuity through the actual callbacks."""
import asyncio
import inspect
from types import SimpleNamespace

import pytest
from nicegui import core, ui
from nicegui.client import Client
from nicegui.page import page

from nicegui_app.access_context import Capability
from nicegui_app.ui.page_routes import support


def find(client, test_id):
    return [node for node in client.elements.values() if node.props.get('data-testid') == test_id]


def handler(client, test_id):
    listener = next(item for item in find(client, test_id)[0]._event_listeners.values() if item.type == 'click')
    return listener.handler


def field(client, label):
    return next(node for node in client.elements.values() if node.props.get('label') == label)


def run(monkeypatch, scenario):
    async def bound():
        monkeypatch.setattr(core, 'loop', asyncio.get_running_loop())
        with Client(page('/__support_save_continuity')) as client:
            try:
                await scenario(client)
            finally:
                await asyncio.sleep(0)
                client.delete()
    asyncio.run(bound())


def build(monkeypatch, client, runner=None, *, details=False):
    writes, checks, notices, failures = [], [], [], []
    def require(capability):
        checks.append(capability)
    context = SimpleNamespace(require=require, request_reference='')
    monkeypatch.setattr(support, 'current_page_context', lambda: context)
    monkeypatch.setattr(support, 't', lambda key, **kw: key)
    monkeypatch.setattr(support, 'status', lambda *args, **kwargs: None)
    monkeypatch.setattr(ui, 'notify', lambda *args, **kwargs: notices.append((args, kwargs)))
    monkeypatch.setattr(support, 'current_application_mode', lambda: SimpleNamespace(mode='practice'))
    monkeypatch.setattr(support, 'current_locale', lambda: 'zh-HK')
    monkeypatch.setattr(support, 'release_source_fingerprint', lambda: ('synthetic', 0))
    monkeypatch.setattr(support, 'record_operator_failure', lambda error, **kwargs:
                        failures.append((error, kwargs)) or 'OP-12345678')
    def action(label, test_id='', on_click=None, **kwargs):
        button = ui.button(label).props(f'data-testid={test_id}')
        if on_click:
            button.on('click', on_click)
        return button
    monkeypatch.setattr(support, 'action', action)
    def create(report, **kwargs):
        writes.append((report, kwargs))
        return SimpleNamespace(incident_id=f'INC-20990101-{len(writes):08X}')
    monkeypatch.setattr(support, 'SupportInbox', lambda: SimpleNamespace(create_incident=create))
    async def immediate(action, **kwargs):
        result = action()
        kwargs['on_settled'](result)
        return result
    monkeypatch.setattr(support, '_run_with_progress', runner or immediate)
    support._render_admin_support('/rosters')
    field(client, 'support_expected').set_value('Synthetic expected')
    field(client, 'support_actual').set_value('Synthetic actual')
    field(client, 'support_reproduction').set_value('Synthetic step')
    if details:
        find(client, 'support-progressive-details')[0].set_value(True)
    handler(client, 'preview-support-incident')()
    for node in client.elements.values():
        if isinstance(node, ui.checkbox):
            node.set_value(True)
    save = handler(client, 'save-support-incident')
    state = inspect.getclosurevars(save).nonlocals['state']
    return SimpleNamespace(save=save, state=state, writes=writes, checks=checks,
                           context=context, failures=failures, notices=notices)


def test_double_dispatch_is_blocked_and_capture_stays_original(monkeypatch):
    async def scenario(client):
        entered, release = asyncio.Event(), asyncio.Event()
        async def runner(action, **kwargs):
            entered.set()
            await release.wait()
            result = action()
            kwargs['on_settled'](result)
            return result
        case = build(monkeypatch, client, runner)
        saving = asyncio.create_task(case.save())
        await asyncio.wait_for(entered.wait(), 2)
        assert case.state['phase'] == 'in_flight'
        assert not field(client, 'support_expected').enabled
        await case.save()
        handler(client, 'preview-support-incident')()
        field(client, 'support_expected').set_value('Later synthetic input')
        release.set()
        await saving
        assert len(case.writes) == 1
        assert case.writes[0][0].expected_behavior == 'Synthetic expected'
        assert len(find(client, 'support-incident-id')) == 1
        await case.save()
        assert len(case.writes) == 1
    run(monkeypatch, scenario)


@pytest.mark.parametrize('early_return', [False, True])
@pytest.mark.parametrize('late_success', [False, True])
def test_cancel_or_early_sentinel_never_replays_before_late_settlement(monkeypatch, early_return, late_success):
    async def scenario(client):
        entered, release = asyncio.Event(), asyncio.Event()
        workers = []
        async def runner(action, **kwargs):
            async def work():
                entered.set()
                await release.wait()
                result = action() if late_success else support._OPERATION_FAILED
                kwargs['on_settled'](result)
                return result
            workers.append(asyncio.create_task(work()))
            return support._OPERATION_FAILED if early_return else await asyncio.shield(workers[-1])
        case = build(monkeypatch, client, runner, details=True)
        saving = asyncio.create_task(case.save())
        await asyncio.wait_for(entered.wait(), 2)
        if early_return:
            await saving
        else:
            saving.cancel()
            with pytest.raises(asyncio.CancelledError):
                await saving
        assert case.state['phase'] == 'in_flight'
        assert not find(client, 'save-support-incident')[0].enabled
        assert not find(client, 'new-support-report')[0].enabled
        await case.save()
        handler(client, 'new-support-report')()
        assert len(workers) == 1 and not case.writes
        release.set()
        await workers[0]
        assert case.state['phase'] == ('saved' if late_success else 'unknown')
        assert len(case.writes) == int(late_success)
        assert find(client, 'new-support-report')[0].enabled is late_success
        if not late_success:
            assert find(client, 'support-save-result')[0].text == 'support_save_unknown'
            await case.save()
            handler(client, 'new-support-report')()
            assert case.state['phase'] == 'unknown' and not case.writes
    run(monkeypatch, scenario)


def test_committed_presentation_failure_can_read_receipt_and_start_fresh_without_resend(monkeypatch):
    async def scenario(client):
        case = build(monkeypatch, client)
        def fail(*args, **kwargs):
            raise RuntimeError('synthetic receipt view failure')
        monkeypatch.setattr(support, 'status', fail)
        await case.save()
        assert case.state['phase'] == 'saved' and len(case.writes) == 1
        assert find(client, 'support-save-result')[0].text == 'support_saved_view_failed'
        assert len(case.failures) == 1 and str(case.failures[0][0]) == 'synthetic receipt view failure'
        await case.save()
        assert len(case.writes) == 1
        monkeypatch.setattr(support, 'status', lambda *args, **kwargs: None)
        handler(client, 'read-saved-support-receipts')()
        assert find(client, 'support-incident-id')[0].text == 'INC-20990101-00000001'
        handler(client, 'new-support-report')()
        assert case.state['phase'] == 'editing'
        assert field(client, 'support_expected').value == ''
        assert all(not node.value for node in client.elements.values() if isinstance(node, ui.checkbox))
        assert find(client, 'support-incident-id')[0].text == 'INC-20990101-00000001'
        handler(client, 'read-saved-support-receipts')()
        assert len(find(client, 'support-incident-id')) == 1 and len(case.writes) == 1
        assert any(getattr(node, 'text', '') == 'support_previous_receipt' for node in client.elements.values())
        await case.save()
        assert len(case.writes) == 1
    run(monkeypatch, scenario)


def test_new_report_and_receipt_readback_recheck_current_authority(monkeypatch):
    async def scenario(client):
        case = build(monkeypatch, client)
        await case.save()
        def deny(_):
            raise PermissionError('synthetic revoked authority')
        case.context.require = deny
        with pytest.raises(PermissionError):
            handler(client, 'new-support-report')()
        with pytest.raises(PermissionError):
            handler(client, 'read-saved-support-receipts')()
        assert case.state['phase'] == 'saved' and len(case.writes) == 1
        assert field(client, 'support_expected').value == 'Synthetic expected'
    run(monkeypatch, scenario)


def test_lost_save_reads_only_its_own_intact_bundle_with_current_authority(monkeypatch, tmp_path):
    inbox = support.SupportInbox(tmp_path / "support")
    committed = []

    async def scenario(client):
        async def lost_reply(action, **kwargs):
            committed.append(action().incident_id)
            kwargs['on_settled'](support._OPERATION_FAILED)
            kwargs['on_failure'](support.SupportIncidentError('reply dropped after commit'))
            return support._OPERATION_FAILED

        case = build(monkeypatch, client, lost_reply)
        monkeypatch.setattr(support, 'SupportInbox', lambda: inbox)
        monkeypatch.setattr(support.run, 'io_bound', asyncio.to_thread)
        await case.save()
        check = handler(client, 'check-support-save')
        assert case.state['phase'] == 'unknown' and find(client, 'check-support-save')[0].visible
        manifest = inbox.inbox / committed[0] / 'manifest.json'
        original = manifest.read_bytes()
        changed = original.replace(b'"source_fingerprint": "synthetic"', b'"source_fingerprint": "other"')
        assert changed != original
        manifest.write_bytes(changed)
        await check()
        assert case.state['phase'] == 'unknown' and not find(client, 'support-incident-id')
        assert find(client, 'support-save-result')[0].text == 'support_check_unconfirmed'
        manifest.write_bytes(original)

        allowed = case.context.require
        def deny(_):
            raise PermissionError('authority changed during lookup')
        async def revoke(lookup):
            case.context.require = deny
            return lookup()
        monkeypatch.setattr(support.run, 'io_bound', revoke)
        await check()
        assert find(client, 'support-save-result')[0].text == 'support_check_denied'
        assert not find(client, 'support-incident-id')
        case.context.require = allowed
        monkeypatch.setattr(support.run, 'io_bound', asyncio.to_thread)
        await asyncio.gather(check(), check(), case.save())
        assert case.state['phase'] == 'saved' and not find(client, 'check-support-save')[0].visible
        assert [node.text for node in find(client, 'support-incident-id')] == committed
        assert len(committed) == len(inbox.list_incidents()) == 1
        assert find(client, 'new-support-report')[0].enabled
    run(monkeypatch, scenario)


def test_busy_page_and_unreadable_inbox_never_strand_an_unsent_report(monkeypatch, tmp_path):
    inbox = support.SupportInbox(tmp_path / 'support')

    async def scenario(client):
        def unreadable():
            raise PermissionError('synthetic directory enumeration failure')
        async def runner(action, **kwargs):
            with pytest.raises(support.SupportIncidentError) as failure:
                action()
            kwargs['on_settled'](support._OPERATION_FAILED)
            kwargs['on_failure'](failure.value)
            return support._OPERATION_FAILED

        case = build(monkeypatch, client, runner)
        monkeypatch.setattr(support, 'SupportInbox', lambda: inbox)
        monkeypatch.setattr(inbox, '_incident_directories', unreadable)
        client.storage[support.OPERATION_LOCK_KEY] = 'other'
        await case.save()
        assert find(client, 'support-consent-error')[0].text == 'operation_already_running'
        assert not inbox.root.exists()
        del client.storage[support.OPERATION_LOCK_KEY]
        await case.save()
        assert case.state['phase'] == 'editing'
        assert find(client, 'support-save-result')[0].text == 'support_not_saved'
        assert field(client, 'support_actual').value == 'Synthetic actual'
        assert field(client, 'support_actual').enabled
        assert 'readonly' not in field(client, 'support_actual').props
        assert not any(node.value for node in client.elements.values() if isinstance(node, ui.checkbox))
        assert not list(inbox.inbox.iterdir()) and not list((inbox.root / 'staging').iterdir())
    run(monkeypatch, scenario)


def test_capacity_refusal_keeps_an_editable_report_and_needs_new_consent(monkeypatch):
    async def scenario(client):
        attempts = []
        async def runner(action, **kwargs):
            attempts.append(kwargs['operation_reference'])
            if len(attempts) == 1:
                kwargs['on_settled'](support._OPERATION_FAILED)
                kwargs['on_failure'](support.SupportCapacityError('full'))
                return support._OPERATION_FAILED
            result = action()
            kwargs['on_settled'](result)
            return result
        case = build(monkeypatch, client, runner)
        await case.save()
        assert case.state['phase'] == 'editing' and not case.writes
        assert find(client, 'support-save-result')[0].text == 'support_save_full'
        assert not case.notices
        assert field(client, 'support_expected').enabled
        assert field(client, 'support_expected').value == 'Synthetic expected'
        assert find(client, 'preview-support-incident')[0].enabled
        checkbox, = [node for node in client.elements.values() if isinstance(node, ui.checkbox)]
        assert not checkbox.value
        await case.save()
        assert len(attempts) == 1
        handler(client, 'preview-support-incident')()
        checkbox.set_value(True)
        await case.save()
        assert len(set(attempts)) == 2
        assert len(case.writes) == 1 and case.state['phase'] == 'saved'
        assert find(client, 'support-save-result')[0].text == ''
        assert find(client, 'support-incident-id')[0].text == 'INC-20990101-00000001'
        assert not find(client, 'preview-support-incident')[0].visible
        assert find(client, 'new-support-report')[0].visible
        assert not case.notices
    run(monkeypatch, scenario)


def test_save_rechecks_permission_before_dispatch(monkeypatch):
    async def scenario(client):
        case = build(monkeypatch, client)
        def deny(_):
            raise PermissionError('synthetic revoked authority')
        case.context.require = deny
        await case.save()
        assert not case.writes and case.state['phase'] == 'editing'
        assert case.failures and all(cap == Capability.PERSISTENT_WRITE for cap in case.checks)
    run(monkeypatch, scenario)


def test_browser_transfer_blocks_early_preview_and_removed_file_is_not_saved(monkeypatch):
    async def scenario(client):
        case = build(monkeypatch, client, details=True)
        uploader = next(node for node in client.elements.values() if isinstance(node, ui.upload))
        def emit(name):
            next(item for item in uploader._event_listeners.values() if item.type == name).handler()
        emit('start')
        assert not find(client, 'preview-support-incident')[0].enabled
        await case.save()
        assert not case.writes
        async def read():
            return b'synthetic attachment'
        await uploader._upload_handlers[0](SimpleNamespace(file=SimpleNamespace(name='sample.txt', read=read)))
        emit('finish')
        assert find(client, 'preview-support-incident')[0].enabled
        remove = next(e for e in client.elements.values() if getattr(e, 'text', '') == 'support_remove_attachment')
        next(item for item in remove._event_listeners.values() if item.type == 'click').handler()
        handler(client, 'preview-support-incident')()
        checkbox, = [e for e in client.elements.values() if isinstance(e, ui.checkbox)]
        assert not checkbox.value
        checkbox.set_value(True)
        await case.save()
        assert len(case.writes) == 1 and not case.writes[0][1]['attachments']
    run(monkeypatch, scenario)


def test_pending_attachment_must_finish_before_report_capture(monkeypatch):
    async def scenario(client):
        case = build(monkeypatch, client, details=True)
        entered, release = asyncio.Event(), asyncio.Event()
        async def read():
            entered.set()
            await release.wait()
            return b'synthetic attachment'
        uploader = next(node for node in client.elements.values() if isinstance(node, ui.upload))
        uploading = asyncio.create_task(uploader._upload_handlers[0](SimpleNamespace(
            file=SimpleNamespace(name='synthetic.txt', read=read))))
        await asyncio.wait_for(entered.wait(), 2)
        await case.save()
        assert case.state['phase'] == 'editing' and not case.writes
        assert case.notices[-1][0][0] == 'support_upload_pending'
        release.set()
        await uploading
        # Consent to the previous preview cannot cover a later attachment.
        await case.save()
        assert not case.writes
        handler(client, 'preview-support-incident')()
        for node in client.elements.values():
            if isinstance(node, ui.checkbox):
                node.set_value(True)
        await case.save()
        assert len(case.writes) == 1
        assert case.writes[0][1]['attachments'][0].content == b'synthetic attachment'
    run(monkeypatch, scenario)
