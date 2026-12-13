"""Exact receiving-member weekday exception, never general availability."""
from dataclasses import dataclass
from datetime import date
import re
from roster_policy.configurable import parse_business_id
from roster_policy.configurable import BusinessId, SeatKey, TimeWindow


@dataclass(frozen=True)
class WeekdayConsent:
    seat: SeatKey
    person_id: str
    schedule_id: str
    source_version: int
    request_id: str
    proposal_digest: str
    service_start: str
    service_end: str
    room: str | None
    source_kind: str = "publication"
    source_digest: str | None = None

    def __post_init__(self):
        if (not isinstance(self.seat, SeatKey) or type(self.person_id) is not str or not 1 <= len(self.person_id) <= 64
                or type(self.schedule_id) is not str or re.fullmatch(r"ROSTER-[0-9a-f]{32}", self.schedule_id) is None
                or type(self.source_version) is not int or not 1 <= self.source_version <= 2**63-1
                or type(self.request_id) is not str or re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", self.request_id) is None
                or type(self.proposal_digest) is not str or re.fullmatch(r"[0-9a-f]{64}", self.proposal_digest) is None
                or (self.room is not None and type(self.room) is not str)):
            raise ValueError("Weekday consent requires one exact assignment and proposal identity.")
        if (self.source_kind not in {"publication", "draft"}
                or (self.source_kind == "publication" and self.source_digest is not None)
                or (self.source_kind == "draft" and (type(self.source_digest) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", self.source_digest) is None))):
            raise ValueError("Weekday consent must distinguish publication and exact draft evidence.")
        TimeWindow(self.service_start, self.service_end)


def from_scopes(scopes, *, schedule_id, source_version, request_id, proposal_digest, source_kind="publication", source_digest=None):
    result = []
    for item in scopes:
        if (type(item) is not dict or set(item) != {"party", "date", "post", "seatIndex", "personId", "room", "serviceStart", "serviceEnd"}
                or item["party"] not in {"applicant", "recipient"}):
            raise ValueError("One-off consent must state its exact receiving assignment.")
        result.append(WeekdayConsent(SeatKey(date.fromisoformat(item["date"]), parse_business_id(item["post"]), item["seatIndex"]),
            item["personId"], schedule_id, source_version, request_id, proposal_digest,
            item["serviceStart"], item["serviceEnd"], item["room"], source_kind, source_digest))
    if len({item.seat for item in result}) != len(result):
        raise ValueError("One-off consent contains a duplicate receiving assignment.")
    return tuple(sorted(result, key=lambda item: item.seat.value))
