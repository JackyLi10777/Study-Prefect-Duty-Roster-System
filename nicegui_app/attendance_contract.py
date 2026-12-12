"""Explicit attendance-exception policy; no inference of school attendance rules."""
import hashlib
import json
import re

CAPABILITY = 'teacher_attendance_exception'
WRITE_OPERATIONS = frozenset({'attendance_exception_recorded', 'attendance_exception_corrected'})
POLICY_OPERATION = 'attendance_policy_saved'
GRANT_OPERATION = 'attendance_capability_changed'
REVIEW_OPERATION = 'attendance_exception_reviewed'
SCHEMA = 'attendance-exception/1'


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def decode(raw):
    def unique(rows):
        result = {}
        for key, value in rows:
            if key in result:
                raise ValueError('Duplicate attendance field.')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite attendance value.')))


def text(value, *, limit=1000):
    if type(value) is not str or not 1 <= len(value.strip()) <= limit:
        raise ValueError('Provide bounded attendance text.')
    return value.strip()


def integer(value, *, minimum=0):
    if type(value) is not int or not minimum <= value < 2**63:
        raise ValueError('An exact reviewed attendance version is required.')
    return value


def policy_document(value):
    fields = {'schema', 'context', 'states', 'recordAuthority', 'correctionAuthority',
        'reviewAuthority', 'reviewMode', 'effect', 'approvalReference'}
    if type(value) is not dict or set(value) != fields or value['schema'] != SCHEMA:
        raise ValueError('A complete versioned attendance policy is required.')
    if value['context'] not in ('local_synthetic', 'production'):
        raise ValueError('An explicit attendance context is required.')
    if (value['recordAuthority'] != CAPABILITY or value['reviewAuthority'] != 'system_administrator'
            or value['correctionAuthority'] not in ('recording_teacher', 'any_granted_teacher')
            or value['reviewMode'] not in ('SYSTEM_ADMINISTRATOR_REQUIRED', 'NO_REVIEW_RECORD_ONLY')
            or value['effect'] != 'RECORD_ONLY'):
        raise ValueError('Unsupported attendance authority, review or effect; no defaults apply.')
    states = value['states']
    if type(states) is not dict or not 1 <= len(states) <= 20:
        raise ValueError('Explicit attendance states are required.')
    for name, label in states.items():
        if type(name) is not str or re.fullmatch('[a-z][a-z0-9_]{0,39}', name) is None:
            raise ValueError('Invalid attendance state identity.')
        if type(label) is not dict or set(label) != {'zh-HK', 'en'}:
            raise ValueError('Attendance states need both labels.')
        for caption in label.values():
            text(caption, limit=120)
    text(value['approvalReference'], limit=250)
    return decode(canonical(value))


def runtime_policy(value, environment, principal):
    value = policy_document(value)
    context = environment.get('SING_YIN_ATTENDANCE_CONTEXT', 'disabled')
    if context != value['context']:
        raise PermissionError('Attendance policy is not enabled in this runtime.')
    if context == 'local_synthetic':
        if (principal.identity_issuer or 'synthetic') != 'synthetic':
            raise PermissionError('Synthetic attendance policy refuses a live provider identity.')
    else:
        if environment.get('SING_YIN_ATTENDANCE_APPROVED_POLICY_SHA256') != digest(value):
            raise PermissionError('Production attendance needs its exact approved policy configuration.')
        issuer = principal.identity_issuer
        if (type(issuer) is not str or not issuer or issuer == 'synthetic'
                or environment.get('SING_YIN_ATTENDANCE_IDENTITY_ISSUER') != issuer
                or not principal.identity_subject or not principal.verified_mailbox
                or type(principal.provider_token_issued_at) is not int or principal.provider_token_issued_at < 0):
            raise PermissionError('Production attendance requires the explicitly bound live provider identity.')
    return value


def exception_id(publication, version, cell):
    return digest({'publication': text(publication, limit=200),
        'publicationVersion': integer(version, minimum=1), 'cell': text(cell, limit=200)})


def synthetic_policy():
    """An explicit example, never a default or evidence of school approval."""
    return policy_document(dict(schema=SCHEMA, context='local_synthetic',
        states={'synthetic_exception': {'zh-HK': '合成例外紀錄', 'en': 'Synthetic exception record'}},
        recordAuthority=CAPABILITY, correctionAuthority='recording_teacher',
        reviewAuthority='system_administrator', reviewMode='SYSTEM_ADMINISTRATOR_REQUIRED',
        effect='RECORD_ONLY', approvalReference='LOCAL SYNTHETIC EXAMPLE; NOT SCHOOL POLICY'))
