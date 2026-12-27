"""Frozen publication audiences and private inbox references, in the original transaction."""
from datetime import date, datetime, timezone
import hashlib
import json
from uuid import UUID
from zoneinfo import ZoneInfo

from roster_core.collaboration_policy import decode_policy
from roster_core.publication import decode_publication_with_canonical
from roster_core.publication_notice import NOTICE_KINDS, UNCHANGED, notice_change, notice_recipients
from roster_core.schedule_draft import draft_kind

SCHEMA = 'service-weave.publication-notice/1'
STUDY_ADMIN_SCHEMA = 'service-weave.publication-notice/2'
EVENT_QUERY = 'SELECT command_id,event_id,schedule_id,version,document,created_at FROM publication_notice_events'
PUBLICATION_QUERY = (
    'SELECT r.schedule_id,r.version,r.document,r.command_id,r.created_at,c.operation_type,c.status,c.result_json '
    'FROM publication_revisions r LEFT JOIN operation_commands c ON c.command_id=r.command_id '
    'ORDER BY r.schedule_id,r.version')


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def publication_recipients(schema, kind, mode, memberships, affected, year, *, policy=None):
    options = {} if policy is None else {
        'announcement_audience': policy.roster_announcement_audience,
        'notify_non_assignment_revisions': policy.roster_notify_non_assignment_revisions,
    }
    recipients = set(notice_recipients(kind, mode, (row['personId'] for row in memberships), affected, **options))
    if schema == STUDY_ADMIN_SCHEMA and kind != UNCHANGED:
        recipients.update(row['personId'] for row in memberships if row['role'] == 'head' and row['yearStart'] == year)
    return sorted(recipients)


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate publication-notice field.')
        value[key] = item
    return value


def _json(raw):
    def invalid(_):
        raise ValueError('Non-finite publication-notice value.')
    if type(raw) is not str:
        raise ValueError('Expected stored publication-notice JSON.')
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=invalid)


def _uuid(value):
    return type(value) is str and str(UUID(value)) == value


def _person(value):
    return type(value) is str and 1 <= len(value) <= 64 and value.strip() == value


def _positive(value):
    return type(value) is int and 1 <= value <= 2**63 - 1


def _validate_authority(value, read_policy):
    if (type(value) is not dict or set(value) != {'membershipDate', 'utcTime', 'policyRevision'}
            or type(value['policyRevision']) is not int or value['policyRevision'] < 0):
        raise ValueError('Invalid frozen publication authority time.')
    instant = datetime.strptime(value['utcTime'], '%Y-%m-%dT%H:%M:%S.%fZ')
    if instant.isoformat(timespec='microseconds') + 'Z' != value['utcTime']:
        raise ValueError('Non-canonical publication authority time.')
    revision = value['policyRevision']
    if revision:
        policy = read_policy(revision)
        reference = instant.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(policy.timezone)) if policy.timezone else instant
    else:
        reference = instant
    day = date.fromisoformat(value['membershipDate'])
    if day.isoformat() != value['membershipDate'] or day != reference.date():
        raise ValueError('Publication audience date does not match its frozen authority time.')
    return day


def _validate_memberships(rows, day):
    if type(rows) is not list:
        raise ValueError('Missing frozen publication audience.')
    fields = {'membershipId', 'personId', 'teamId', 'yearStart', 'membershipVersion',
              'startsOn', 'endsBefore', 'role', 'active'}
    people, identities = [], []
    for item in rows:
        if (type(item) is not dict or set(item) != fields or not _uuid(item['membershipId'])
                or not _person(item['personId']) or item['teamId'] != 'study_prefects'
                or type(item['yearStart']) is not int or not 1 <= item['yearStart'] <= 9998
                or not _positive(item['membershipVersion']) or item['active'] is not True
                or item['role'] not in {'head', 'assistant_head', 'study_prefect'}):
            raise ValueError('Invalid frozen publication membership.')
        start, end = date.fromisoformat(item['startsOn']), date.fromisoformat(item['endsBefore'])
        if (start.isoformat() != item['startsOn'] or end.isoformat() != item['endsBefore']
                or not start <= day < end):
            raise ValueError('Publication audience was not eligible on its authority date.')
        people.append(item['personId'])
        identities.append(item['membershipId'])
    if people != sorted(set(people)) or len(identities) != len(set(identities)):
        raise ValueError('Duplicate or unordered frozen publication audience.')
    return people


def _validate_event(payload, previous, value, read_policy):
    fields = {'schema', 'scheduleId', 'publicationVersion', 'commandId', 'kind', 'mode',
              'authority', 'eligibleMemberships', 'affectedPeople', 'recipients'}
    if (type(payload) is not dict or set(payload) != fields or payload['schema'] not in (SCHEMA, STUDY_ADMIN_SCHEMA)
            or payload['scheduleId'] != value.identity.value or not _positive(payload['publicationVersion'])
            or payload['publicationVersion'] != value.version or payload['commandId'] != value.command_id
            or payload['mode'] != draft_kind(value.plan)):
        raise ValueError('Publication-notice reference does not match its immutable revision.')
    kind, affected = notice_change(previous, value)
    if payload['kind'] != kind or payload['affectedPeople'] != list(affected):
        raise ValueError('Publication-notice material change does not match its revision.')
    memberships = payload['eligibleMemberships']
    _validate_memberships(memberships, _validate_authority(payload['authority'], read_policy))
    revision = payload['authority']['policyRevision']
    recipients = publication_recipients(payload['schema'], kind, payload['mode'], memberships, affected,
        value.plan.policy_ref.year_start, policy=read_policy(revision) if revision else None)
    if payload['recipients'] != recipients:
        raise ValueError('Publication-notice recipients do not match the frozen audience and changed owners.')


def validate_history(execute, *, include_template_text=False, documents=None, schedules=(), notice_ids=()):
    """Validate both directions, including complete event/notice removal.

    Membership authority is frozen at commit. Today's mutable membership or
    current Head is deliberately not used to reinterpret historical recipients.
    """
    policies = {revision: document for revision, document in execute('SELECT revision,document FROM collaboration_policy_revisions')}
    decoded_policies = {}
    def read_policy(revision):
        if revision not in decoded_policies:
            if revision not in policies:
                raise ValueError('Missing historical publication authority policy.')
            decoded_policies[revision] = decode_policy(policies[revision])
        return decoded_policies[revision]

    current = {schedule: version for schedule, version in execute('SELECT schedule_id,version FROM publication_current')}
    events = {}
    wanted = set(schedules)
    for command, event_id, schedule, version, document, created in execute(EVENT_QUERY):
        key = schedule, version
        if key in events:
            raise ValueError('Duplicate or orphan publication-notice event.')
        events[key] = command, event_id, document, created
        if event_id in notice_ids:
            wanted.add(schedule)

    # PUBLICATION_QUERY groups revisions by schedule in version order. Check every
    # transition, retaining its predecessor only until the next transition.
    contexts, latest, expected_notices = {}, {}, set()
    previous = None
    for schedule, version, document, command, created, operation, status, receipt in execute(PUBLICATION_QUERY):
        if documents is None:
            value, canonical = decode_publication_with_canonical(document)
        else:
            keep = (schedule in wanted and type(version) is int
                    and current.get(schedule) in (version, version + 1))
            value, canonical = documents.revision(document, keep=keep)
        result = _json(receipt)
        if (value.identity.value != schedule or value.version != version or value.command_id != command
                or canonical != document or operation != 'publication_' + value.operation
                or status != 'committed' or not created or type(result) is not dict
                or not _positive(result.get('version'))
                or result != dict(scheduleId=schedule, version=version,
                    documentDigest=hashlib.sha256(document.encode('utf-8')).hexdigest())):
            raise ValueError('Invalid publication command evidence for a notice.')
        event = events.pop((schedule, version), None)
        if event is None:
            raise ValueError('Publication-notice history is incomplete.')
        event_command, event_id, document, published_at = event
        payload = _json(document)
        if (event_command != value.command_id or document != encoded(payload) or created != published_at
                or hashlib.sha256(document.encode('utf-8')).hexdigest() != event_id or event_id in contexts):
            raise ValueError('Publication-notice evidence changed.')
        prior = previous if previous is not None and previous.identity.value == schedule else None
        _validate_event(payload, prior, value, read_policy)
        previous = value
        latest[schedule] = version
        revision = payload['authority']['policyRevision']
        message = next(({'zh-HK': zh, 'en': en} for kind, zh, en in read_policy(revision).roster_notice_templates
                        if kind == payload['kind']), None) if include_template_text and revision else None
        contexts[event_id] = {**payload, 'message': message} if message else payload
        expected_notices.update((event_id, person, payload['kind'], command, created) for person in payload['recipients'])
    if events:
        raise ValueError('Duplicate or orphan publication-notice event.')
    if current != latest:
        raise ValueError('Publication-notice current reference is inconsistent.')
    actual = set()
    for event_id, person, kind, command, created in execute('SELECT event_id,person_id,kind,command_id,created_at FROM person_notices'):
        if kind.startswith('roster_') or event_id in contexts:
            row = event_id, person, kind, command, created
            if row in actual:
                raise ValueError('Duplicate publication notice.')
            actual.add(row)
    if actual != expected_notices:
        raise ValueError('Publication-notice recipient history is incomplete or substituted.')
    return contexts
