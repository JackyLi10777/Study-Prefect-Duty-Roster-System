"""Pure capability evidence; not a role inferred from email, name or membership."""
import hashlib
import json

SCOPE = 'study_prefects:published_rosters:read'
OPERATION = 'teacher_reader_changed'
SCHEMA = 'teacher-reader/1'
FIELDS = ('id', 'person_id', 'account_id', 'email', 'mailbox_subject', 'issuer', 'active', 'version', 'command_id')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def reader_receipt(after):
    return {'readerId': after['id'], 'version': after['version'], 'active': after['active'],
            'accountId': after['account_id'], 'scope': SCOPE}


def checked_text(value, limit, *, required=True):
    if (type(value) is not str or value != value.strip() or len(value) > limit
            or required and not value or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)):
        raise ValueError('Use bounded, explicit text without control characters.')
    return value


def change_receipt_matches(result, attempt):
    """Only the frozen command and reviewed authority can settle this UI owner."""
    if type(result) is not dict or type(attempt) is not dict:
        return False
    kwargs = attempt.get('kwargs', {})
    review = kwargs.get('review', {})
    from roster_core.command_backup_policy import receipt_backup_valid
    envelope = {'backupPolicyVersion'} if result.get('backupStatus') == 'not_required' else set()
    return (set(result) == {'readerId', 'version', 'active', 'accountId', 'scope', 'actorEvidence',
                            'commandId', 'backupStatus', 'replayed'} | envelope
        and result['commandId'] == kwargs.get('command_id')
        and result['readerId'] == review.get('readerId')
        and type(result['version']) is int and type(review.get('expectedVersion')) is int
        and result['version'] == review['expectedVersion'] + 1
        and type(result['active']) is bool and result['active'] == (review.get('action') == 'grant')
        and result['accountId'] == review.get('targetAccountId') and result['scope'] == SCOPE
        and result['actorEvidence'] == review.get('actorEvidence')
        and kwargs.get('confirmed') is True and kwargs.get('fingerprint') == digest(review)
        and receipt_backup_valid(result) and type(result['replayed']) is bool)
