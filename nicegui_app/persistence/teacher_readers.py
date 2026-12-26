"""Complete reader current/history/command proof, including removed histories."""
import json
import sqlite3
from datetime import datetime
from nicegui_app.teacher_reader_contract import FIELDS, OPERATION, SCHEMA, SCOPE, canonical, digest, reader_receipt, checked_text
from nicegui_app.member_identity import normalize_member_email, member_subject
from roster_core.command_identity import operation_fingerprint


def _object(value):
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError('Duplicate teacher-reader evidence field.')
            result[key] = item
        return result
    value = json.loads(value, object_pairs_hook=unique,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Invalid number.')))
    if type(value) is not dict:
        raise ValueError('Teacher-reader evidence must be an object.')
    return value


def validate_reader_history(execute):
    currents = {}
    for row in execute(
            'SELECT id,person_id,account_id,email,mailbox_subject,issuer,active,version,command_id '
            'FROM teacher_reader_current ORDER BY id'):
        value = dict(zip(FIELDS, row))
        if value['active'] not in (0, 1) or type(value['version']) is not int or value['version'] < 1:
            raise ValueError('Invalid teacher-reader current state.')
        value['active'] = bool(value['active'])
        if normalize_member_email(value['email']) != value['email'] or member_subject(value['email']) != value['mailbox_subject']:
            raise ValueError('Reader mailbox binding disagrees.')
        currents[value['id']] = value
    commands = {}
    for identity, operation, status, fingerprint, result in execute(
            "SELECT command_id,operation_type,status,request_fingerprint,result_json FROM operation_commands "
            "WHERE operation_type='teacher_reader_changed' OR (operation_type='member_activated' AND status='committed')"):
        receipt = _object(result)
        if operation == OPERATION or 'readerId' in receipt:
            if status != 'committed':
                raise ValueError('Reader command is not committed.')
            commands[identity] = (operation, fingerprint, receipt)
    latest, seen, activated = {}, set(), set()
    for identity, version, command, document, created in execute(
            'SELECT reader_id,version,command_id,document,created_at FROM teacher_reader_revisions ORDER BY reader_id,version'):
        proof = _object(document)
        if set(proof) != {'schema', 'operation', 'before', 'after', 'payload', 'verifiedIdentity'} or proof['schema'] != SCHEMA:
            raise ValueError('Unsupported reader revision evidence.')
        before, after, payload = proof['before'], proof['after'], proof['payload']
        previous = latest.get(identity)
        if (type(after) is not dict or set(after) != set(FIELDS) or after['id'] != identity
                or type(after['active']) is not bool or type(version) is not int
                or version != (previous['version'] if previous else 0) + 1 or type(after['version']) is not int or after['version'] != version
                or after['command_id'] != command or before != previous or command in seen):
            raise ValueError('Reader revision chain disagrees.')
        operation, fingerprint, receipt = commands[command]
        # Earlier sign-in pages bound 'reader' in the command but stored only the
        # actor in the revision. Accept that exact pair without rewriting history.
        matches = operation_fingerprint(operation, payload) == fingerprint
        if not matches and operation == 'member_activated' and type(payload) is dict and set(payload) == {'actor'}:
            matches = operation_fingerprint(operation, {**payload, 'registration': 'reader'}) == fingerprint
        if operation != proof['operation'] or not matches:
            raise ValueError('Reader command binding disagrees.')
        if previous and any(previous[key] != after[key] for key in ('id', 'person_id', 'email', 'mailbox_subject', 'issuer')):
            raise ValueError('Reader identity was silently rebound.')
        if operation == OPERATION:
            if set(payload) != {'review', 'fingerprint', 'confirmed', 'actor'} or payload['confirmed'] is not True:
                raise ValueError('Reader change intent is incomplete.')
            review = payload['review']
            if (type(review) is not dict or set(review) != {'readerId', 'expectedVersion', 'action', 'name', 'email',
                    'targetAccountId', 'reason', 'actorEvidence', 'before'} or digest(review) != payload['fingerprint']
                    or review['readerId'] != identity or type(review['expectedVersion']) is not int or review['expectedVersion'] != version - 1 or review['before'] != before
                    or review['email'] != after['email'] or review['targetAccountId'] != after['account_id']
                    or review['action'] not in ('grant', 'revoke') or after['active'] != (review['action'] == 'grant')
                    or previous and previous['active'] == after['active'] or not previous and not after['active']
                    or proof['verifiedIdentity'] is not None):
                raise ValueError('Reader authority transition is not explicit.')
            checked_text(review['name'], 120)
            checked_text(review['reason'], 1000, required=False)
            if previous and previous['account_id'] != after['account_id']:
                raise ValueError('Reader authority was rebound to another account.')
            actor = review['actorEvidence']
            if (type(actor) is not dict or type(actor.get('globalGrantVersion')) is not int or actor['globalGrantVersion'] < 1
                    or not actor.get('accountId') or receipt != {**reader_receipt(after), 'actorEvidence': actor}):
                raise ValueError('Reader change lacks frozen System Administrator authority.')
        elif operation == 'member_activated':
            verified = proof['verifiedIdentity']
            if (not previous or not previous['active'] or previous['account_id'] is not None or not after['active']
                    or type(after['account_id']) is not str or not after['account_id']
                    or type(verified) is not dict or set(verified) != {'subject', 'issuer', 'providerSubject', 'mailbox', 'loginId'}
                    or verified['issuer'] != after['issuer'] or verified['mailbox'] != after['mailbox_subject']
                    or payload not in ({'actor': verified['subject']},
                                       {'actor': verified['subject'], 'registration': 'reader'})
                    or receipt != {'status': 'active', **reader_receipt(after)}):
                raise ValueError('Reader activation lacks verified identity evidence.')
            activated.add(after['account_id'])
        else:
            raise ValueError('Unsupported reader operation.')
        datetime.fromisoformat(str(created))
        latest[identity] = after
        seen.add(command)
    if latest != currents or seen != set(commands):
        raise ValueError('Reader current state or command history was removed or substituted.')
    accounts = {row[0]: (row[1], row[2]) for row in execute('SELECT id,prefect_id,account_kind FROM member_accounts')}
    for value in currents.values():
        if value['account_id'] is not None and accounts.get(value['account_id'], (None,))[0] != value['person_id']:
            raise ValueError('Reader account binding disagrees.')
    linked = {value['account_id'] for value in currents.values()}
    if any(identity not in linked or identity not in activated for identity, (_, kind) in accounts.items() if kind == 'teacher_reader'):
        raise ValueError('A standalone reader account lacks its complete activation frontier.')


def teacher_readers_are_valid(connection):
    try:
        if any(connection.execute('PRAGMA foreign_key_check(' + name + ')').fetchone()
               for name in ('teacher_reader_current', 'teacher_reader_revisions')):
            return False
        validate_reader_history(connection.execute)
        return True
    except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return False
