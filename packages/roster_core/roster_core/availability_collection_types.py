"""Pure availability-response types; no application imports or side effects."""
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from datetime import date
from uuid import UUID

_WEEKDAYS = ('MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY')
_EXPLANATION_LIMIT = 1000
_CHECK_WHITESPACE = (
    '\u0009\u000a\u000b\u000c\u000d\u0020\u0085\u00a0\u1680'
    '\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a'
    '\u2028\u2029\u202f\u205f\u3000'
)
_ASCII_LOWER = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')

DEFINITION_VERSION = 'first_ever_study_prefect/1'


def collection_id(value: str) -> str:
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError('A canonical collection UUID is required')
    return value


def positive_version(value: int, *, zero: bool = False) -> int:
    if type(value) is not int or not (0 if zero else 1) <= value <= 2**63 - 1:
        raise ValueError('A valid integer version is required')
    return value


@dataclass(frozen=True, slots=True)
class CollectionContext:
    collection_id: str
    version: int
    year_start: int
    is_open: bool

    def __post_init__(self):
        collection_id(self.collection_id)
        positive_version(self.version)
        if type(self.year_start) is not int or not 1 <= self.year_start <= 9998:
            raise ValueError('Invalid collection year')
        if type(self.is_open) is not bool:
            raise ValueError('Open state must be a Boolean')

    def to_transport(self):
        return {'collectionId': self.collection_id, 'version': self.version,
            'teamId': 'study_prefects', 'yearStart': self.year_start,
            'startsOn': date(self.year_start, 9, 1).isoformat(),
            'endsBefore': date(self.year_start + 1, 9, 1).isoformat(),
            'isOpen': self.is_open, 'definitionVersion': DEFINITION_VERSION,
            'explanationLimit': _EXPLANATION_LIMIT}


class ResponseValidationError(ValueError):
    """A response violates the normalization contract."""


@dataclass(frozen=True, slots=True)
class ResponseInput:
    """Immutable canonical response; direct construction uses the same rules.

    This value conveys no identity, authorization, receipt or scheduling state.
    """

    answer_kind: Literal['weekdays', 'none_available']
    weekdays: tuple[str, ...]
    explanation: str
    first_ever: bool

    def __post_init__(self) -> None:
        if type(self.answer_kind) is not str or self.answer_kind not in ('weekdays', 'none_available'):
            raise ResponseValidationError('Invalid answer kind')
        if type(self.weekdays) is not tuple or any(type(day) is not str for day in self.weekdays):
            raise ResponseValidationError('Weekdays must be an immutable tuple of strings')
        if any(day not in _WEEKDAYS for day in self.weekdays) or len(set(self.weekdays)) != len(self.weekdays):
            raise ResponseValidationError('Unknown or duplicate weekday')
        if (self.answer_kind == 'weekdays' and not 1 <= len(self.weekdays) <= 5
                or self.answer_kind == 'none_available' and self.weekdays):
            raise ResponseValidationError('Answer kind and weekdays disagree')
        if type(self.explanation) is not str:
            raise ResponseValidationError('Explanation must be a string')
        if type(self.first_ever) is not bool:
            raise ResponseValidationError('First-ever answer must be a Boolean')

        explanation = self.explanation.replace('\r\n', '\n').replace('\r', '\n')
        # A decoded JSON surrogate pair is already one non-BMP scalar in Python.
        if any(0xD800 <= ord(char) <= 0xDFFF for char in explanation):
            raise ResponseValidationError('Explanation contains malformed Unicode')
        if len(explanation) > _EXPLANATION_LIMIT:
            raise ResponseValidationError('Explanation exceeds the code-point limit')
        check_text = explanation.strip(_CHECK_WHITESPACE)
        if not check_text:
            raise ResponseValidationError('Explanation is required')
        if check_text.translate(_ASCII_LOWER) in ('none', 'n/a', '\u7121') and len(self.weekdays) != 5:
            raise ResponseValidationError('An explanation is required for unavailable weekdays')

        object.__setattr__(self, 'weekdays', tuple(day for day in _WEEKDAYS if day in self.weekdays))
        object.__setattr__(self, 'explanation', explanation)


def normalize_response(value: Mapping[str, object]) -> ResponseInput:
    """Validate literal transport values without changing the supplied mapping.

    Only the four named fields are read. Extra keys are currently ignored;
    neither that behavior nor refusal ordering establishes a product policy.
    """
    if not isinstance(value, Mapping):
        raise ResponseValidationError('Response must be a mapping')
    try:
        answer_kind = value['answerKind']
        weekdays = value['weekdays']
        explanation = value['explanation']
        first_ever = value['firstEver']
    except KeyError:
        raise ResponseValidationError('A required response field is missing') from None
    if type(weekdays) is not list:
        raise ResponseValidationError('Weekdays must be an array')
    return ResponseInput(answer_kind, tuple(weekdays), explanation, first_ever)


def encode_response(value: ResponseInput) -> dict:
    """Return a new canonical transport object with a detached weekday list."""
    return {'answerKind': value.answer_kind, 'weekdays': list(value.weekdays),
            'explanation': value.explanation, 'firstEver': value.first_ever}


@dataclass(frozen=True, slots=True)
class IdentitySnapshot:
    person_id: str
    person_version: int
    membership_id: str
    membership_version: int
    display_name: str
    class_name: str

    def __post_init__(self):
        positive_version(self.person_version)
        positive_version(self.membership_version)
        if any(type(x) is not str or not x for x in (self.person_id, self.membership_id, self.display_name, self.class_name)):
            raise ValueError('A complete identity snapshot is required')

    def to_transport(self):
        return {'personId': self.person_id, 'personVersion': self.person_version,
            'membershipId': self.membership_id, 'membershipVersion': self.membership_version,
            'displayName': self.display_name, 'className': self.class_name}

    @classmethod
    def from_transport(cls, value):
        return cls(*(value[k] for k in ('personId', 'personVersion', 'membershipId', 'membershipVersion', 'displayName', 'className')))


@dataclass(frozen=True, slots=True)
class SubmitIntent:
    collection_id: str
    expected_collection_version: int
    expected_response_revision: int
    identity: IdentitySnapshot
    response: ResponseInput
    command_id: str
    definition_version: str = DEFINITION_VERSION

    def __post_init__(self):
        collection_id(self.collection_id)
        positive_version(self.expected_collection_version)
        positive_version(self.expected_response_revision, zero=True)
        if type(self.identity) is not IdentitySnapshot or type(self.response) is not ResponseInput:
            raise ValueError('Typed captured input is required')
        if self.definition_version != DEFINITION_VERSION:
            raise ValueError('The form definition changed')
        if type(self.command_id) is not str or not self.command_id.startswith('availability-response:'):
            raise ValueError('A response command UUID is required')
        collection_id(self.command_id.removeprefix('availability-response:'))

    def payload(self):
        return {'collectionId': self.collection_id, 'expectedCollectionVersion': self.expected_collection_version,
            'expectedResponseRevision': self.expected_response_revision, 'identity': self.identity.to_transport(),
            'definitionVersion': self.definition_version, 'response': encode_response(self.response)}

    @classmethod
    def from_transport(cls, value):
        return cls(value['collectionId'], value['expectedCollectionVersion'], value['expectedResponseRevision'],
            IdentitySnapshot.from_transport(value['identity']), normalize_response(value['response']),
            value['commandId'], value['definitionVersion'])
