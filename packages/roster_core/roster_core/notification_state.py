"""Personal inbox state, independent of business versions and consent."""
from datetime import datetime
from uuid import UUID

MAX_VERSION = 2**63 - 1
ACTIONS = frozenset({'read', 'unread', 'archive', 'restore'})


def _timestamp(value):
    if type(value) is not str:
        raise ValueError('A canonical UTC inbox timestamp is required.')
    try:
        parsed = datetime.strptime(value, '%Y-%m-%dT%H:%M:%S.%fZ')
    except ValueError as error:
        raise ValueError('A canonical UTC inbox timestamp is required.') from error
    if parsed.isoformat(timespec='microseconds') + 'Z' != value:
        raise ValueError('A canonical UTC inbox timestamp is required.')
    return value


def validate_state(value):
    if (type(value) is not dict or set(value) != {'stateVersion', 'readAt', 'archivedAt'}
            or type(value['stateVersion']) is not int or not 0 <= value['stateVersion'] <= MAX_VERSION):
        raise ValueError('An exact personal notification state is required.')
    for name in ('readAt', 'archivedAt'):
        if value[name] is not None:
            _timestamp(value[name])
    if value['stateVersion'] == 0 and (value['readAt'] is not None or value['archivedAt'] is not None):
        raise ValueError('Initial inbox state cannot contain a prior action.')
    return dict(value)


def normalize_selection(items, *, require_versioned=False):
    if type(items) not in (tuple, list) or not 1 <= len(items) <= 20 or type(require_versioned) is not bool:
        raise ValueError('Select 1–20 exact displayed notifications.')
    keys, formats = [], set()
    for item in items:
        if type(item) is not dict or set(item) not in (
                {'requestId', 'version'}, {'scope', 'requestId', 'version'},
                {'scope', 'requestId', 'version', 'stateVersion'}):
            raise ValueError('Select exact notification identities and state versions.')
        versioned = 'stateVersion' in item
        formats.add(versioned)
        scope, identity, version = item.get('scope', 'exchange'), item['requestId'], item['version']
        if (type(scope) is not str or scope not in {'exchange', 'reciprocal', 'person'}
                or type(identity) is not str or type(version) is not int or not 1 <= version <= MAX_VERSION):
            raise ValueError('Select canonical notification identities and versions.')
        if scope == 'person':
            if version != 1 or len(identity) != 64 or any(c not in '0123456789abcdef' for c in identity):
                raise ValueError('Select the exact person notice identity.')
        else:
            try:
                canonical = str(UUID(identity))
            except ValueError as error:
                raise ValueError('Select a canonical request identity.') from error
            if canonical != identity:
                raise ValueError('Select a canonical request identity.')
        key = (scope, identity, version)
        if versioned:
            state = item['stateVersion']
            if type(state) is not int or not 0 <= state <= MAX_VERSION:
                raise ValueError('Select the exact reviewed inbox state version.')
            key += (state,)
        keys.append(key)
    if len(formats) != 1 or require_versioned and formats != {True}:
        raise ValueError('Do not mix legacy and versioned notification selections.')
    if len({key[:3] for key in keys}) != len(keys):
        raise ValueError('Select each notification only once.')
    return sorted(keys)


def transition(before, action, now):
    after = validate_state(before)
    if type(action) is not str or action not in ACTIONS:
        raise ValueError('Choose a supported personal inbox action.')
    _timestamp(now)
    field, setting = ('readAt', action == 'read') if action in {'read', 'unread'} else ('archivedAt', action == 'archive')
    if setting == (after[field] is not None):
        return after
    if after['stateVersion'] == MAX_VERSION:
        raise ValueError('Inbox state version is exhausted; recovery review is required.')
    if any(value is not None and now < value for value in (after['readAt'], after['archivedAt'])):
        raise ValueError('The inbox action clock moved backwards; refresh before retrying.')
    after[field] = now if setting else None
    after['stateVersion'] += 1
    return after


def public_state(value):
    value = validate_state(value)
    return {name: (stamp[:19] + 'Z' if stamp is not None else None) if name != 'stateVersion' else stamp
        for name, stamp in value.items()}
