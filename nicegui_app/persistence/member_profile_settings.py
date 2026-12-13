"""Read-only complete command/revision proof for private profile settings."""
import json
import sqlite3
from datetime import datetime
from roster_core.command_identity import operation_fingerprint
from roster_core.member_profile_settings import (
    canonical, fingerprint, contact_values, classification_reason, settings_receipt,
    CONTACT_OPERATION, CLASSIFICATION_OPERATION, RULE_VERSION,
)

TABLES = ('head_contact_revisions', 'head_contact_current', 'membership_classification_revisions')


def _rows(connection, query, params=()):
    cursor = connection.execute(query, params)
    names = [x[0] for x in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _document(value):
    result = json.loads(value)
    if type(result) is not dict or canonical(result) != value:
        raise ValueError('Noncanonical setting evidence.')
    return result


def profile_settings_are_valid(connection):
    try:
        for query in ('PRAGMA foreign_key_check(head_contact_revisions)',
                      'PRAGMA foreign_key_check(head_contact_current)',
                      'PRAGMA foreign_key_check(membership_classification_revisions)'):
            if connection.execute(query).fetchone():
                return False
        commands = {r['command_id']: r for r in _rows(connection,
            'SELECT * FROM operation_commands WHERE status=? AND operation_type IN (?,?)',
            ('committed', CONTACT_OPERATION, CLASSIFICATION_OPERATION))}
        seen, contacts = set(), {}
        for query, operation in (
                ('SELECT * FROM head_contact_revisions ORDER BY team_id,year_start,revision', CONTACT_OPERATION),
                ('SELECT * FROM membership_classification_revisions ORDER BY membership_id,revision', CLASSIFICATION_OPERATION)):
            versions = {}
            for row in _rows(connection, query):
                key = (row['team_id'], row['year_start']) if operation == CONTACT_OPERATION else row['membership_id']
                if type(row['revision']) is not int or row['revision'] != versions.get(key, 0) + 1:
                    return False
                versions[key] = row['revision']
                review = _document(row['review'])
                required = {'scope', 'actor', 'personVersion', 'membershipVersion', 'expectedRevision', 'values'}
                if operation == CLASSIFICATION_OPERATION:
                    required.add('automatic')
                if set(review) != required or type(review['expectedRevision']) is not int or review['expectedRevision'] != row['revision'] - 1:
                    return False
                scope = review['scope']
                if (type(scope) is not dict or set(scope) != {'teamId', 'yearStart', 'personId', 'membershipId'}
                        or scope['personId'] != row['person_id'] or scope['membershipId'] != row['membership_id']
                        or scope['teamId'] != 'study_prefects' or type(scope['yearStart']) is not int
                        or not 1 <= scope['yearStart'] <= 9998):
                    return False
                membership = connection.execute('SELECT person_id,team_id,year_start FROM team_memberships WHERE membership_id=?',
                    (scope['membershipId'],)).fetchone()
                if membership != (scope['personId'], scope['teamId'], scope['yearStart']):
                    return False
                if operation == CONTACT_OPERATION:
                    if key != (scope['teamId'], scope['yearStart']) or set(review['values']) != {'email', 'phone'}:
                        return False
                    if contact_values(**review['values']) != review['values']:
                        return False
                else:
                    if set(review['values']) != {'choice', 'reason'} or review['values']['choice'] not in ('new', 'returning', 'automatic'):
                        return False
                    if classification_reason(review['values']['reason']) != review['values']['reason']:
                        return False
                    auto = review['automatic']
                    if (set(auto) != {'ruleVersion', 'value', 'priorMemberships', 'firstResponse'}
                            or auto['ruleVersion'] != RULE_VERSION or auto['value'] not in ('new', 'returning', 'unclassified')
                            or type(auto['priorMemberships']) is not list):
                        return False
                    prior = auto['priorMemberships']
                    if any(set(r) != {'membershipId', 'yearStart'} or type(r['yearStart']) is not int
                           or r['yearStart'] >= scope['yearStart'] for r in prior):
                        return False
                    if len({r['membershipId'] for r in prior}) != len(prior):
                        return False
                    first = auto['firstResponse']
                    if first is not None:
                        if (type(first) is not dict or set(first) != {'collectionId', 'revision', 'commandId'} or first['revision'] != 1):
                            return False
                        response = connection.execute('SELECT command_id,membership_id FROM availability_response_revisions '
                            'WHERE collection_id=? AND person_id=? AND revision=1', (first['collectionId'], scope['personId'])).fetchone()
                        if response != (first['commandId'], scope['membershipId']):
                            return False
                    if auto['value'] != ('returning' if prior else 'new' if first else 'unclassified') or prior and first is not None:
                        return False
                actor = review['actor']
                if (type(actor) is not dict or actor.get('accountId') != row['actor_account_id']
                        or set(actor) != {'accountId', 'accountVersion', 'personId', 'identityId', 'identityVersion',
                            'membershipId', 'membershipVersion', 'globalGrantVersion'}
                        or any(type(actor[k]) is not str or not actor[k] for k in ('accountId', 'personId', 'identityId'))
                        or any(type(actor[k]) is not int or actor[k] < 1 for k in ('accountVersion', 'identityVersion'))
                        or actor['globalGrantVersion'] is not None and (type(actor['globalGrantVersion']) is not int or actor['globalGrantVersion'] < 1)
                        or operation == CONTACT_OPERATION and (actor['personId'] != scope['personId'] or actor['membershipId'] != scope['membershipId'])
                        or any(type(review[k]) is not int or review[k] < 1 for k in ('personVersion', 'membershipVersion'))):
                    return False
                if actor['membershipId'] is None:
                    if (operation != CLASSIFICATION_OPERATION or actor['membershipVersion'] is not None
                            or not actor['globalGrantVersion']):
                        return False
                    audit = connection.execute("SELECT metadata_json FROM audit_events WHERE command_id=? AND event_type=?",
                                               (row['command_id'], operation)).fetchall()
                    if len(audit) != 1 or json.loads(audit[0][0]).get('headAuthority') != {
                            **actor, 'role': 'system_administrator', 'teamId': scope['teamId'], 'yearStart': scope['yearStart']}:
                        return False
                elif (type(actor['membershipId']) is not str or not actor['membershipId']
                      or type(actor['membershipVersion']) is not int or actor['membershipVersion'] < 1):
                    return False
                command = commands.get(row['command_id'])
                if command is None or row['command_id'] in seen or command['operation_type'] != operation:
                    return False
                payload = {'review': review, 'fingerprint': fingerprint(review), 'confirmed': True, 'actor': row['actor_subject']}
                if operation_fingerprint(operation, payload) != command['request_fingerprint']:
                    return False
                receipt = _document(command['result_json'])
                expected = {**settings_receipt(operation, review, row['revision']), 'actorEvidence': receipt.get('actorEvidence')}
                if receipt != expected or receipt['actorEvidence'] != actor:
                    return False
                datetime.fromisoformat(row['created_at'])
                seen.add(row['command_id'])
            if operation == CONTACT_OPERATION:
                contacts = versions
        pointers = {(r['team_id'], r['year_start']): r['revision'] for r in _rows(connection, 'SELECT * FROM head_contact_current')}
        return pointers == contacts and seen == set(commands)
    except (sqlite3.Error, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False
