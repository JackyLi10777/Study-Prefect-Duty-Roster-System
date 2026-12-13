"""Exact draft-to-publication transfers; storage must prove the consent receipts."""
from dataclasses import dataclass, replace
import re
from typing import TYPE_CHECKING

from roster_policy.configurable import SeatKey
from .dated_draft import WeeklyDraft
from .weekday_consent import from_scopes
if TYPE_CHECKING:
    from .publication import DraftSource


@dataclass(frozen=True)
class DraftReturnTransfer:
    reviewed_source: "DraftSource"
    request_id: str
    request_version: int
    proposal_digest: str
    obligation_id: str
    seat: SeatKey
    from_person: str
    to_person: str
    one_off: bool = False

    def __post_init__(self):
        from .publication import DraftSource, PublicationError
        uuid = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
        if (not isinstance(self.reviewed_source, DraftSource) or not isinstance(self.seat, SeatKey)
                or any(type(v) is not str or re.fullmatch(uuid, v) is None or v == "00000000-0000-0000-0000-000000000000"
                       for v in (self.request_id, self.obligation_id))
                or type(self.request_version) is not int or not 1 <= self.request_version <= 2**63-1
                or type(self.proposal_digest) is not str or re.fullmatch(r"[0-9a-f]{64}", self.proposal_digest) is None
                or self.proposal_digest == "0"*64 or type(self.one_off) is not bool
                or any(type(v) is not str or not 1 <= len(v) <= 64 for v in (self.from_person, self.to_person))
                or self.from_person == self.to_person):
            raise PublicationError("A draft transfer requires exact reviewed source, request and distinct people.")


def validate_transfers(source, plan, transfers):
    from .publication import PublicationError
    if (type(transfers) is not tuple or len(transfers) > 20
            or any(not isinstance(item, DraftReturnTransfer) for item in transfers)):
        raise PublicationError("Draft transfer evidence must be bounded and typed.")
    if not transfers:
        return
    if (not isinstance(plan, WeeklyDraft) or plan.custom is not None
            or any(len({getattr(item, field) for item in transfers}) != len(transfers)
                   for field in ("seat", "request_id", "obligation_id"))
            or transfers != tuple(sorted(transfers, key=lambda item: item.seat.value))
            or any(item.reviewed_source.identity != source.identity or item.reviewed_source.version > source.version
                   or (item.reviewed_source.version == source.version and item.reviewed_source != source) for item in transfers)):
        raise PublicationError("Transfers cannot duplicate or rebind a reviewed regular draft source.")


def transfer_grants(source, draft, transfers):
    from .draft_returns import intended_assignment
    result = []
    for item in transfers:
        if not item.one_off:
            continue
        before = intended_assignment(draft, item.seat)
        scope = {key: before[key] for key in ("date", "post", "seatIndex", "room", "serviceStart", "serviceEnd")}
        result.extend(from_scopes([{**scope, "personId": item.to_person, "party": "recipient"}],
            schedule_id="ROSTER-"+source.identity[6:], source_version=item.reviewed_source.version,
            request_id=item.request_id, proposal_digest=item.proposal_digest,
            source_kind="draft", source_digest=item.reviewed_source.digest))
    return tuple(sorted(result, key=lambda item: item.seat.value))


def preserves_initial_cells(source_draft, plan, transfers):
    """Only these assigned cells can change person/name; locks remain exact."""
    if plan.locks != source_draft.locks or len(plan.cells) != len(source_draft.cells):
        return False
    changed = {item.seat: item for item in transfers}
    for old, new in zip(source_draft.cells, plan.cells):
        item = changed.get(old.key)
        if item is None:
            if old != new:
                return False
        elif (old.state != "assigned" or old.prefect_id != item.from_person or old.key in source_draft.locks
                or new != replace(old, prefect_id=item.to_person, prefect_name=new.prefect_name)):
            return False
    return set(changed) <= {cell.key for cell in source_draft.cells}


def matches_draft_grant(grant, transfers):
    return any(item.one_off and item.request_id == grant.request_id and item.proposal_digest == grant.proposal_digest
        and item.seat == grant.seat and item.to_person == grant.person_id
        and item.reviewed_source.version == grant.source_version and item.reviewed_source.digest == grant.source_digest
        for item in transfers)
