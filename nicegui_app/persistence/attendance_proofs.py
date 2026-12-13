"""Read-only SQL reconciliation for readiness, backup and staged restore owners."""
import sqlite3
from nicegui_app.attendance_contract import (CAPABILITY, WRITE_OPERATIONS, SCHEMA,
    POLICY_OPERATION, GRANT_OPERATION, REVIEW_OPERATION, canonical, decode, digest,
    exception_id, integer, policy_document)


def validate_attendance_storage(execute):
    covered = {operation: set() for operation in WRITE_OPERATIONS | {POLICY_OPERATION, GRANT_OPERATION, REVIEW_OPERATION}}
    def receipt(command, operation):
        rows = list(execute('SELECT operation_type,status,result_json FROM operation_commands WHERE command_id=?', (command,)))
        if len(rows) != 1 or rows[0][0] != operation or rows[0][1] != 'committed':
            raise ValueError('Attendance evidence has no matching committed command.')
        covered[operation].add(command)
        return decode(rows[0][2])
    policies = {}
    for revision, raw, command in execute('SELECT revision,document,command_id FROM attendance_policy_revisions ORDER BY revision'):
        integer(revision, minimum=1)
        value = policy_document(decode(raw))
        if revision != len(policies) + 1 or canonical(value) != raw:
            raise ValueError('Attendance policy history is incomplete.')
        result = receipt(command, POLICY_OPERATION)
        if result.get('policyRevision') != revision or result.get('policyDigest') != digest(value):
            raise ValueError('Attendance policy receipt differs.')
        policies[revision] = value
    pointers = list(execute('SELECT id,revision FROM attendance_policy_current'))
    if pointers != ([(1, len(policies))] if policies else []):
        raise ValueError('Attendance policy pointer differs.')
    histories = {}
    for identity, version, publication, published_version, cell, policy_revision, raw, command in execute(
            'SELECT exception_id,version,publication_id,publication_version,cell,policy_revision,document,command_id '
            'FROM attendance_exception_revisions ORDER BY exception_id,version'):
        previous = histories.get(identity)
        value = decode(raw)
        policy = policies.get(policy_revision)
        if (policy is None or canonical(value) != raw or value.get('schema') != SCHEMA
                or type(version) is not int or version != (previous['version'] + 1 if previous else 1)
                or exception_id(publication, published_version, cell) != identity
                or value.get('exceptionId') != identity or value.get('version') != version
                or value.get('previousDigest') != (digest(previous) if previous else None)
                or value.get('policyRevision') != policy_revision or value.get('policyDigest') != digest(policy)
                or value.get('effect') != 'RECORD_ONLY' or value.get('state') not in policy['states']
                or value.get('status') not in ('PENDING_REVIEW', 'RECORDED', 'REVIEWED', 'REJECTED')
                or value.get('target', {}).get('publicationId') != publication
                or value['target'].get('publicationVersion') != published_version or value['target'].get('cell') != cell):
            raise ValueError('Attendance revision chain differs.')
        operation = REVIEW_OPERATION if value.get('action') == 'REVIEW' else (
            'attendance_exception_recorded' if previous is None else 'attendance_exception_corrected')
        result = receipt(command, operation)
        if result.get('exceptionId') != identity or result.get('version') != version or result.get('revisionDigest') != digest(value):
            raise ValueError('Attendance revision command receipt differs.')
        histories[identity] = value
    pointers = {identity: version for identity, version in execute(
        'SELECT exception_id,version FROM attendance_exception_current ORDER BY exception_id')}
    if pointers != {identity: value['version'] for identity, value in histories.items()}:
        raise ValueError('Attendance current pointer differs.')
    grants = {}
    for target, raw, command in execute('SELECT target_account_id,evidence,command_id FROM identity_security_events '
            "WHERE kind='attendance_capability_changed' ORDER BY sequence"):
        evidence = decode(raw)
        after = evidence.get('after', {})
        prior = grants.get(target)
        if (set(after) != {'accountId', 'capability', 'active', 'version'}
                or after['accountId'] != target or after['capability'] != CAPABILITY or type(after['active']) is not bool
                or type(after['version']) is not int or after['version'] != (prior['version'] + 1 if prior else 1)
                or receipt(command, GRANT_OPERATION).get('attendanceGrant') != after):
            raise ValueError('Attendance grant history differs.')
        if after['active'] and evidence.get('policyRevision') not in policies:
            raise ValueError('An attendance grant policy is missing from this recovery baseline.')
        grants[target] = {**after, 'command': command}
    observed = {}
    for account, active, version, command in execute("SELECT account_id,active,version,command_id FROM global_grants WHERE grant='teacher_attendance_exception'"):
        if active not in (0, 1) or type(version) is not int:
            raise ValueError('Invalid attendance grant state.')
        observed[account] = {'accountId': account, 'capability': CAPABILITY,
            'active': bool(active), 'version': version, 'command': command}
    if observed != grants:
        raise ValueError('Attendance grant frontier differs.')
    # A removed whole chain or tail must not disappear merely because all
    # remaining rows are internally consistent. Commands remain independent
    # committed anchors, including the latest grant revocation.
    actual = {operation: set() for operation in covered}
    for command, operation in execute(
            'SELECT command_id,operation_type FROM operation_commands '
            "WHERE status='committed' AND operation_type IN (?,?,?,?,?)", tuple(covered)):
        actual[operation].add(command)
    if actual != covered:
        raise ValueError('Committed attendance commands lack exact policy, revision or security evidence.')


def attendance_storage_is_valid(connection):
    try:
        validate_attendance_storage(connection.execute)
        return True
    except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return False
