"""Read-only questionnaire chain, pointer and command evidence validation."""
from datetime import datetime
import json
import sqlite3

from roster_core.command_identity import operation_fingerprint
from roster_core.availability_collection_types import (
    CollectionContext, DEFINITION_VERSION, ResponseInput, encode_response,
)

TABLES = frozenset({'availability_collection_revisions', 'availability_collection_current',
    'availability_response_revisions', 'availability_response_current', 'availability_applications'})
OPERATIONS = ('availability_collection_created', 'availability_collection_open_changed', 'availability_response_submitted')
DAYS = ('MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _json(raw):
    value = json.loads(raw)
    if type(value) is not dict or canonical(value) != raw:
        raise ValueError('Noncanonical evidence')
    return value


def _rows(connection, query, params=()):
    cursor = connection.execute(query, params)
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _time(value):
    # SQLite stores the existing DateTime owner's UTC-naive wall representation.
    return datetime.fromisoformat(value).replace(tzinfo=None).isoformat()


def collection_records_are_valid(connection: sqlite3.Connection) -> bool:
    try:
        from nicegui_app.persistence.questionnaire_applications import application_receipt, applications_are_valid
        # This is a proof over the caller's consistent snapshot, not a repair.
        for table in sorted(TABLES):
            if connection.execute(f'PRAGMA foreign_key_check({table})').fetchone():
                return False
        commands = {r['command_id']: r for r in _rows(connection,
            'SELECT * FROM operation_commands WHERE status=? AND operation_type IN (?,?,?)', ('committed', *OPERATIONS))}
        seen = set()

        def command_for(row, operation, *, erased_proof=None):
            command = commands.get(row['command_id'])
            if command is None or row['command_id'] in seen or command['operation_type'] != operation:
                raise ValueError('Command/revision association differs')
            seen.add(row['command_id'])
            if erased_proof is None:
                payload = _json(row['intent_evidence'])
                if 'actor' in payload or not row['actor_subject']:
                    raise ValueError('Invalid actor evidence')
                if operation_fingerprint(operation, {**payload, 'actor': row['actor_subject']}) != command['request_fingerprint']:
                    raise ValueError('Fingerprint differs')
            else:
                # Distinct attested erasure proof, not a fabricated answer or
                # exemption from command/revision/actor/pointer association.
                payload = None
                if command['request_fingerprint'] != erased_proof['originalCommandFingerprint'] or not row['actor_subject']:
                    raise ValueError('Disposed original fingerprint differs')
            receipt = _json(command['result_json'])
            actor = receipt['actorEvidence']
            if type(actor) is not dict or actor['accountId'] != row['actor_account_id']:
                raise ValueError('Actor differs')
            if receipt['collectionId'] != row['collection_id']:
                raise ValueError('Collection differs')
            return payload, receipt

        collections, scope, collection_rows = {}, {}, {}
        for row in _rows(connection, 'SELECT * FROM availability_collection_revisions ORDER BY collection_id,version'):
            key, version = row['collection_id'], row['version']
            if type(row['is_open']) is not int or row['is_open'] not in (0, 1):
                return False
            CollectionContext(key, version, row['year_start'], bool(row['is_open']))
            if version != collections.get(key, 0) + 1:
                return False
            shape = (row['team_id'], row['year_start'], row['definition_version'], row['limit_codepoints'])
            if shape != ('study_prefects', row['year_start'], DEFINITION_VERSION, 1000) or shape != scope.get(key, shape):
                return False
            scope[key] = shape
            collections[key] = version
            collection_rows[key, version] = row
            payload, receipt = command_for(row, OPERATIONS[0] if version == 1 else OPERATIONS[1])
            expected = {'yearStart': row['year_start']} if version == 1 else {
                'collectionId': key, 'expectedVersion': version - 1, 'isOpen': bool(row['is_open'])}
            if canonical(payload) != canonical(expected) or (version == 1 and row['is_open'] != 0):
                return False
            result = {'collectionId': key, 'collectionVersion': version, 'yearStart': row['year_start'],
                'isOpen': bool(row['is_open']), 'actorEvidence': receipt['actorEvidence']}
            if canonical(receipt) != canonical(result):
                return False
        current = {}
        for row in _rows(connection, 'SELECT * FROM availability_collection_current'):
            key = row['collection_id']
            if key not in scope or (row['team_id'], row['year_start']) != scope[key][:2]:
                return False
            current[key] = row['current_version']
        if current != collections:
            return False

        responses, memberships = {}, {}
        erased_frontier_checked = False
        for row in _rows(connection, 'SELECT * FROM availability_response_revisions ORDER BY collection_id,person_id,revision'):
            key = row['collection_id'], row['person_id']
            if type(row['revision']) is not int or row['revision'] != responses.get(key, 0) + 1:
                return False
            responses[key] = row['revision']
            if row['membership_id'] != memberships.setdefault(key, row['membership_id']):
                return False
            definition = collection_rows.get((row['collection_id'], row['collection_version']))
            if not definition or row['definition_version'] != definition['definition_version'] or not definition['is_open']:
                return False
            member = connection.execute('SELECT team_id,year_start FROM team_memberships WHERE membership_id=? AND person_id=?',
                (row['membership_id'], row['person_id'])).fetchone()
            if not member or tuple(member) != (definition['team_id'], definition['year_start']):
                return False
            if (row['origin'] not in ('website', 'historical') or row['first_ever'] not in (None, 0, 1)
                    or row['origin'] == 'website' and row['first_ever'] is None
                    or type(row['weekday_mask']) is not int or not 0 <= row['weekday_mask'] <= 31):
                return False
            erased = row.get('content_state', 'retained') == 'erased'
            if row.get('content_state','retained') not in ('retained','erased'):
                return False
            erased_proof = None
            if erased:
                from nicegui_app.persistence.data_lifecycle import response_proof,validate_lifecycle_storage
                if not erased_frontier_checked:
                    validate_lifecycle_storage(connection,verify_erased=False)
                    erased_frontier_checked = True
                erased_proof = response_proof(connection,row,frontier_validated=True)
                value = None
            else:
                value = ResponseInput(row['answer_kind'], tuple(d for i, d in enumerate(DAYS) if row['weekday_mask'] & (1 << i)),
                    row['explanation'], bool(row['first_ever']))
            if (value is not None and value.explanation != row['explanation']) or row['person_version'] < 1 or row['membership_version'] < 1:
                return False
            payload, receipt = command_for(row, OPERATIONS[2], erased_proof=erased_proof)
            identity = {'personId': row['person_id'], 'personVersion': row['person_version'],
                'membershipId': row['membership_id'], 'membershipVersion': row['membership_version'],
                'displayName': row['name_snapshot'], 'className': row['class_snapshot']}
            if not erased:
                answer = encode_response(value)
                if row['first_ever'] is None:
                    answer['firstEver'] = None  # Historical unknown is never silently converted to No.
                expected = {'collectionId': row['collection_id'], 'expectedCollectionVersion': row['collection_version'],
                    'expectedResponseRevision': row['revision'] - 1, 'identity': identity,
                    'definitionVersion': DEFINITION_VERSION, 'response': answer}
                if canonical(payload) != canonical(expected):
                    return False
            actor = receipt['actorEvidence']
            result = {'collectionId': row['collection_id'], 'personId': row['person_id'], 'membershipId': row['membership_id'],
                'responseRevision': row['revision'], 'definitionVersion': DEFINITION_VERSION,
                'receivedAt': receipt['receivedAt'], 'needsClarification': receipt['needsClarification'] if erased else row['answer_kind'] == 'none_available',
                'committed': True, 'actorEvidence': actor}
            if (type(receipt.get('needsClarification')) is not bool or type(row['application_required']) is not int
                    or row['application_required'] not in (0, 1)):
                return False
            if row['application_required']:
                application = _rows(connection, 'SELECT * FROM availability_applications WHERE command_id=?', (row['command_id'],))
                if len(application) != 1:
                    return False
                result['application'] = application_receipt(application[0])
            if (canonical(result) != canonical(receipt) or actor['personId'] != row['person_id']
                    or actor['identityId'] != row['identity_id'] or _time(receipt['receivedAt']) != _time(row['created_at'])):
                return False
        pointers = {(r['collection_id'], r['person_id']): r['revision'] for r in
            _rows(connection, 'SELECT * FROM availability_response_current')}
        return pointers == responses and seen == set(commands) and applications_are_valid(connection)
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False
