"""Resolve live authority once, in the caller's transaction, never from labels."""
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select
from roster_core.collaboration_policy import CollaborationPolicy, decode_policy
from nicegui_app.gateway_identity import ORIGIN_PRINCIPAL_FRESHNESS_SECONDS
from nicegui_app.persistence.models import (LoginIdentityRecord, MemberAccountRecord, PersonRecord, PrefectRecord,
    GlobalGrantRecord, CollaborationPolicyCurrentRecord, CollaborationPolicyRecord)
from nicegui_app.services.workflow_types import WorkflowConflictError


def collaboration_policy(session):
    """Read the existing policy with the caller's transaction and integrity rules."""
    pointer = session.get(CollaborationPolicyCurrentRecord, 1)
    if pointer is None:
        if session.scalar(select(CollaborationPolicyRecord.revision).limit(1)) is not None:
            raise WorkflowConflictError("Collaboration policy pointer is missing.")
        return 0, CollaborationPolicy()
    record = session.get(CollaborationPolicyRecord, pointer.revision)
    if record is None:
        raise WorkflowConflictError("Collaboration policy revision is missing.")
    return record.revision, decode_policy(record.document)


@dataclass(frozen=True)
class MemberBusinessTime:
    utc_now: datetime
    policy_revision: int
    policy: CollaborationPolicy
    reference: datetime | None

    @property
    def membership_date(self):
        # An unconfigured timezone preserves the existing UTC-date fallback;
        # it does not activate timezone-dependent collaboration operations.
        return (self.reference or self.utc_now).date()


def member_business_time(session):
    """One Member authority instant per session, resolved after transaction entry.

    The workflow supplies its clock without changing generic scheduling dates
    or UTC storage. Separate preflight and write sessions resolve independently.
    """
    key = "member_business_time"
    if key not in session.info:
        clock = session.info.get("member_utc_clock")
        if not callable(clock):
            raise WorkflowConflictError("Member authorization clock is unavailable.")
        now = clock()
        revision, policy = collaboration_policy(session)
        reference = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(policy.timezone)) if policy.timezone else None
        session.info[key] = MemberBusinessTime(now, revision, policy, reference)
    return session.info[key]


@dataclass(frozen=True)
class ResolvedActor:
    account: object
    person: object
    identity: object
    membership: object | None
    global_grant: object | None

    def evidence(self):
        return {"accountId": self.account.id, "accountVersion": self.account.version,
            "personId": self.person.id, "identityId": self.identity.id, "identityVersion": self.identity.version,
            "membershipId": self.membership.membership_id if self.membership else None,
            "membershipVersion": self.membership.membership_version if self.membership else None,
            "globalGrantVersion": self.global_grant.version if self.global_grant else None}


def fresh_login_not_before(now):
    """Exclude credentials that could already exist within the accepted clock skew."""
    return int(now.replace(tzinfo=timezone.utc).timestamp()) + ORIGIN_PRINCIPAL_FRESHNESS_SECONDS + 1


def login_credential_is_fresh(identity, principal):
    return not identity.valid_after or (
        principal.provider_token_issued_at is not None and principal.provider_token_issued_at >= identity.valid_after)


def resolve_actor(session, principal, *, head=False, system_admin=False, require_team=True, allow_reader=False):
    identity = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == principal.subject,
        LoginIdentityRecord.bound.is_(True)))
    if (identity is None or not identity.enabled or identity.verified_at is None
            or not login_credential_is_fresh(identity, principal)
            or identity.issuer != (principal.identity_issuer or "synthetic")
            or principal.identity_subject is not None and identity.provider_subject != principal.identity_subject):
        raise PermissionError("This login identity is unavailable.")
    account = session.get(MemberAccountRecord, identity.account_id)
    if account is None or account.status != "active":
        raise PermissionError("This account is suspended or unavailable.")
    person = session.get(PersonRecord, account.prefect_id)
    from nicegui_app.services.directory_identity import membership_on
    membership = membership_on(session, account.prefect_id,
        on=member_business_time(session).membership_date)
    grant = session.get(GlobalGrantRecord, (account.id, "system_administrator"))
    grant = grant if grant and grant.active else None
    if person is None:
        raise PermissionError("The person binding is unavailable.")
    reader_only = account.account_kind == "teacher_reader" and not (membership and membership.active) and grant is None
    if reader_only:
        if not allow_reader:
            raise PermissionError("This account can only read explicitly authorized published rosters.")
        from nicegui_app.persistence.models import TeacherReaderRecord
        from nicegui_app.services.teacher_readers import reader_login_current, validate
        validate(session)
        reader = session.scalar(select(TeacherReaderRecord).where(
            TeacherReaderRecord.account_id == account.id, TeacherReaderRecord.active.is_(True)))
        if reader is None or reader.person_id != person.id or not reader_login_current(session, reader, principal):
            raise PermissionError("Published-roster access has been revoked or is unavailable.")
    if require_team and (membership is None or not membership.active):
        raise PermissionError("An active Study Prefects membership is required.")
    if head and (membership is None or not membership.active or membership.role_code != "head" or account.authority != "head"):
        raise PermissionError("Only the authorized team Head can perform this action.")
    if system_admin and grant is None:
        raise PermissionError("A separate System Administrator grant is required.")
    return ResolvedActor(account, person, identity, membership, grant)


def has_verified_login():
    return select(LoginIdentityRecord.id).where(LoginIdentityRecord.account_id == MemberAccountRecord.id,
        LoginIdentityRecord.bound.is_(True), LoginIdentityRecord.enabled.is_(True),
        LoginIdentityRecord.verified_at.is_not(None)).correlate(MemberAccountRecord).exists()
