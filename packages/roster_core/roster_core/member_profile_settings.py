"""Pure contact/classification rules, independent of authority and persistence."""
from roster_core.command_backup_policy import receipt_backup_valid
import hashlib
import json
import re

RULE_VERSION = 'membership-experience/1'
CONTACT_OPERATION = 'head_data_contact_saved'
CLASSIFICATION_OPERATION = 'membership_classification_saved'


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def text(value, *, limit, required=True):
    if type(value) is not str or len(value) > limit or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value):
        raise ValueError('Invalid contact or review text.')
    value = value.strip()
    if required and not value:
        raise ValueError('A value is required.')
    value.encode('utf-8')
    return value


def classification_reason(value):
    if type(value) is str and not value.strip():
        return ''
    return text(value, limit=1000, required=False)


def contact_values(email, phone=''):
    email = text(email, limit=254)
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", email):
        raise ValueError('Supply an email address, not a URL or display-name header.')
    local, domain = email.rsplit('@', 1)
    if len(local) > 64 or any(not label or len(label) > 63 or label.startswith('-') or label.endswith('-') for label in domain.split('.')):
        raise ValueError('Invalid mailbox.')
    phone = text(phone, limit=48, required=False)
    if phone and (not re.fullmatch(r'[+()0-9 .-]+', phone) or not any(c.isdigit() for c in phone)):
        raise ValueError('Supply a phone number, not a provider link.')
    return {'email': email, 'phone': phone}


def automatic_classification(person_id, team_id, year_start, memberships, first_response):
    if type(year_start) is not int or not 1 <= year_start <= 9998:
        raise ValueError('Invalid selected academic year.')
    prior = sorted(({'membershipId': row['membershipId'], 'yearStart': row['yearStart']}
        for row in memberships if row['personId'] == person_id and row['teamId'] == team_id
        and row['yearStart'] < year_start), key=lambda row: (row['yearStart'], row['membershipId']))
    if len({row['membershipId'] for row in prior}) != len(prior):
        raise ValueError('Duplicate membership evidence.')
    return {'ruleVersion': RULE_VERSION, 'value': 'returning' if prior else 'new' if first_response else 'unclassified',
        'priorMemberships': prior, 'firstResponse': first_response if not prior else None}


def effective_classification(automatic, choice):
    if choice not in (None, 'automatic', 'new', 'returning'):
        raise ValueError('Invalid classification choice.')
    return automatic['value'] if choice in (None, 'automatic') else choice


def settings_receipt(operation, review, revision):
    """Immutable projection; current state must never be substituted for this proof."""
    scope = review['scope']
    return {'operation': operation, 'scope': scope, 'revision': revision,
        'reviewFingerprint': fingerprint(review), 'values': review['values'],
        'effective': (effective_classification(review['automatic'], review['values']['choice'])
            if operation == CLASSIFICATION_OPERATION else 'confirmed')}


def validate_settings_receipt(receipt, operation, review, command):
    expected = settings_receipt(operation, review, review['expectedRevision'] + 1)
    if (type(receipt) is not dict or receipt.get('commandId') != command
            or operation not in (CONTACT_OPERATION, CLASSIFICATION_OPERATION)
            or set(receipt) != set(expected) | {'commandId', 'backupStatus', 'replayed', 'actorEvidence'} | ({'backupPolicyVersion'} if receipt.get('backupStatus') == 'not_required' else set())
            or type(receipt.get('revision')) is not int
            or not receipt_backup_valid(receipt)
            or type(receipt.get('replayed')) is not bool
            or any(receipt.get(k) != v for k, v in expected.items())
            or receipt.get('actorEvidence') != review['actor']):
        raise ValueError('The receipt does not settle this captured command.')
    return receipt
