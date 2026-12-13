"""Closed data contract shared by the fixed local operation owners.

This module grants no task, filesystem, database or Production authority.
"""
from __future__ import annotations
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import time

SCHEMA = 'service-weave.local-installed-operation/1'
HOST = Path('C:/ExampleRosterHost/local-release')
PROTECTED_MAINTENANCE = Path('C:/Program Files/ServiceWeave/Maintenance')
CONTRACT_PATH = HOST / 'local-delivery-contract.json'
TASK = 'ServiceWeave Local Release'
SERVICE = 'SingYinRosterSvc'
CONTROL_PATH = '/__local_operations'
APP_ACTIONS = ('observe', 'checkpoint', 'quiesce-and-shutdown', 'restore-latest-and-shutdown')
OPERATIONS = ('start', 'role-journeys', 'stop', 'restart', 'update', 'restore')
BOOTSTRAP = "import sys; sys.path.insert(0, sys.argv[1]); from nicegui_app.local_delivery import main; raise SystemExit(main(['--contract', sys.argv[2]]))"
SOURCE_FILES = (
    'scripts/local_installed_contract.py', 'scripts/local_installed_operations.py',
    'scripts/local_installed_operation_consumer.py', 'scripts/windows_local_operations.ps1',
    'scripts/local_task_security.py', 'scripts/local_code_update.py',
    'scripts/local_process_closure.py',
    'scripts/windows_local_release.py', 'scripts/windows_local_release.ps1',
    'scripts/windows_installer_bootstrap.ps1', 'scripts/register_windows_startup_task.ps1',
    'scripts/local_release_host_observer.ps1','scripts/windows_local_base_materials.psm1',
    'nicegui_app/services/local_operations.py', 'nicegui_app/local_delivery_runtime.py',
    'nicegui_app/services/maintenance.py','nicegui_app/services/workflow_parts/recovery.py',
    'scripts/verification_process.py','scripts/qualified_toolchain.py','scripts/verification_profile.py',
    'scripts/windows_host_common.ps1',
)
MUTATION_BODY_FIELDS = ('schema', 'action', 'nonce', 'issuedAt', 'expiresAt',
    'contractSha256', 'sourceFingerprint', 'pid')


def require(condition, message):
    if not condition:
        raise ValueError('Installed local operation: ' + message)


def exact(value, fields):
    require(type(value) is dict and set(value) == set(fields), 'unknown or missing fields')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def sha(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(65536), b''):
            result.update(block)
    return result.hexdigest()


def hex_value(value, length=64):
    require(type(value) is str and re.fullmatch('[0-9a-f]{' + str(length) + '}', value) is not None,
        'invalid immutable identity')
    return value


def protected_transition_root(head, nonce):
    """The protected predecessor owns every privileged transition output."""
    return PROTECTED_MAINTENANCE / hex_value(head, 40) / ('transition-' + hex_value(nonce, 32))


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'duplicate JSON field')
        result[key] = value
    return result


def decode(raw, *, limit=1024 * 1024):
    require(type(raw) is bytes and len(raw) <= limit, 'bounded JSON bytes required')
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))


def physical(path, *, exists=True, file=False):
    path = Path(path)
    require(path.is_absolute() and re.fullmatch('[A-Za-z]:', path.drive) is not None
        and '..' not in path.parts and path == path.resolve(), 'ordinary canonical local path required')
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        require(not part.is_symlink() and not getattr(info, 'st_file_attributes', 0) & 0x400,
            'reparse path refused')
    require(not exists or path.exists(), 'missing fixed input')
    if exists and file:
        info = path.stat()
        require(path.is_file() and info.st_nlink == 1, 'ordinary single-link file required')
    return path


def read(path, *, limit=32 * 1024 * 1024):
    path = physical(path, file=True)
    require(path.stat().st_size <= limit, 'input size bound exceeded')
    return decode(path.read_bytes(), limit=limit)


def write_new(path, value):
    path = physical(path, exists=False)
    raw = canonical(value).encode('utf-8')
    require(len(raw) <= 1024 * 1024, 'output size bound exceeded')
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def key(secret):
    require(type(secret) is bytes and len(secret) == 64, 'original protected local secret required')
    return hmac.new(secret, b'service-weave.local-installed-operations.v1', hashlib.sha256).digest()


def signed(value, secret, *, purpose):
    require(purpose in ('request', 'receipt'), 'unknown operation MAC purpose')
    return hmac.new(key(secret), purpose.encode('ascii') + b'\0' + canonical(value).encode('utf-8'),
        hashlib.sha256).hexdigest()


def sealed(value, secret):
    return {'value': value, 'mac': signed(value, secret, purpose='receipt')}


def unseal(document, secret):
    exact(document, ('value', 'mac'))
    hex_value(document['mac'])
    require(hmac.compare_digest(document['mac'], signed(document['value'], secret, purpose='receipt')),
        'original operation receipt MAC differs')
    return document['value']


def app_request(value, contract, *, now=None):
    exact(value, MUTATION_BODY_FIELDS)
    require(value['schema'] == SCHEMA and value['action'] in APP_ACTIONS,
        'unknown local host capability')
    hex_value(value['nonce'], 32)
    hex_value(value['contractSha256'])
    hex_value(value['sourceFingerprint'])
    require(type(value['issuedAt']) is int and type(value['expiresAt']) is int
        and 0 < value['expiresAt'] - value['issuedAt'] <= 60,
        'bounded host-capability lifetime required')
    now = int(time.time()) if now is None else now
    require(type(now) is int and value['issuedAt'] - 2 <= now < value['expiresAt'],
        'expired or future local host capability')
    require(type(value['pid']) is int and value['pid'] > 0
        and value['sourceFingerprint'] == contract['source']['fingerprint'],
        'different process or source capability')
    return value


def operation_root(nonce, *, exists=True):
    return physical(HOST / 'evidence/operations' / hex_value(nonce, 32), exists=exists)


def app_receipt_path(contract, nonce):
    return physical(Path(contract['supportDirectory']) / 'local-operations' /
        (hex_value(nonce, 32) + '.json'), exists=False)


def task_argv(bundle):
    bundle = physical(bundle)
    require(bundle.parent == HOST / 'releases', 'fixed installed bundle allocation required')
    return [str(bundle / '.venv/Scripts/python.exe'), '-I', '-S', '-B', '-X', 'utf8', '-c',
        BOOTSTRAP, str(bundle), str(CONTRACT_PATH)]


def source_bindings(source, *, legacy=False):
    source = physical(source)
    # Only an independently bound predecessor source manifest can select this
    # retained legacy shape. New owners always bind the new relation helper.
    names=tuple(name for name in SOURCE_FILES if not (legacy and name=='scripts/local_code_update.py'))
    return {name: sha(physical(source / name, file=True)) for name in names}


def local_contract_shape(contract):
    require(type(contract) is dict and contract.get('schemaVersion') == 1
        and type(contract.get('schemaVersion')) is int and contract.get('role') == 'LOCAL_RELEASE'
        and contract.get('profile') == 'local-delivery' and contract.get('syntheticOnly') is True
        and contract.get('externalDelivery') is False and contract.get('host') == '127.0.0.1'
        and type(contract.get('port')) is int and 8081 <= contract['port'] <= 8089
        and contract.get('runtimeUser') == SERVICE and contract.get('taskName') == TASK
        and contract.get('runtimeSid') != contract.get('operatorSid'), 'fixed local application role required')
    require(Path(contract['databasePath']) == HOST / 'data/runtime/local-synthetic.sqlite3'
        and Path(contract['backupDirectory']) == HOST / 'data/backups'
        and Path(contract['supportDirectory']) == HOST / 'data/support'
        and Path(contract['secretDirectory']) == HOST / 'data/secrets', 'wrong fixed mutable allocation')
    require(Path(contract['bundleRoot']).parent == HOST / 'releases', 'wrong fixed bundle root')
    return contract


def compare_preserved(before, after, *, restore=False):
    """Current facts/authority cannot regress; audit grows during real restore."""
    for name in ('counts', 'content', 'securityDigest', 'lifecycleDigest', 'attendance'):
        require(before[name] == after[name], 'current durable ' + name + ' changed across maintenance')
    require(type(before['auditCount']) is int and type(after['auditCount']) is int
        and after['auditCount'] >= before['auditCount'] + int(restore), 'restore/audit continuity differs')
    now = after['observedAt']
    current = {row['sessionDigest']: row for row in after['revocations']}
    require(len(current) == len(after['revocations']), 'duplicate durable session denial')
    for row in before['revocations']:
        if row['expiresAt'] > now:
            require(current.get(row['sessionDigest']) == row, 'current session denial disappeared')
    return True
