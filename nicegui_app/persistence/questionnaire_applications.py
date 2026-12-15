"""Read-only proofs for questionnaire-owned recurring availability changes.

This validates durable associations, not past authority or a past conflict query.
The command service must still revalidate both inside its write transaction.
No ORM, repair, command replay or backup fulfillment is performed here.
"""
from datetime import date, datetime
import json
import re
import sqlite3

from roster_core.command_identity import operation_fingerprint


DAYS = ('MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY')
RESOLUTION_OPERATION = 'availability_response_application_resolved'
SUBMISSION_OPERATION = 'availability_response_submitted'


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _read(raw, kind):
    value = json.loads(raw)
    if type(value) is not kind or _canonical(value) != raw:
        raise ValueError('Noncanonical application evidence.')
    return value


def _rows(connection, query, values=()):
    cursor = connection.execute(query, values)
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def _positive(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError('Invalid application version or sequence.')
    return value


def _time(value):
    return datetime.fromisoformat(value).replace(tzinfo=None)


def _days(raw):
    value = _read(raw, list)
    if any(type(day) is not str or day not in DAYS for day in value) or value != [day for day in DAYS if day in value]:
        raise ValueError('Weekday evidence is not canonical.')
    return value


def _actor(value):
    if type(value) is not dict or set(value) != {'accountId', 'accountVersion', 'personId', 'identityId',
            'identityVersion', 'membershipId', 'membershipVersion', 'globalGrantVersion'}:
        raise ValueError('Invalid application actor evidence.')
    for key in ('accountId', 'personId', 'identityId'):
        if type(value[key]) is not str or not value[key]:
            raise ValueError('Incomplete application actor identity.')
    for key in ('accountVersion', 'identityVersion'):
        _positive(value[key])
    if value['membershipId'] is None:
        if value['membershipVersion'] is not None:
            raise ValueError('Actor membership identity/version differ.')
    else:
        if type(value['membershipId']) is not str or not value['membershipId']:
            raise ValueError('Invalid actor membership identity.')
        _positive(value['membershipVersion'])
    if value['globalGrantVersion'] is not None:
        _positive(value['globalGrantVersion'])
    return value


def _conflicts(raw):
    value = _read(raw, list)
    identities = set()
    for item in value:
        if type(item) is not dict or _canonical(item) in identities:
            raise ValueError('Invalid or duplicate conflict evidence.')
        identities.add(_canonical(item))
        kind = item.get('kind')
        if kind == 'fixed_assist_day':
            if set(item) != {'kind', 'weekday'} or item['weekday'] not in DAYS:
                raise ValueError('Invalid fixed-duty conflict.')
        elif kind == 'pending_reduction':
            if (set(item) != {'kind', 'requestId', 'requestVersion', 'scope'}
                    or type(item['requestId']) is not str or not item['requestId']):
                raise ValueError('Invalid pending-request conflict.')
            _positive(item['requestVersion'])
            scope = item['scope']
            if scope is not None:
                if (type(scope) is not dict or set(scope) - {'restriction'} != {'teamId', 'ruleProfile', 'start', 'end', 'weekdays'}
                        or scope['teamId'] != 'study_prefects' or scope['ruleProfile'] not in {'weekly', 'cp'}):
                    raise ValueError('Invalid pending-request scope.')
                if 'restriction' in scope:
                    from roster_core.effective_availability import DutyRestriction
                    rule = scope['restriction']
                    if (type(rule) is not dict or set(rule) - {'post', 'start', 'end'}
                            or any(type(value) is not str for value in rule.values())):
                        raise ValueError('Invalid pending-request restriction.')
                    DutyRestriction(item['requestId'], **rule)
                start, end = date.fromisoformat(scope['start']), date.fromisoformat(scope['end'])
                days = DAYS if scope['ruleProfile'] == 'weekly' else (*DAYS, 'SATURDAY', 'SUNDAY')
                if (start > end or type(scope['weekdays']) is not list or not scope['weekdays']
                        or scope['weekdays'] != [day for day in days if day in scope['weekdays']]):
                    raise ValueError('Invalid pending-request period.')
        elif kind == 'published_assignment':
            labels = set(item).intersection({'postLabel', 'postLabelZh'})
            if set(item) - labels != {'kind', 'scheduleId', 'version', 'date', 'post', 'seatIndex',
                                      'ruleProfile', 'datedSequence', 'retentionDecisionId'}:
                raise ValueError('Invalid publication conflict shape.')
            if labels:
                from roster_policy.configurable import CustomBusinessId, _display_text
                CustomBusinessId(item['post'])
                if any(not item[key] or _display_text(item[key]) != item[key] for key in labels):
                    raise ValueError('Invalid custom duty name.')
            if (type(item['scheduleId']) is not str or not item['scheduleId']
                    or type(item['post']) is not str or not item['post']
                    or item['ruleProfile'] not in {'weekly', 'cp'}
                    or type(item['seatIndex']) is not int or item['seatIndex'] < 0
                    or item['retentionDecisionId'] is not None):
                raise ValueError('Invalid publication conflict.')
            _positive(item['version'])
            if date.fromisoformat(item['date']).isoformat() != item['date']:
                raise ValueError('Noncanonical duty date.')
            if item['datedSequence'] is not None:
                _positive(item['datedSequence'])
        else:
            raise ValueError('Unknown application conflict kind.')
    return value


def application_receipt(row):
    """Project only the exact version-one persisted application receipt fields."""
    sequences = _read(row['ledger_sequences'], list)
    for value in sequences:
        _positive(value)
    if sequences != sorted(set(sequences)):
        raise ValueError('Ledger sequences must be unique and ordered.')
    return {'commandId': row['command_id'], 'collectionId': row['collection_id'], 'personId': row['person_id'],
        'responseRevision': _positive(row['response_revision']), 'membershipId': row['membership_id'],
        'status': row['status'], 'beforeDays': _days(row['before_days']), 'afterDays': _days(row['after_days']),
        'ledgerSequences': sequences, 'conflicts': _conflicts(row['conflicts']),
        'membershipVersionBefore': _positive(row['membership_version_before']),
        'membershipVersionAfter': _positive(row['membership_version_after']), 'resolutionOf': row['resolution_of']}


def applications_are_valid(connection: sqlite3.Connection) -> bool:
    """Validate a caller-owned consistent snapshot; missing evidence fails."""
    try:
        if connection.execute('PRAGMA foreign_key_check(availability_applications)').fetchone():
            return False
        responses = {(row['collection_id'], row['person_id'], row['revision']): row for row in
            _rows(connection, 'SELECT * FROM availability_response_revisions')}
        applications = {row['command_id']: row for row in _rows(connection, 'SELECT * FROM availability_applications')}
        commands = {row['command_id']: row for row in _rows(connection,
            'SELECT * FROM operation_commands WHERE operation_type IN (?,?)',
            (SUBMISSION_OPERATION, RESOLUTION_OPERATION))}
        resolved = set()
        erased_frontier_checked = False
        for command_id, row in applications.items():
            response = responses.get((row['collection_id'], row['person_id'], row['response_revision']))
            if (response is None or type(response['application_required']) is not int or response['application_required'] != 1
                    or row['membership_id'] != response['membership_id']):
                return False
            member = connection.execute('SELECT team_id,year_start,membership_version FROM team_memberships WHERE membership_id=? AND person_id=?',
                (row['membership_id'], row['person_id'])).fetchone()
            definition = connection.execute('SELECT team_id,year_start FROM availability_collection_revisions WHERE collection_id=? AND version=?',
                (row['collection_id'], response['collection_version'])).fetchone()
            if (not member or not definition or tuple(member[:2]) != tuple(definition) or member[0] != 'study_prefects'
                    or type(member[2]) is not int or member[2] < row['membership_version_after']):
                return False
            result = application_receipt(row)
            erased = response.get('content_state','retained') == 'erased'
            if erased:
                from nicegui_app.persistence.data_lifecycle import response_proof,validate_lifecycle_storage
                if not erased_frontier_checked:
                    validate_lifecycle_storage(connection,verify_erased=False)
                    erased_frontier_checked = True
                response_proof(connection,response,frontier_validated=True)
            before, after = result['beforeDays'], result['afterDays']
            desired = [day for index, day in enumerate(DAYS) if response['weekday_mask'] & (1 << index)]
            changed = [(index, int(day in after)) for index, day in enumerate(DAYS) if (day in before) != (day in after)]
            changed.sort(key=lambda item: (item[1], item[0]))  # writer: removals, then additions
            if row['status'] == 'pending':
                if not result['conflicts'] or before != after or result['ledgerSequences']:
                    return False
            elif row['status'] == 'applied':
                if result['conflicts'] or (not erased and after != desired):
                    return False
            else:
                return False
            if row['membership_version_after'] != row['membership_version_before'] + bool(changed):
                return False
            ledger = _rows(connection, 'SELECT * FROM availability_changes WHERE command_id=? ORDER BY sequence', (command_id,))
            if [item['sequence'] for item in ledger] != result['ledgerSequences'] or len(ledger) != len(changed):
                return False
            for item, (weekday, allowed) in zip(ledger, changed):
                if (item['team_id'] != member[0] or item['membership_id'] != row['membership_id']
                        or item['person_id'] != row['person_id'] or item['rule_profile'] != 'weekly'
                        or item['weekday'] != weekday or type(item['allowed']) is not int or item['allowed'] != allowed
                        or item['start_date'] is not None or item['end_date'] is not None or item['request_id'] is not None
                        or _time(item['committed_at']) != _time(row['created_at'])):
                    return False
            command = commands.get(command_id)
            if command is None or command['status'] != 'committed':
                return False
            payload = _read(row['intent_evidence'], dict)
            if ('actor' in payload or type(row['actor_subject']) is not str or not row['actor_subject']
                    or (not (erased and row['resolution_of'] is None) and
                        operation_fingerprint(command['operation_type'], {**payload, 'actor': row['actor_subject']}) != command['request_fingerprint'])):
                return False
            receipt = _read(command['result_json'], dict)
            actor = _actor(receipt['actorEvidence'])
            if actor['accountId'] != row['actor_account_id']:
                return False
            if _canonical(receipt['application']) != _canonical(result):
                return False
            if row['resolution_of'] is None:
                if (command['operation_type'] != SUBMISSION_OPERATION or command_id != response['command_id']
                        or row['membership_version_before'] != response['membership_version']
                        or row['intent_evidence'] != response['intent_evidence']
                        or row['actor_subject'] != response['actor_subject'] or row['actor_account_id'] != response['actor_account_id']
                        or _time(row['created_at']) != _time(response['created_at'])):
                    return False
            else:
                original = applications.get(row['resolution_of'])
                if (original is None or row['resolution_of'] in resolved or original['status'] != 'pending'
                        or original['resolution_of'] is not None or original['command_id'] != response['command_id']
                        or row['status'] != 'applied' or command['operation_type'] != RESOLUTION_OPERATION
                        or any(original[key] != row[key] for key in ('collection_id', 'person_id', 'response_revision', 'membership_id'))
                        or _time(row['created_at']) < _time(original['created_at'])
                        or row['membership_version_before'] < original['membership_version_after']):
                    return False
                expected_payload = {'collectionId': row['collection_id'], 'personId': row['person_id'],
                    'expectedResponseRevision': row['response_revision'], 'expectedMembershipVersion': row['membership_version_before'],
                    'previewFingerprint': payload['previewFingerprint']}
                if (type(payload['previewFingerprint']) is not str or re.fullmatch('[0-9a-f]{64}', payload['previewFingerprint']) is None
                        or _canonical(payload) != _canonical(expected_payload)):
                    return False
                expected_receipt = {'collectionId': row['collection_id'], 'personId': row['person_id'],
                    'responseRevision': row['response_revision'], 'application': result, 'committed': True, 'actorEvidence': actor}
                if _canonical(receipt) != _canonical(expected_receipt):
                    return False
                resolved.add(row['resolution_of'])
        for response in responses.values():
            if type(response['application_required']) is not int or response['application_required'] not in (0, 1):
                return False
            original = applications.get(response['command_id'])
            if bool(response['application_required']) != (original is not None):
                return False
            if not response['application_required'] and connection.execute(
                    'SELECT 1 FROM availability_changes WHERE command_id=? LIMIT 1', (response['command_id'],)).fetchone():
                return False
        return {key for key, command in commands.items() if command['operation_type'] == RESOLUTION_OPERATION} == {
            key for key, row in applications.items() if row['resolution_of'] is not None}
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False
