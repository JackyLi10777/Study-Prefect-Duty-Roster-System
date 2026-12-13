"""Explicit category policy and owned-scope binding; no inferred disposal dates."""
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

SCHEMA = 'service-weave.data-lifecycle/1'
POLICY_OPERATION = 'data_lifecycle_policy_saved'
HOLD_OPERATION = 'data_lifecycle_hold_changed'
DISPOSE_OPERATION = 'questionnaire_content_disposed'
OPERATIONS = frozenset({POLICY_OPERATION,HOLD_OPERATION,DISPOSE_OPERATION})
CONTENT_CATEGORIES = frozenset({'questionnaire_answers','questionnaire_explanations',
    'questionnaire_revisions','captured_intents'})
RETAINED_CATEGORIES = frozenset({'memberships','effective_availability','minimum_command_proof',
    'logs','support','backups','unknown_derivatives'})
REDACTED_FIELDS = frozenset({'name_snapshot','class_snapshot','answer_kind','weekday_mask',
    'explanation','first_ever','intent_evidence'})


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf8')).hexdigest()


def raw_digest(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()


def decode(value):
    def unique(items):
        result = {}
        for key,item in items:
            if key in result:
                raise ValueError('Duplicate lifecycle field.')
            result[key] = item
        return result
    return json.loads(value,object_pairs_hook=unique,
        parse_constant=lambda _:(_ for _ in ()).throw(ValueError('Nonfinite lifecycle value.')))


def integer(value,minimum=0):
    if type(value) is not int or not minimum <= value <= 2**63-1:
        raise ValueError('An exact lifecycle version is required.')
    return value


def text(value,limit=1000):
    if type(value) is not str or not value.strip() or len(value)>limit:
        raise ValueError('Provide bounded lifecycle text.')
    return value.strip()


def sha(value):
    if type(value) is not str or re.fullmatch('[0-9a-f]{64}',value) is None:
        raise ValueError('An exact lifecycle SHA256 is required.')
    return value


def policy_document(value):
    fields = {'schema','context','timezone','academicYears','academicYearEndExclusive',
        'categories','approvalReference'}
    if (type(value) is not dict or set(value)!=fields or value['schema']!=SCHEMA
            or value['context'] not in ('local_synthetic','production')
            or value['timezone']!='Asia/Hong_Kong' or type(value['academicYears']) is not int
            or value['academicYears']!=3 or type(value['academicYearEndExclusive']) is not dict):
        raise ValueError('A complete versioned three-academic-year lifecycle policy is required.')
    zone = ZoneInfo('Asia/Hong_Kong')
    for key,raw in value['academicYearEndExclusive'].items():
        if type(key) is not str or re.fullmatch('[0-9]{4}',key) is None:
            raise ValueError('Use an exact academic-year starting year.')
        year = int(key)
        if not 1 <= year <= 9997 or type(raw) is not str:
            raise ValueError('Invalid approved academic-year endpoint.')
        end = datetime.fromisoformat(raw)
        if (end.tzinfo is None or end.astimezone(zone).isoformat()!=raw
                or not date(year,9,1)<end.date()<=date(year+1,9,1)):
            raise ValueError('Academic-year endpoint must be an exact Hong Kong timestamp in its own year.')
    categories = value['categories']
    if type(categories) is not dict or set(categories)!=CONTENT_CATEGORIES|RETAINED_CATEGORIES:
        raise ValueError('Classify every data category; no category inherits questionnaire expiry.')
    for category,rule in categories.items():
        expected = 'QUESTIONNAIRE_THREE_ACADEMIC_YEARS' if category in CONTENT_CATEGORIES else 'HOLD'
        if type(rule) is not dict or set(rule)!={'rule','basis'} or rule['rule']!=expected:
            raise ValueError('Unsettled membership, proof, log, support and backup rules remain HOLD.')
        text(rule['basis'],250)
    text(value['approvalReference'],250)
    return decode(canonical(value))


def runtime_policy(value,environment,principal):
    value = policy_document(value)
    if environment.get('SING_YIN_DATA_LIFECYCLE_CONTEXT','disabled')!=value['context']:
        raise PermissionError('Data lifecycle is not configured for this runtime.')
    issuer = principal.identity_issuer or 'synthetic'
    if value['context']=='local_synthetic':
        if issuer!='synthetic':
            raise PermissionError('Synthetic lifecycle refuses a live provider identity.')
    elif (issuer=='synthetic' or environment.get('SING_YIN_DATA_LIFECYCLE_IDENTITY_ISSUER')!=issuer
            or environment.get('SING_YIN_DATA_LIFECYCLE_APPROVED_POLICY_SHA256')!=digest(value)
            or not principal.identity_subject or not principal.verified_mailbox
            or type(principal.provider_token_issued_at) is not int or principal.provider_token_issued_at<0):
        raise PermissionError('Production lifecycle needs exact approved policy and a bound live provider identity.')
    return value


def due_endpoint(policy,collection_year):
    integer(collection_year,1)
    # Inclusive originating year: 2026-27 -> third year 2028-29, not a fixed date.
    raw = policy['academicYearEndExclusive'].get(str(collection_year+2))
    return datetime.fromisoformat(raw) if raw is not None else None


def is_due(policy,collection_year,utc_now):
    endpoint = due_endpoint(policy,collection_year)
    if endpoint is None:
        return False
    if utc_now.tzinfo is None:
        utc_now = utc_now.replace(tzinfo=timezone.utc)
    return utc_now.astimezone(ZoneInfo('Asia/Hong_Kong'))>=endpoint


@dataclass(frozen=True)
class LifecycleOwnedScope:
    """Trusted host configuration only, never accepted as a web request field."""
    manifest_path: Path
    expected_sha256: str

    def __post_init__(self):
        if (not isinstance(self.manifest_path,Path) or not self.manifest_path.is_absolute()
                or str(self.manifest_path).startswith(('\\','//'))):
            raise ValueError('Use an exact owned-scope manifest path.')
        sha(self.expected_sha256)


def normalized_row(value):
    result = dict(value)
    for key,item in result.items():
        if isinstance(item,datetime):
            result[key] = item.isoformat()
        elif key.endswith('_at') and type(item) is str:
            result[key] = datetime.fromisoformat(item).isoformat()
        elif type(item) is bool:
            result[key] = int(item)
    return result


def marker(disposal_command,original_intent_digest):
    return canonical({'schema':'service-weave.questionnaire-erased/1',
        'disposalCommand':text(disposal_command,64),'originalIntentDigest':sha(original_intent_digest)})
