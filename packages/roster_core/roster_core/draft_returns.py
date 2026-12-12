"""Prepare exact, unpublished return-cover intents; this is not consent.

The source draft stays authoritative until a future authorized publication
transaction applies the reviewed whole result. Never fabricate a B publication
or disguise a preview's weekday grant as committed receiving-member evidence.
"""
from dataclasses import dataclass, replace
import hashlib
import json
import re

from roster_policy.configurable import SeatKey, row_for_seat
from .dated_draft import WeeklyDraft, DraftError, edit_draft
from .publication import DraftSource
from .schedule_draft import encode_draft
from .weekday_consent import from_scopes


@dataclass(frozen=True)
class DraftReturnIntent:
    obligation_id: str
    obligation_version: int
    source: DraftSource
    seat: SeatKey
    entitled_person: str
    owing_person: str
    one_off_requested: bool = False

    def __post_init__(self):
        if (type(self.obligation_id) is not str or re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", self.obligation_id) is None
                or type(self.obligation_version) is not int or not 1 <= self.obligation_version <= 2**63-1
                or not isinstance(self.source, DraftSource) or not isinstance(self.seat, SeatKey)
                or any(type(value) is not str or not 1 <= len(value) <= 64 for value in (self.entitled_person, self.owing_person))
                or self.entitled_person == self.owing_person or type(self.one_off_requested) is not bool):
            raise DraftError("A planned return needs an exact obligation, draft source, seat and distinct people.")


@dataclass(frozen=True)
class PreparedDraftReturns:
    source: DraftSource
    intents: tuple[DraftReturnIntent, ...]
    plan: WeeklyDraft
    fingerprint: str
    diagnostic_only: bool


def intended_assignment(draft, key):
    cell = next((cell for cell in draft.cells if cell.key == key), None)
    if cell is None or cell.state != "assigned":
        raise DraftError("A return intent must originate in a real assigned draft seat.")
    row = row_for_seat(draft.schedule, key)
    return {"date": key.duty_date.isoformat(), "post": key.business.value, "seatIndex": key.seat_index,
        "personId": cell.prefect_id, "name": cell.prefect_name, "room": row.room,
        "serviceStart": row.service.start, "serviceEnd": row.service.end}


def prepare_draft_returns(source, draft, intents, *, people, leaves=(), occupied=(), inspect_locked=False, ordinary_history=None):
    """One final-state validation for one draft and an explicit set of intents.

    inspect_locked is read-only diagnosis, not permission to unlock/apply. Any
    caller preparing application must keep it false. The resulting plan always
    retains every lock. One-off grants are marked with a null request identity;
    existing publication admission rejects these uncommitted preview grants.
    """
    if (not isinstance(draft, WeeklyDraft) or draft.custom is not None or not isinstance(source, DraftSource)
            or DraftSource.capture(source.identity, source.version, draft) != source
            or type(intents) is not tuple or not intents or any(not isinstance(item, DraftReturnIntent) for item in intents)
            or type(inspect_locked) is not bool):
        raise DraftError("Review an exact regular draft and its typed return intents.")
    ordered = tuple(sorted(intents, key=lambda item: item.seat.value))
    if (len({item.seat for item in ordered}) != len(ordered)
            or len({item.obligation_id for item in ordered}) != len(ordered)
            or any(item.source != source for item in ordered)):
        raise DraftError("A draft seat or obligation cannot be used twice or rebound to another source.")
    scopes, changes = [], {}
    for item in ordered:
        before = intended_assignment(draft, item.seat)
        if before["personId"] != item.entitled_person:
            raise DraftError("The reviewed entitled member no longer owns this intended duty.")
        if item.seat in draft.locks and not inspect_locked:
            raise DraftError("Resolve the existing draft lock explicitly before applying a return intent.")
        changes[item.seat] = item.owing_person
        if item.one_off_requested:
            scopes.append({**{key: before[key] for key in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")},
                "personId": item.owing_person, "party": "recipient"})
    grants = from_scopes(scopes, schedule_id="ROSTER-"+source.identity[6:], source_version=source.version,
        request_id="00000000-0000-0000-0000-000000000000", proposal_digest="0"*64)
    # The validator receives all changes together. Diagnosis removes only the
    # editing guard while computing, then restores locks in the returned plan.
    plan = edit_draft(draft, changes, people=people, leaves=leaves, occupied=occupied,
        locks=tuple(key for key in draft.locks if key not in changes), weekday_consents=grants,
        ordinary_history=ordinary_history)
    plan = replace(plan, locks=draft.locks)
    payload = {"contractVersion": 1, "source": [source.identity, source.version, source.digest],
        "intents": [{"obligationId": item.obligation_id, "obligationVersion": item.obligation_version,
            "seat": item.seat.value, "entitledPerson": item.entitled_person, "owingPerson": item.owing_person,
            "oneOffRequested": item.one_off_requested} for item in ordered],
        "inspectLocked": inspect_locked, "proposedPlan": encode_draft(plan)}
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    return PreparedDraftReturns(source, ordered, plan, fingerprint, inspect_locked)
