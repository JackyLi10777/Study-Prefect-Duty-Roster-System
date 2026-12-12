"""Private security facts with monotonic recovery, not a business ledger."""
from dataclasses import dataclass
import re

from sqlalchemy import select

from nicegui_app.persistence.models import MemberSessionRevocationRecord


@dataclass(frozen=True)
class MemberSessionRevocation:
    session_digest: str
    expires_at: int
    revoked_at: int


def active_revocations(session, *, now: int) -> tuple[MemberSessionRevocation, ...]:
    # Check even expired records: unreadable/malformed security evidence is not
    # permission to restore an older state and forget potentially live denials.
    result = []
    for row in session.scalars(select(MemberSessionRevocationRecord)):
        if (type(row.session_digest) is not str or re.fullmatch(r"[0-9a-f]{64}", row.session_digest) is None
                or type(row.expires_at) is not int or type(row.revoked_at) is not int
                or not 0 < row.revoked_at <= row.expires_at):
            raise ValueError("Member session revocation evidence is invalid.")
        if row.expires_at > now:
            result.append(MemberSessionRevocation(row.session_digest, row.expires_at, row.revoked_at))
    return tuple(result)


def merge_revocations(session, revocations) -> None:
    """Union denials: never shorten a lifetime or replace the earliest revoke."""
    for entry in revocations:
        existing = session.get(MemberSessionRevocationRecord, entry.session_digest)
        if existing is None:
            session.add(MemberSessionRevocationRecord(session_digest=entry.session_digest,
                expires_at=entry.expires_at, revoked_at=entry.revoked_at))
        else:
            existing.expires_at = max(existing.expires_at, entry.expires_at)
            existing.revoked_at = min(existing.revoked_at, entry.revoked_at)
    session.flush()
    for entry in revocations:
        retained = session.get(MemberSessionRevocationRecord, entry.session_digest)
        if retained is None or retained.expires_at < entry.expires_at or retained.revoked_at > entry.revoked_at:
            raise ValueError("Member session revocation union could not be verified.")
