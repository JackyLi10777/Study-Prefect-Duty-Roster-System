"""Admin/Member denial on the existing database/maintenance owner.

The legacy table and Member digest remain unchanged. Separate mode prefixes
keep equal Admin/Member session IDs distinct; Guest never uses this owner.
"""
from datetime import datetime, timezone
import hashlib
import math

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from nicegui_app.access_context import AccessMode
from nicegui_app.persistence.member_sessions import MemberSessionRevocation, merge_revocations
from nicegui_app.persistence.models import MemberSessionRevocationRecord


class MemberSessionStoreUnavailable(RuntimeError):
    """A denial cannot be durably recorded/read; never treat this as success."""


def _digest(principal):
    if principal.mode is not AccessMode.MEMBER or not principal.session_id or principal.expires_at is None:
        raise ValueError("A verified member session is required.")
    # Bind to the immutable gateway session, not the rotating origin signing
    # key: re-signing the same cookie after key rotation must not revive it.
    return hashlib.sha256(b"member-session-revocation-v1\0" + principal.session_id.encode("utf-8")).hexdigest()


def _persistent_digest(principal):
    if principal.mode is AccessMode.MEMBER:
        return _digest(principal)
    if principal.mode is not AccessMode.ADMIN or not principal.session_id or principal.expires_at is None:
        raise ValueError("A verified admin or member session is required.")
    return hashlib.sha256(b"admin-session-revocation-v1\0" + principal.session_id.encode("utf-8")).hexdigest()


def revoke_persistent_session(workflow, principal):
    digest = _persistent_digest(principal)
    principal.require_active()
    now = math.floor(datetime.now(timezone.utc).timestamp())
    entry = MemberSessionRevocation(digest, math.ceil(principal.expires_at.timestamp()), now)
    try:
        # Security cleanup may run while a business backup is pending, but
        # never concurrently with restore or another write-and-backup sequence.
        with workflow.maintenance.serialized_operation(), workflow._session() as session:
            workflow._begin_serialized_write(session)
            session.execute(delete(MemberSessionRevocationRecord).where(MemberSessionRevocationRecord.expires_at <= now))
            merge_revocations(session, (entry,))
            session.commit()
    except (SQLAlchemyError, OSError, RuntimeError) as error:
        raise MemberSessionStoreUnavailable("Session revocation is temporarily unavailable.") from error


def persistent_session_is_revoked(workflow, principal):
    digest = _persistent_digest(principal)
    try:
        with workflow._session() as session:
            # No positive authorization cache: retained callbacks and other
            # processes must observe the next committed revoke immediately.
            return session.scalar(select(MemberSessionRevocationRecord.session_digest)
                .where(MemberSessionRevocationRecord.session_digest == digest)) is not None
    except (SQLAlchemyError, OSError, RuntimeError) as error:
        raise MemberSessionStoreUnavailable("Session revocation status is unavailable.") from error


def revoke_member_session(workflow, principal):
    # Preserve the existing Member-only API contract.
    _digest(principal)
    return revoke_persistent_session(workflow, principal)


def member_session_is_revoked(workflow, principal):
    _digest(principal)
    return persistent_session_is_revoked(workflow, principal)
