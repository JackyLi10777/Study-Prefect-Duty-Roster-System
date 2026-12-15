"""Local host maintenance seam, installed only after the real M4 Svc check.

Current Head authority and a protected host capability are both required. The
three closed actions never accept a path, command, snapshot or role argument.
"""
from __future__ import annotations
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import hashlib
import hmac
import os
from pathlib import Path
import re
import threading
import time

from scripts.local_installed_contract import (APP_ACTIONS, CONTROL_PATH, CONTRACT_PATH,
    SCHEMA, app_receipt_path, app_request, canonical, decode, digest, exact, hex_value,
    local_contract_shape, physical, read, require, sealed, sha, signed, unseal, write_new,
    compare_preserved)


def _values(value):
    if value is None or type(value) in (str, int, bool, float):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if type(value) is bytes:
        return {'bytesSha256': hashlib.sha256(value).hexdigest(), 'bytes': len(value)}
    if type(value) in (list, tuple):
        return [_values(item) for item in value]
    if type(value) is dict:
        return {str(name): _values(item) for name, item in value.items()}
    raise ValueError('Unexpected private recovery evidence type')


def recovery_authority(session, *, observed_at):
    from nicegui_app.persistence.data_lifecycle import capture_frontier
    from nicegui_app.persistence.member_sessions import active_revocations
    from nicegui_app.services.identity_recovery import capture_security

    # Both receipts and backup readback use the same observation time for the
    # detached SMTP-attempt projection.
    clock = session.info.get('member_utc_clock')
    utc = datetime.fromtimestamp(observed_at, timezone.utc).replace(tzinfo=None)
    session.info['member_utc_clock'] = lambda: utc
    try:
        security = capture_security(session)
        # Compare durable terms and logins across observations, including midnight.
        # Restore checks retain both clock fields in their own capture.
        del security["head_utc"], security["head_day"]
    finally:
        if clock is None:
            session.info.pop('member_utc_clock')
        else:
            session.info['member_utc_clock'] = clock
    frontier = capture_frontier(session)
    revocations = active_revocations(session, now=observed_at)
    return {'securityDigest': digest(_values(security)), 'lifecycleDigest': digest(_values(frontier)),
        'revocations': [{'sessionDigest': entry.session_digest, 'expiresAt': entry.expires_at,
            'revokedAt': entry.revoked_at} for entry in revocations]}


def attendance_state(session):
    """Same exception/policy projection for checkpoints and stopped readback."""
    from nicegui_app.persistence.attendance_models import (AttendancePolicyRevisionRecord,
        AttendancePolicyCurrentRecord, AttendanceExceptionRevisionRecord, AttendanceExceptionCurrentRecord)
    from sqlalchemy import select
    attendance = {}
    for model in (AttendancePolicyRevisionRecord, AttendancePolicyCurrentRecord,
            AttendanceExceptionRevisionRecord, AttendanceExceptionCurrentRecord):
        rows = session.scalars(select(model).order_by(*model.__table__.primary_key.columns)).all()
        values = [_values({column.name: getattr(row, column.name) for column in model.__table__.columns})
            for row in rows]
        attendance[model.__tablename__] = {'rows': len(values), 'digest': digest(values)}
    return attendance


def private_state(workflow):
    """Existing owners validate; only bounded private comparison digests leave."""
    from nicegui_app.persistence.recovery_evidence import operational_snapshot
    from nicegui_app.services.attendance_exceptions import validate_storage
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        workflow._assert_fairness_reconciled(session)
        validate_storage(session)
        observed_at = int(time.time())
        authority = recovery_authority(session, observed_at=observed_at)
        attendance = attendance_state(session)
    counts, content, audit_count = operational_snapshot(workflow.database_path)
    return {'observedAt': observed_at, 'counts': counts, 'content': content, 'auditCount': audit_count,
        'attendance': attendance, **authority}


def loaded_runtime(contract):
    """Actual loaded native module paths, compared to the already bound policy."""
    import ctypes as C
    from ctypes import wintypes as W
    import _ssl
    import sys
    policy = read(Path(contract['bundleRoot']) / 'scripts/toolchain_policy.json')
    require(sha(Path(contract['bundleRoot']) / 'scripts/toolchain_policy.json') == contract['policySha256'],
        'actual loaded runtime policy changed')
    base = Path('C:/ExampleRosterHost/local-release/runtime/base')
    kernel = C.WinDLL('C:\\Windows\\System32\\kernel32.dll', use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [W.LPCWSTR]
    kernel.GetModuleHandleW.restype = W.HMODULE
    kernel.GetModuleFileNameW.argtypes = [W.HMODULE, W.LPWSTR, W.DWORD]
    kernel.GetModuleFileNameW.restype = W.DWORD
    result = []
    for row in policy['nativeRuntime']['modules']:
        handle = kernel.GetModuleHandleW(row['module'])
        require(bool(handle), 'bound native runtime module is not loaded')
        name = C.create_unicode_buffer(32768)
        count = kernel.GetModuleFileNameW(handle, name, len(name))
        require(0 < count < len(name), 'actual native module path unavailable')
        path = physical(name.value, file=True)
        require(path == base / row['relativePath'] and sha(path) == row['sha256'],
            'loaded native module differs from protected base')
        result.append({'module': row['module'], 'path': str(path), 'sha256': row['sha256']})
    return {'executable': sys.executable, 'baseExecutable': sys._base_executable,
        'sslModule': str(physical(_ssl.__file__, file=True)), 'modules': result}


class LocalOperations:
    def __init__(self, *, contract, secret, workflow, provider, registry, shutdown):
        from scripts.windows_local_release import verify_local_application_contract
        require(verify_local_application_contract(CONTRACT_PATH) == contract,
            'actual dedicated-Svc application admission required before operations registration')
        self.contract = local_contract_shape(contract)
        self.secret, self.workflow, self.provider, self.shutdown = secret, workflow, provider, shutdown
        self.registry = registry
        self.directory = physical(Path(contract['supportDirectory']) / 'local-operations', exists=False)
        self.directory.mkdir(exist_ok=True)
        physical(self.directory)
        entries = list(self.directory.iterdir())
        require(len(entries) <= 256, 'retained local-operation receipt bound exceeded')
        for path in entries:
            if re.fullmatch(r'[0-9a-f]{32}', path.name) is not None:
                physical(path)
                require(path.is_dir() and path.with_suffix('.json').is_file(),
                    'partial Demo checkpoint requires recovery review')
                completed = unseal(read(path.with_suffix('.json')), secret)
                demo = completed['state']['demoEvidence']
                require(Path(demo['manifest']) == path / 'demo/manifest.json'
                    and sha(demo['manifest']) == demo['manifestSha256'], 'retained Demo checkpoint changed')
                continue
            physical(path, file=True)
            require(re.fullmatch(r'[0-9a-f]{32}(?:\.intent)?\.json', path.name) is not None,
                'unknown operation artifact retained')
            if path.name.endswith('.intent.json'):
                final = path.with_name(path.name.replace('.intent.json', '.json'))
                require(final.exists(), 'unresolved original operation requires recovery review')
                original = read(path)
                exact(original, ('schema', 'requestDigest', 'request'))
                completed = unseal(read(final, limit=1024 * 1024), secret)
                require(original['schema'] == SCHEMA and original['requestDigest'] == digest(original['request'])
                    and completed['requestDigest'] == original['requestDigest']
                    and completed['request'] == original['request']
                    and completed['request']['nonce'] == path.name[:32], 'original operation chain differs')
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='local-operation-owner')
        self.lock = threading.Lock()
        self.running = False
        self.access_closed = False
        self.context = None
        self._shutdown_nonces = set()

    def _head(self, cookie):
        from nicegui_app.services.member_authorization import resolve_actor
        row = self.provider.active(cookie)
        require(row.role == 'head', 'a current Head and the host capability are both required')
        principal = self.provider.principal(row, 'POST', CONTROL_PATH)
        with self.workflow._session() as session:
            actor = resolve_actor(session, principal, system_admin=True, require_team=False)
            return actor.evidence()

    def _identity(self):
        from scripts.local_release_evidence import capture_installed_identity
        return capture_installed_identity(CONTRACT_PATH)

    def _perform(self, value, cookie):
        path = app_receipt_path(self.contract, value['nonce'])
        intent = path.with_name(value['nonce'] + '.intent.json')
        self._head(cookie)
        if path.exists():
            result = unseal(read(path, limit=1024 * 1024), self.secret)
            require(result['requestDigest'] == digest(value), 'nonce belongs to a different original operation')
            return result
        require(self.context is None, 'an admitted quiesce is still holding its original write fence')
        write_new(intent, {'schema': SCHEMA, 'requestDigest': digest(value), 'request': value})
        entered = False
        try:
            app_request(value, self.contract)
            actor = self._head(cookie)
            result = {'schema': SCHEMA, 'requestDigest': digest(value), 'request': value,
                'pid': os.getpid(), 'contractSha256': sha(CONTRACT_PATH), 'actor': actor,
                'identity': self._identity(), 'loadedRuntime': loaded_runtime(self.contract)}
            if value['action'] != 'observe':
                self.access_closed = True
                self.context = self.workflow.maintenance.local_installed_maintenance()
                self.context.__enter__()
                entered = True
                # Same maintenance-owner thread can resolve the current grant.
                # A revocation that won before the fence is not bypassed.
                result['actor'] = self._head(cookie)
                purpose = 'release_update' if value['action'] != 'checkpoint' else 'candidate_readiness'
                snapshot = self.workflow.create_verified_maintenance_backup(purpose=purpose)
                verified = self.workflow.verify_backup(snapshot)
                require(verified.get('valid') is True and verified.get('integrity') == 'ok',
                    'actual maintenance snapshot verification failed')
                result['protection'] = {'path': str(snapshot), 'sha256': verified['sha256'],
                    'manifest': str(snapshot.with_suffix('.manifest.json')),
                    'manifestSha256': sha(snapshot.with_suffix('.manifest.json')),
                    'revision': verified['schemaRevision'], 'purpose': purpose}
                result['state'] = private_state(self.workflow)
                # Demo databases are separate real synthetic command owners.
                # Capture before their normal close/purge, using their original
                # leases rather than substituting this Head identity.
                evidence = physical(self.directory / value['nonce'], exists=False)
                evidence.mkdir()
                result['state']['demoEvidence'] = self.registry.capture_and_close_for_local_acceptance(
                    evidence / 'demo', value['nonce'])
                if value['action'] == 'restore-latest-and-shutdown':
                    # Supported rehearsal is ONLY the just-protected latest
                    # same-schema state, under one uninterrupted write fence.
                    restored = self.workflow.restore_backup(snapshot, expected_sha256=verified['sha256'])
                    after = private_state(self.workflow)
                    compare_preserved(result['state'], after, restore=True)
                    pre_restore = Path(restored['preRestoreBackup'])
                    pre_verified = self.workflow.verify_backup(pre_restore)
                    require(pre_verified.get('valid') is True and pre_verified.get('integrity') == 'ok',
                        'pre-restore protection could not be verified')
                    final = Path(restored['restoredBackup'])
                    final_verified = self.workflow.verify_backup(final)
                    require(final_verified.get('valid') is True and final_verified.get('integrity') == 'ok',
                        'restored latest state did not produce a verified protection')
                    result['restore'] = {'case': 'latest-snapshot-same-schema-only',
                        'restoredFrom': str(restored['restoredFrom']),
                        'preRestoreBackup': str(pre_restore),
                        'preRestoreProtection': {
                            'path': str(pre_restore), 'sha256': pre_verified['sha256'],
                            'manifest': str(pre_restore.with_suffix('.manifest.json')),
                            'manifestSha256': sha(pre_restore.with_suffix('.manifest.json')),
                            'revision': pre_verified['schemaRevision'],
                        },
                        'restoredBackup': str(final), 'restoredSha256': final_verified['sha256'],
                        'manifest': str(final.with_suffix('.manifest.json')),
                        'manifestSha256': sha(final.with_suffix('.manifest.json')),
                        'stateAfter': after}
            else:
                result['protection'] = None
                result['state'] = private_state(self.workflow)
            write_new(path, sealed(result, self.secret))
            if value['action'] == 'checkpoint':
                self.context.__exit__(None, None, None)
                self.context = None
                self.access_closed = False
            return result
        except BaseException:
            self.access_closed = True
            if entered:
                self.workflow.maintenance.require_recovery_review(reason_code='local_operation_failed')
                self.context.__exit__(None, None, None)
                self.context = None
            else:
                self.context = None
                self.workflow.maintenance.require_startup_recovery_review(reason_code='local_operation_unknown')
            raise

    async def invoke(self, value, signature, cookie):
        app_request(value, self.contract)
        require(value['contractSha256'] == sha(CONTRACT_PATH) and value['pid'] == os.getpid(),
            'host capability is for another contract/process')
        hex_value(signature)
        require(hmac.compare_digest(signature, signed(value, self.secret, purpose='request')),
            'protected host capability refused')
        # Authorization precedes queue admission and every original-result read.
        await asyncio.to_thread(self._head, cookie)
        with self.lock:
            require(not self.running, 'an original local operation is still settling')
            self.running = True
        loop = asyncio.get_running_loop()
        abandoned = False
        released = False
        try:
            future = loop.run_in_executor(self.executor, self._perform, value, cookie)
        except BaseException:
            with self.lock:
                self.running = False
            raise
        def completed(done):
            nonlocal released
            # Only the real worker completion releases its busy reservation.
            # A second callback on the cancellation/completion race must not
            # release a newer operation's reservation.
            if not released:
                with self.lock:
                    self.running = False
                released = True
            if abandoned:
                try:
                    result = done.result()
                except BaseException:
                    return  # Failed/uncommitted work cannot become shutdown success.
                require(result['request'] == value and result['requestDigest'] == digest(value),
                    'original completed worker result differs')
                self.schedule_committed_shutdown(result)
        future.add_done_callback(completed)
        try:
            # Cancelling the ASGI waiter must not cancel the asyncio wrapper
            # around a still-running executor operation or lose its result.
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            abandoned = True
            if future.done():
                completed(future)
            raise

    def schedule_committed_shutdown(self, result):
        """Only an internal successful _perform result reaches this boundary.

        _perform returns these closed actions only after their original sealed
        result was fsynced (or independently unsealed on exact replay). This is
        never a route accepting a caller success flag or arbitrary result.
        """
        request = result['request']
        if request['action'] not in ('quiesce-and-shutdown', 'restore-latest-and-shutdown'):
            return False
        require(result['requestDigest'] == digest(request), 'original shutdown result differs')
        nonce = hex_value(request['nonce'], 32)
        loop = asyncio.get_running_loop()
        with self.lock:
            if nonce in self._shutdown_nonces:
                return False
            require(len(self._shutdown_nonces) < 256, 'owned shutdown result bound exceeded')
            self._shutdown_nonces.add(nonce)
        loop.call_soon(self.shutdown)
        return True

    def close(self):
        def release():
            if self.context is not None:
                self.context.__exit__(None, None, None)
                self.context = None
        self.executor.submit(release).result(timeout=35)
        self.executor.shutdown(wait=True, cancel_futures=True)


class LocalOperationsMiddleware:
    """Own fixed boundary outside role selection; no cookie-only host action."""
    def __init__(self, app, *, owner):
        self.app, self.owner = app, owner

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('path') != CONTROL_PATH:
            if self.owner.access_closed and scope['type'] in ('http', 'websocket'):
                if scope['type'] == 'websocket':
                    return await send({'type': 'websocket.close', 'code': 1012})
                if scope.get('path') not in ('/healthz', '/readyz'):
                    return await self._reply(send, 503, {'error': 'Owned maintenance is in progress.'})
            return await self.app(scope, receive, send)
        try:
            from nicegui_app.local_identity_provider import _cookies, COOKIE
            pairs = [(key.decode('latin1').lower(), value.decode('latin1')) for key, value in scope.get('headers', ())]
            require(len(pairs) <= 64 and not scope.get('query_string'), 'fixed host-operation route required')
            for name in ('host', 'origin', 'cookie', 'content-type', 'sec-fetch-site', 'x-service-weave-host-capability'):
                require(sum(key == name for key, _ in pairs) <= 1, 'ambiguous host-operation header')
            require(not any(key in ('forwarded', 'x-real-ip', 'x-sing-yin-origin-principal')
                or key.startswith(('x-forwarded-', 'cf-')) for key, _ in pairs), 'proxy/principal input refused')
            headers = dict(pairs)
            require(scope.get('method') == 'POST' and scope.get('client', (None,))[0] == '127.0.0.1'
                and headers.get('host') == self.owner.provider.host
                and headers.get('origin') == self.owner.provider.origin
                and headers.get('sec-fetch-site') in (None, 'none', 'same-origin')
                and headers.get('content-type') == 'application/json', 'fixed same-origin loopback operation required')
            body = bytearray()
            async with asyncio.timeout(5):
                while True:
                    message = await receive()
                    require(message['type'] == 'http.request', 'incomplete host operation')
                    body.extend(message.get('body', b''))
                    require(len(body) <= 2048, 'host operation body limit')
                    if not message.get('more_body', False):
                        break
            value = decode(bytes(body), limit=2048)
            result = await self.owner.invoke(value, headers.get('x-service-weave-host-capability', ''),
                _cookies(headers).get(COOKIE, ''))
        except (OSError, ValueError, RuntimeError, PermissionError, TimeoutError):
            return await self._reply(send, 503, {'error': 'Local operation refused or outcome unknown; inspect its original receipt.'})
        try:
            async def guarded_send(message):
                if message['type'] in ('http.response.start','http.response.body'):
                    # Same maintenance-owner executor can read current grants
                    # while its own quiesce fence is held. Never forward late
                    # private receipt bytes after the Head session ends.
                    try:
                        await asyncio.get_running_loop().run_in_executor(self.owner.executor,
                            self.owner._head,_cookies(headers).get(COOKIE,''))
                    except Exception as error:
                        raise RuntimeError('The original local host authority ended.') from error
                await send(message)
            await self._reply(guarded_send, 200, {'schema': SCHEMA, 'receipt': sealed(result, self.owner.secret)})
        finally:
            # A lost response cannot cancel the already committed quiesce. The
            # protected original receipt and actual task closure resolve it.
            if value['action'] in ('quiesce-and-shutdown', 'restore-latest-and-shutdown'):
                self.owner.schedule_committed_shutdown(result)

    @staticmethod
    async def _reply(send, status, value):
        raw = canonical(value).encode('utf-8')
        await send({'type': 'http.response.start', 'status': status,
            'headers': [(b'content-type', b'application/json'), (b'cache-control', b'no-store'),
                (b'content-length', str(len(raw)).encode('ascii'))]})
        await send({'type': 'http.response.body', 'body': raw})
