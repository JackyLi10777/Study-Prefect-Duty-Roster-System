"""SQLAlchemy records for persistent roster operations."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, column_property
from sqlalchemy import and_
from uuid import uuid4


class Base(DeclarativeBase):
    """Base class for the local SQLite schema."""


class HeadContactRevisionRecord(Base):
    __tablename__ = 'head_contact_revisions'
    __table_args__ = (
        ForeignKeyConstraint(['membership_id', 'person_id'], ['team_memberships.membership_id', 'team_memberships.person_id']),
        CheckConstraint('year_start BETWEEN 1 AND 9998'), CheckConstraint('revision>=1'),
    )
    team_id: Mapped[str] = mapped_column(ForeignKey('teams.id'), primary_key=True)
    year_start: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    membership_id: Mapped[str] = mapped_column(String(36), nullable=False)
    person_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_account_id: Mapped[str] = mapped_column(ForeignKey('member_accounts.id'), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(71), nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id', ondelete='RESTRICT'), unique=True, nullable=False)
    review: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class HeadContactCurrentRecord(Base):
    __tablename__ = 'head_contact_current'
    __table_args__ = (ForeignKeyConstraint(['team_id', 'year_start', 'revision'],
        ['head_contact_revisions.team_id', 'head_contact_revisions.year_start', 'head_contact_revisions.revision'], ondelete='RESTRICT'),)
    team_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    year_start: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)


class MembershipClassificationRevisionRecord(Base):
    __tablename__ = 'membership_classification_revisions'
    __table_args__ = (ForeignKeyConstraint(['membership_id', 'person_id'],
        ['team_memberships.membership_id', 'team_memberships.person_id']), CheckConstraint('revision>=1'))
    membership_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    person_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_account_id: Mapped[str] = mapped_column(ForeignKey('member_accounts.id'), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(71), nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id', ondelete='RESTRICT'), unique=True, nullable=False)
    review: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class TeamRecord(Base):
    """Stable scope, independent of accounts and school-year memberships."""
    __tablename__ = "teams"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)


class AvailabilityCollectionRevisionRecord(Base):
    __tablename__ = 'availability_collection_revisions'
    __table_args__ = (
        CheckConstraint("typeof(version)='integer' AND version>=1"),
        CheckConstraint("typeof(year_start)='integer' AND year_start BETWEEN 1 AND 9998"),
        CheckConstraint("is_open IN (0,1)"),
        CheckConstraint("team_id='study_prefects' AND definition_version='first_ever_study_prefect/1' AND limit_codepoints=1000"),
    )
    collection_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[str] = mapped_column(ForeignKey('teams.id', ondelete='RESTRICT'), nullable=False)
    year_start: Mapped[int] = mapped_column(Integer, nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False)
    definition_version: Mapped[str] = mapped_column(String(64), nullable=False)
    limit_codepoints: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_account_id: Mapped[str] = mapped_column(ForeignKey('member_accounts.id', ondelete='RESTRICT'), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(71), nullable=False)
    intent_evidence: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id', ondelete='RESTRICT'), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class AvailabilityCollectionCurrentRecord(Base):
    __tablename__ = 'availability_collection_current'
    __table_args__ = (
        UniqueConstraint('team_id', 'year_start'),
        ForeignKeyConstraint(['collection_id', 'current_version'],
            ['availability_collection_revisions.collection_id', 'availability_collection_revisions.version'], ondelete='RESTRICT'),
    )
    collection_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False)
    team_id: Mapped[str] = mapped_column(ForeignKey('teams.id', ondelete='RESTRICT'), nullable=False)
    year_start: Mapped[int] = mapped_column(Integer, nullable=False)


class AvailabilityResponseRevisionRecord(Base):
    __tablename__ = 'availability_response_revisions'
    __table_args__ = (
        ForeignKeyConstraint(['collection_id', 'collection_version'],
            ['availability_collection_revisions.collection_id', 'availability_collection_revisions.version'], ondelete='RESTRICT'),
        ForeignKeyConstraint(['membership_id', 'person_id'],
            ['team_memberships.membership_id', 'team_memberships.person_id'], ondelete='RESTRICT'),
        CheckConstraint("typeof(revision)='integer' AND revision>=1 AND person_version>=1 AND membership_version>=1"),
        CheckConstraint("typeof(weekday_mask)='integer' AND ((answer_kind='weekdays' AND weekday_mask BETWEEN 1 AND 31) OR (answer_kind='none_available' AND weekday_mask=0))"),
        CheckConstraint("first_ever IS NULL OR first_ever IN (0,1)"),
        CheckConstraint("origin IN ('website','historical') AND (origin<>'website' OR first_ever IS NOT NULL)"),
        CheckConstraint('application_required IN (0,1)'),
        CheckConstraint("definition_version='first_ever_study_prefect/1'"),
        CheckConstraint("content_state IN ('retained','erased')"),
        CheckConstraint("content_state='retained' OR (name_snapshot='' AND class_snapshot='' AND answer_kind='none_available' AND weekday_mask=0 AND explanation='' AND first_ever=0)"),
    )
    collection_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    person_id: Mapped[str] = mapped_column(ForeignKey('prefects.id', ondelete='RESTRICT'), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    membership_id: Mapped[str] = mapped_column(String(36), nullable=False)
    actor_account_id: Mapped[str] = mapped_column(ForeignKey('member_accounts.id', ondelete='RESTRICT'), nullable=False)
    identity_id: Mapped[str] = mapped_column(ForeignKey('login_identities.id', ondelete='RESTRICT'), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(71), nullable=False)
    person_version: Mapped[int] = mapped_column(Integer, nullable=False)
    membership_version: Mapped[int] = mapped_column(Integer, nullable=False)
    name_snapshot: Mapped[str] = mapped_column(String(240), nullable=False)
    class_snapshot: Mapped[str] = mapped_column(String(16), nullable=False)
    answer_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    weekday_mask: Mapped[int] = mapped_column(Integer, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    content_state: Mapped[str] = mapped_column(String(16), nullable=False, default='retained', server_default='retained')
    first_ever: Mapped[bool | None] = mapped_column(Boolean)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    application_required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('0'))
    definition_version: Mapped[str] = mapped_column(String(64), nullable=False)
    intent_evidence: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id', ondelete='RESTRICT'), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class AvailabilityResponseCurrentRecord(Base):
    __tablename__ = 'availability_response_current'
    __table_args__ = (ForeignKeyConstraint(['collection_id', 'person_id', 'revision'],
        ['availability_response_revisions.collection_id', 'availability_response_revisions.person_id',
         'availability_response_revisions.revision'], ondelete='RESTRICT'),)
    collection_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    person_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)


class AvailabilityApplicationRecord(Base):
    """Append-only response application or exact-response Head resolution proof."""
    __tablename__ = 'availability_applications'
    __table_args__ = (
        ForeignKeyConstraint(['collection_id', 'person_id', 'response_revision'],
            ['availability_response_revisions.collection_id', 'availability_response_revisions.person_id',
             'availability_response_revisions.revision'], ondelete='RESTRICT'),
        ForeignKeyConstraint(['membership_id', 'person_id'],
            ['team_memberships.membership_id', 'team_memberships.person_id'], ondelete='RESTRICT'),
        CheckConstraint("status IN ('applied','pending')"),
        CheckConstraint('membership_version_before>=1 AND membership_version_after>=membership_version_before'),
        Index('ix_availability_application_response', 'collection_id', 'person_id', 'response_revision'),
        UniqueConstraint('resolution_of'),
    )
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id', ondelete='RESTRICT'), primary_key=True)
    collection_id: Mapped[str] = mapped_column(String(36), nullable=False)
    person_id: Mapped[str] = mapped_column(String(64), nullable=False)
    response_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    membership_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    before_days: Mapped[str] = mapped_column(Text, nullable=False)
    after_days: Mapped[str] = mapped_column(Text, nullable=False)
    ledger_sequences: Mapped[str] = mapped_column(Text, nullable=False)
    conflicts: Mapped[str] = mapped_column(Text, nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(71), nullable=False)
    actor_account_id: Mapped[str] = mapped_column(ForeignKey('member_accounts.id', ondelete='RESTRICT'), nullable=False)
    intent_evidence: Mapped[str] = mapped_column(Text, nullable=False)
    membership_version_before: Mapped[int] = mapped_column(Integer, nullable=False)
    membership_version_after: Mapped[int] = mapped_column(Integer, nullable=False)
    resolution_of: Mapped[str | None] = mapped_column(ForeignKey('availability_applications.command_id', ondelete='RESTRICT'))
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class AvailabilityChangeRecord(Base):
    """Committed ordered deltas; pending requests never enter this ledger."""
    __tablename__ = "availability_changes"
    __table_args__ = (
        ForeignKeyConstraint(["membership_id", "person_id"], ["team_memberships.membership_id", "team_memberships.person_id"], name="fk_change_membership_person"),
        CheckConstraint("rule_profile IN ('weekly','cp')", name="ck_availability_profile"),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_availability_weekday"),
        CheckConstraint("(start_date IS NULL AND end_date IS NULL) OR "
            "(start_date IS NOT NULL AND end_date IS NOT NULL AND start_date <= end_date)", name="ck_availability_dates"),
        Index("ix_availability_scope", "team_id", "rule_profile", "person_id", "sequence"),
        {"sqlite_autoincrement": True},
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id"), nullable=False)
    person_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    membership_id: Mapped[str] = mapped_column(String(36), nullable=False)
    rule_profile: Mapped[str] = mapped_column(String(16), nullable=False)
    weekday: Mapped[int] = mapped_column(Integer, nullable=False)
    allowed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    request_id: Mapped[str | None] = mapped_column(ForeignKey("availability_reductions.id"))
    committed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class MemberSessionRevocationRecord(Base):
    """Expiry-bounded denial, independent of mailbox/account activation."""
    __tablename__ = "member_session_revocations"
    __table_args__ = (
        CheckConstraint("length(session_digest) = 64 AND session_digest NOT GLOB '*[^0-9a-f]*'",
            name="ck_member_session_digest"),
        CheckConstraint("typeof(expires_at) = 'integer' AND typeof(revoked_at) = 'integer' "
            "AND revoked_at > 0 AND expires_at >= revoked_at", name="ck_member_session_times"),
        Index("ix_member_session_expiry", "expires_at"),
    )
    session_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[int] = mapped_column(Integer, nullable=False)
    revoked_at: Mapped[int] = mapped_column(Integer, nullable=False)


class CustomTemplateRevisionRecord(Base):
    __tablename__ = "custom_template_revisions"
    __table_args__ = (
        CheckConstraint("typeof(version) = 'integer' AND version >= 1", name="ck_custom_template_version"),
        UniqueConstraint("command_id", name="uq_custom_template_command"),
    )
    template_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)


class MemberEmailRecord(Base):
    """Authorized roster mailbox; not proof that its owner has signed in."""
    __tablename__ = "member_emails"
    __table_args__ = (UniqueConstraint("email", name="uq_member_email"), UniqueConstraint("subject", name="uq_member_mailbox_subject"))
    prefect_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), primary_key=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    subject: Mapped[str] = mapped_column(String(71), nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)


class MemberAccountRecord(Base):
    __tablename__ = "member_accounts"
    __table_args__ = (
        UniqueConstraint("prefect_id", name="uq_member_account_person"),
        UniqueConstraint("subject", name="uq_member_account_subject"),
        CheckConstraint("status IN ('active', 'suspended')", name="ck_member_status"),
        CheckConstraint("authority IN ('member', 'head')", name="ck_member_authority"),
        CheckConstraint("account_kind IN ('member', 'teacher_reader')", name="ck_member_account_kind"),
        CheckConstraint("version >= 1", name="ck_member_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    prefect_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    subject: Mapped[str] = mapped_column(String(71), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    authority: Mapped[str] = mapped_column(String(16), nullable=False)
    account_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="member", server_default="member")
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)


class LoginIdentityRecord(Base):
    """A bound mailbox remains owned when its login is disabled."""
    __tablename__ = "login_identities"
    __table_args__ = (
        UniqueConstraint("issuer", "provider_subject", name="uq_login_provider"),
        Index("uq_login_bound_email", "email", unique=True, sqlite_where=text("bound = 1")),
        CheckConstraint("version >= 1", name="ck_login_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    account_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    mailbox_subject: Mapped[str] = mapped_column(String(71), nullable=False)
    issuer: Mapped[str] = mapped_column(String(320), nullable=False)
    provider_subject: Mapped[str | None] = mapped_column(String(320))
    subject: Mapped[str | None] = mapped_column(String(71), unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    bound: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    valid_after: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)


class TeacherReaderRecord(Base):
    """Explicit Study Prefects published-roster capability; no team membership."""
    __tablename__ = "teacher_reader_current"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    person_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False, unique=True)
    account_id: Mapped[str | None] = mapped_column(ForeignKey("member_accounts.id"), unique=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False, unique=True)
    mailbox_subject: Mapped[str] = mapped_column(String(71), nullable=False, unique=True)
    issuer: Mapped[str] = mapped_column(String(320), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    __table_args__ = (CheckConstraint("typeof(version)='integer' AND version >= 1", name="ck_reader_version"),
                     CheckConstraint('active IN (0,1)', name='ck_reader_active'))


class TeacherReaderRevisionRecord(Base):
    __tablename__ = "teacher_reader_revisions"
    reader_id: Mapped[str] = mapped_column(ForeignKey("teacher_reader_current.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False, unique=True)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    __table_args__ = (CheckConstraint("typeof(version)='integer' AND version >= 1", name="ck_reader_revision"),)


class LoginTransferRecord(Base):
    __tablename__ = "login_transfers"
    login_id: Mapped[str] = mapped_column(ForeignKey("login_identities.id"), primary_key=True)
    source_account_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    target_account_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    authorizer_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    authorizer_grant_version: Mapped[int] = mapped_column(Integer, nullable=False)
    state_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    minimum_issued_at: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    __table_args__ = (CheckConstraint("source_account_id != target_account_id", name="ck_transfer_distinct"),
        CheckConstraint("status IN ('pending','completed','cancelled')", name="ck_transfer_status"),
        CheckConstraint("version >= 1", name="ck_transfer_version"))


class GlobalGrantRecord(Base):
    __tablename__ = "global_grants"
    account_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), primary_key=True)
    grant: Mapped[str] = mapped_column(String(32), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    __table_args__ = (CheckConstraint("grant IN ('system_administrator','teacher_attendance_exception')", name="ck_global_grant"),
                      CheckConstraint("version >= 1", name="ck_global_grant_version"))


class IdentitySecurityEventRecord(Base):
    __tablename__ = "identity_security_events"
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False, unique=True)
    actor_account_id: Mapped[str | None] = mapped_column(ForeignKey("member_accounts.id"))
    target_account_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    __table_args__ = ({"sqlite_autoincrement": True},)


class PersonNoticeRecord(Base):
    """Durable notice to a person, including people without a login account."""
    __tablename__ = "person_notices"
    __table_args__ = (CheckConstraint("typeof(state_version)='integer' AND state_version BETWEEN 0 AND 9223372036854775807",
        name="ck_person_notice_state_version"),)
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    person_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class AvailabilityReductionRecord(Base):
    """Permanent removal intent and terminal decision; additions live in canonical availability."""
    __tablename__ = "availability_reductions"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected', 'withdrawn')", name="ck_availability_reduction_status"),
        CheckConstraint("version >= 1", name="ck_availability_reduction_version"),
        Index("ix_availability_reduction_queue", "status", "created_at"),
        Index("ix_availability_reduction_person", "prefect_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    prefect_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    applicant_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    reviewed_person_version: Mapped[int] = mapped_column(Integer, nullable=False)
    intent: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False, unique=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_actor_id: Mapped[str | None] = mapped_column(ForeignKey("member_accounts.id"))
    decision: Mapped[str | None] = mapped_column(Text)
    decision_command_id: Mapped[str | None] = mapped_column(ForeignKey("operation_commands.command_id"), unique=True)


class CollaborationPolicyRecord(Base):
    __tablename__ = "collaboration_policy_revisions"
    __table_args__ = (CheckConstraint("revision >= 1", name="ck_collaboration_revision"),)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class CollaborationPolicyCurrentRecord(Base):
    __tablename__ = "collaboration_policy_current"
    __table_args__ = (CheckConstraint("id = 1", name="ck_collaboration_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(ForeignKey("collaboration_policy_revisions.revision"), nullable=False)


class MemberExchangeRecord(Base):
    __tablename__ = "member_exchanges"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_exchange_version"),
        CheckConstraint("status IN ('WAITING_RECIPIENT','WAITING_HEAD','AWAITING_PUBLICATION','APPLIED','DECLINED','CANCELLED','EXPIRED','INVALIDATED','NEEDS_RECONFIRMATION')", name="ck_exchange_status"),
        CheckConstraint("applicant_id != recipient_id", name="ck_exchange_distinct_parties"),
        CheckConstraint("(schedule_id IS NOT NULL AND draft_id IS NULL AND COALESCE(json_extract(document, '$.kind'), 'DIRECT') != 'DRAFT_RECIPROCAL_RETURN') OR (schedule_id IS NULL AND draft_id IS NOT NULL AND COALESCE(json_extract(document, '$.kind'), '') = 'DRAFT_RECIPROCAL_RETURN' AND COALESCE(json_extract(document, '$.draftId'), '') = draft_id)", name="ck_exchange_exact_source"),
        UniqueConstraint("id", "draft_id", name="uq_exchange_draft_source"),
        CheckConstraint("final_deadline IS NOT NULL OR COALESCE(json_extract(document, '$.kind'), 'DIRECT') = 'RECIPROCAL_WAIVER'", name="ck_exchange_cutoff_required"),
        Index("ix_exchange_applicant", "applicant_id", "created_at"),
        Index("ix_exchange_recipient", "recipient_id", "created_at"),
        Index("ix_exchange_schedule_status", "schedule_id", "status"),
        Index("ix_exchange_draft_status", "draft_id", "status"),
        Index("ix_exchange_deadline", "status", "reply_deadline"),
        Index("ix_exchange_final_deadline", "status", "final_deadline"),
        Index("ix_exchange_recheck", "needs_recheck", "status", "updated_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    schedule_id: Mapped[str | None] = mapped_column(ForeignKey("publication_series.schedule_id"))
    draft_id: Mapped[str | None] = mapped_column(ForeignKey("dated_draft_current.schedule_id"))
    applicant_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    recipient_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    policy_revision: Mapped[int] = mapped_column(ForeignKey("collaboration_policy_revisions.revision"), nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    reply_deadline: Mapped[datetime | None] = mapped_column(DateTime)
    final_deadline: Mapped[datetime | None] = mapped_column(DateTime)
    needs_recheck: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False, unique=True)


class ExchangeReservationRecord(Base):
    __tablename__ = "exchange_reservations"
    __table_args__ = (Index("ix_exchange_reservation_owner", "request_id"),)
    schedule_id: Mapped[str] = mapped_column(ForeignKey("publication_series.schedule_id"), primary_key=True)
    duty_date: Mapped[date] = mapped_column(Date, primary_key=True)
    business: Mapped[str] = mapped_column(String(64), primary_key=True)
    seat_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(ForeignKey("member_exchanges.id"), nullable=False)


class DraftExchangeReservationRecord(Base):
    __tablename__ = "draft_exchange_reservations"
    __table_args__ = (
        ForeignKeyConstraint(["request_id", "draft_id"], ["member_exchanges.id", "member_exchanges.draft_id"], name="fk_draft_claim_owner"),
        Index("ix_draft_exchange_reservation_owner", "request_id"),
    )
    draft_id: Mapped[str] = mapped_column(ForeignKey("dated_draft_current.schedule_id"), primary_key=True)
    duty_date: Mapped[date] = mapped_column(Date, primary_key=True)
    business: Mapped[str] = mapped_column(String(64), primary_key=True)
    seat_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), nullable=False)


class ExchangeEventRecord(Base):
    __tablename__ = "exchange_events"
    request_id: Mapped[str] = mapped_column(ForeignKey("member_exchanges.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(ForeignKey("member_accounts.id"))
    actor_basis: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)


class MemberNotificationRecord(Base):
    __tablename__ = "member_notifications"
    __table_args__ = (Index("ix_member_notification_account", "account_id", "created_at"),
        Index("ix_member_notification_unread", "account_id", "read_at", "created_at"),
        CheckConstraint("scope IN ('exchange','reciprocal')", name="ck_notification_scope"),
        CheckConstraint("typeof(state_version)='integer' AND state_version BETWEEN 0 AND 9223372036854775807",
            name="ck_member_notice_state_version"))
    scope: Mapped[str] = mapped_column(String(16), primary_key=True, default="exchange", server_default="exchange")
    request_id: Mapped[str] = mapped_column(ForeignKey("member_exchanges.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class NotificationStateHistoryRecord(Base):
    """Frozen per-owner inbox actions; never alters the source event or consent."""
    __tablename__ = "notification_state_history"
    __table_args__ = (
        UniqueConstraint("owner_kind", "owner_id", "scope", "request_id", "version", "sequence",
            name="uq_notice_state_sequence"),
        UniqueConstraint("command_id", "owner_kind", "owner_id", "scope", "request_id", "version",
            name="uq_notice_state_command"),
        CheckConstraint("owner_kind IN ('account','person')", name="ck_notice_state_owner"),
        CheckConstraint("scope IN ('exchange','reciprocal','person')", name="ck_notice_state_scope"),
        CheckConstraint("(owner_kind='person') = (scope='person')", name="ck_notice_state_owner_scope"),
        CheckConstraint("typeof(version)='integer' AND version BETWEEN 1 AND 9223372036854775807",
            name="ck_notice_state_business_version"),
        CheckConstraint("typeof(sequence)='integer' AND sequence BETWEEN 1 AND 9223372036854775807",
            name="ck_notice_state_sequence"),
        Index("ix_notice_state_owner", "owner_kind", "owner_id", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class ReciprocalObligationRecord(Base):
    __tablename__ = "reciprocal_obligations"
    __table_args__ = (CheckConstraint("version>=1"), CheckConstraint("first_publication_version>=2"),
        CheckConstraint("(ownership_version IS NULL AND obligor_person_id IS NULL AND entitled_person_id IS NULL) OR "
            "(ownership_version IS NOT NULL AND typeof(ownership_version) = 'integer' AND ownership_version >= 2 AND ownership_version <= version AND obligor_person_id IS NOT NULL AND entitled_person_id IS NOT NULL "
            "AND obligor_person_id <> entitled_person_id)", name="ck_obligation_ownership"),
        CheckConstraint("status IN ('WAITING_RETURN','RETURN_PROPOSED','RETURN_EFFECTIVE','FULFILLED','UNFULFILLED','WAIVED','CANCELLED','NEEDS_COORDINATION')"),
        Index("ix_reciprocal_status", "status", "updated_at"), Index("ix_reciprocal_return_request", "return_request_id", unique=True),
        Index("ix_reciprocal_due", "status", "due_at"), Index("ix_reciprocal_waiver_request", "waiver_request_id", unique=True))
    id: Mapped[str] = mapped_column(ForeignKey("member_exchanges.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    first_publication_version: Mapped[int] = mapped_column(Integer, nullable=False)
    return_request_id: Mapped[str | None] = mapped_column(ForeignKey("member_exchanges.id"))
    return_document: Mapped[str | None] = mapped_column(Text)
    due_at: Mapped[datetime | None] = mapped_column(DateTime)
    exception_version: Mapped[int | None] = mapped_column(Integer)
    waiver_request_id: Mapped[str | None] = mapped_column(ForeignKey("member_exchanges.id"))
    # Current responsibility is separate from immutable first-cover actors.
    obligor_person_id: Mapped[str | None] = mapped_column(ForeignKey("prefects.id"))
    entitled_person_id: Mapped[str | None] = mapped_column(ForeignKey("prefects.id"))
    ownership_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class ReciprocalEventRecord(Base):
    __tablename__ = "reciprocal_events"
    obligation_id: Mapped[str] = mapped_column(ForeignKey("reciprocal_obligations.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(ForeignKey("member_accounts.id"))
    actor_basis: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)


class PublicationSeriesRecord(Base):
    __tablename__ = "publication_series"
    __table_args__ = (UniqueConstraint("source_draft_id", name="uq_publication_source_draft"),)

    schedule_id: Mapped[str] = mapped_column(String(39), primary_key=True)
    source_draft_id: Mapped[str] = mapped_column(ForeignKey("dated_draft_current.schedule_id"), nullable=False)


class PublicationRevisionRecord(Base):
    __tablename__ = "publication_revisions"
    __table_args__ = (
        CheckConstraint("typeof(version) = 'integer' AND version BETWEEN 1 AND 9223372036854775807", name="ck_publication_version"),
        ForeignKeyConstraint(["source_draft_id", "source_draft_version"],
                             ["dated_draft_revisions.schedule_id", "dated_draft_revisions.version"], name="fk_publication_source_revision"),
        UniqueConstraint("command_id", name="uq_publication_command"),
    )

    schedule_id: Mapped[str] = mapped_column(ForeignKey("publication_series.schedule_id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_draft_id: Mapped[str] = mapped_column(String(38), nullable=False)
    source_draft_version: Mapped[int] = mapped_column(Integer, nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class PublicationNoticeEventRecord(Base):
    """Frozen same-transaction audience for every immutable publication revision."""
    __tablename__ = "publication_notice_events"
    __table_args__ = (
        ForeignKeyConstraint(["schedule_id", "version"],
            ["publication_revisions.schedule_id", "publication_revisions.version"], ondelete="RESTRICT"),
        UniqueConstraint("schedule_id", "version"),
        CheckConstraint("length(event_id)=64 AND event_id NOT GLOB '*[^0-9a-f]*'"),
        CheckConstraint("typeof(version)='integer' AND version BETWEEN 1 AND 9223372036854775807"),
    )
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id", ondelete="RESTRICT"), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    schedule_id: Mapped[str] = mapped_column(String(39), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class PublicationCurrentRecord(Base):
    __tablename__ = "publication_current"
    __table_args__ = (
        ForeignKeyConstraint(["schedule_id", "version"], ["publication_revisions.schedule_id", "publication_revisions.version"],
                             name="fk_publication_current"),
    )

    schedule_id: Mapped[str] = mapped_column(String(39), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)


class PublicationOccupancyRecord(Base):
    """Rebuildable final-state index, never an accounting authority."""
    __tablename__ = "publication_occupancy"
    __table_args__ = (
        ForeignKeyConstraint(["schedule_id", "version"], ["publication_revisions.schedule_id", "publication_revisions.version"],
                             name="fk_occupancy_publication"),
        CheckConstraint("mode IN ('weekly', 'cp')", name="ck_occupancy_mode"),
        CheckConstraint("typeof(seat_index) = 'integer' AND seat_index >= 1", name="ck_occupancy_seat"),
        UniqueConstraint("schedule_id", "duty_date", "business", "seat_index", name="uq_occupancy_seat"),
        CheckConstraint("typeof(start_minute) = 'integer' AND typeof(end_minute) = 'integer' AND 0 <= start_minute AND start_minute < end_minute AND end_minute <= 1440", name="ck_occupancy_interval"),
        Index("ix_occupancy_person_interval", "person_id", "duty_date", "start_minute", "end_minute"),
    )

    person_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    duty_date: Mapped[date] = mapped_column(Date, primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    schedule_id: Mapped[str] = mapped_column(String(39), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    business: Mapped[str] = mapped_column(String(40), primary_key=True)
    seat_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id"), nullable=False)
    start_minute: Mapped[int] = mapped_column(Integer, nullable=False)
    end_minute: Mapped[int] = mapped_column(Integer, nullable=False)


class PublicationRebuildRecord(Base):
    """Explicit withdrawal-to-draft proof, committed with that draft revision."""
    __tablename__ = "publication_rebuilds"
    __table_args__ = (
        ForeignKeyConstraint(["schedule_id", "withdrawn_version"],
                             ["publication_revisions.schedule_id", "publication_revisions.version"]),
        ForeignKeyConstraint(["draft_id", "first_draft_version"],
                             ["dated_draft_revisions.schedule_id", "dated_draft_revisions.version"]),
        UniqueConstraint("command_id", name="uq_publication_rebuild_command"),
    )
    schedule_id: Mapped[str] = mapped_column(String(39), primary_key=True)
    withdrawn_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    draft_id: Mapped[str] = mapped_column(String(38), nullable=False)
    first_draft_version: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)


class SchoolYearPolicyRevisionRecord(Base):
    """Immutable canonical settings history, owned by the formal schema."""

    __tablename__ = "school_year_policy_revisions"
    __table_args__ = (
        CheckConstraint("typeof(year_start) = 'integer' AND year_start BETWEEN 1 AND 9998", name="ck_policy_revision_year"),
        CheckConstraint("typeof(revision) = 'integer' AND revision BETWEEN 1 AND 9223372036854775807", name="ck_policy_revision_number"),
    )

    year_start: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    document: Mapped[str] = mapped_column(Text, nullable=False)


class SchoolYearPolicyCurrentRecord(Base):
    """One current pointer per initialized school year."""

    __tablename__ = "school_year_policy_current"
    __table_args__ = (
        ForeignKeyConstraint(
            ["year_start", "revision"],
            ["school_year_policy_revisions.year_start", "school_year_policy_revisions.revision"],
            name="fk_policy_current_revision",
        ),
    )

    year_start: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)


class PersonRecord(Base):
    """Stable identity. The historical table name keeps existing person FKs intact."""
    __tablename__ = "prefects"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name_zh: Mapped[str] = mapped_column(String(120))
    name_en: Mapped[str | None] = mapped_column(String(120), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class PersonSourceMappingRecord(Base):
    """Reviewed external row identity; display names are never lookup keys."""
    __tablename__ = "person_source_mappings"
    namespace: Mapped[str] = mapped_column(String(120), primary_key=True)
    source_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    person_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    __table_args__ = (CheckConstraint("version >= 1", name="ck_source_mapping_version"),)


class PersonCorrectionRecord(Base):
    """Immutable evidence; never rewrite older actors, consent or publications."""
    __tablename__ = "person_corrections"
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), primary_key=True)
    actor_account_id: Mapped[str] = mapped_column(ForeignKey("member_accounts.id"), nullable=False)
    person_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class PersonMergeRecord(Base):
    __tablename__ = "person_merges"
    source_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), primary_key=True)
    target_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    restoration: Mapped[str] = mapped_column(Text, nullable=False)
    after_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    __table_args__ = (CheckConstraint("source_id != target_id", name="ck_merge_distinct"),
                     CheckConstraint("version >= 1", name="ck_merge_version"))


class TeamMembershipRecord(Base):
    """One school-year participation/profile; never an account or a person copy."""
    __tablename__ = "team_memberships"
    __table_args__ = (
        CheckConstraint("role_code IN ('head', 'assistant_head', 'study_prefect')", name="ck_prefect_role_code"),
        CheckConstraint("year_start BETWEEN 1 AND 9998", name="ck_membership_year"),
        CheckConstraint("starts_on < ends_before", name="ck_membership_dates"),
        CheckConstraint("membership_version >= 1", name="ck_membership_version"),
        UniqueConstraint("person_id", "team_id", "year_start", name="uq_membership_year"),
        UniqueConstraint("membership_id", "person_id", name="uq_membership_person"),
        Index("uq_membership_current", "person_id", "team_id", unique=True, sqlite_where=text("is_current = 1")),
        Index(
            "uq_prefects_active_assist_fixed_weekday",
            "team_id", "year_start", "fixed_general_duty",
            unique=True,
            sqlite_where=text(
                "active = 1 AND is_current = 1 AND role_code = 'assistant_head' "
                "AND fixed_general_duty <> 'NONE'"
            ),
        ),
    )
    membership_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    person_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id"), nullable=False, default="study_prefects")
    year_start: Mapped[int] = mapped_column(Integer, nullable=False)
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_before: Mapped[date] = mapped_column(Date, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    membership_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    form: Mapped[str] = mapped_column(String(8))
    class_name: Mapped[str] = mapped_column(String(16))
    role_code: Mapped[str] = mapped_column(String(32))
    history_weight: Mapped[float] = mapped_column(Float, default=0.0)
    history_duties: Mapped[int] = mapped_column(Integer, default=0)
    history_weight_anchor: Mapped[float] = mapped_column(Float, default=0.0)
    history_duties_anchor: Mapped[int] = mapped_column(Integer, default=0)
    needs_mentoring: Mapped[bool] = mapped_column(Boolean, default=False)
    fixed_general_duty: Mapped[str] = mapped_column(String(16), default="NONE")
    remarks: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class PrefectRecord(Base):
    """Current Study directory projection over the sole identity/profile tables.

    Existing directory reads retain their shape. Membership services use the
    dated table directly; there is no duplicated name or eligibility writer.
    """
    __table__ = PersonRecord.__table__.join(TeamMembershipRecord.__table__, and_(
        PersonRecord.id == TeamMembershipRecord.person_id,
        TeamMembershipRecord.team_id == "study_prefects",
        TeamMembershipRecord.is_current.is_(True)))
    __mapper_args__ = {"primary_key": [PersonRecord.__table__.c.id]}
    id = column_property(PersonRecord.__table__.c.id, TeamMembershipRecord.__table__.c.person_id)


class DatedPersonRecord(Base):
    """Identity/profile projection keyed by membership, not directory selection."""
    __table__ = PersonRecord.__table__.join(TeamMembershipRecord.__table__,
        PersonRecord.id == TeamMembershipRecord.person_id)
    __mapper_args__ = {"primary_key": [TeamMembershipRecord.__table__.c.membership_id]}
    id = column_property(PersonRecord.__table__.c.id, TeamMembershipRecord.__table__.c.person_id)


class PrefectAvailabilityRecord(Base):
    __tablename__ = "prefect_availability"
    __table_args__ = (
        UniqueConstraint("membership_id", "day", name="uq_prefect_availability"),
        ForeignKeyConstraint(["membership_id", "prefect_id"], ["team_memberships.membership_id", "team_memberships.person_id"], name="fk_baseline_membership_person"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prefect_id: Mapped[str] = mapped_column(ForeignKey("prefects.id", ondelete="CASCADE"))
    membership_id: Mapped[str] = mapped_column(String(36), nullable=False)
    day: Mapped[str] = mapped_column(String(16))


class DatedDraftRevisionRecord(Base):
    """Immutable dated drafts; CP activity policy is owned by its frozen document."""

    __tablename__ = "dated_draft_revisions"
    __table_args__ = (
        CheckConstraint("typeof(version) = 'integer' AND version BETWEEN 1 AND 9223372036854775807", name="ck_dated_draft_version"),
        CheckConstraint("(mode = 'weekly' AND weekly_policy_revision IS NOT NULL AND weekly_policy_revision = policy_revision) OR (mode IN ('cp', 'custom') AND weekly_policy_revision IS NULL)", name="ck_dated_policy_mode"),
        ForeignKeyConstraint(["year_start", "weekly_policy_revision"],
                             ["school_year_policy_revisions.year_start", "school_year_policy_revisions.revision"],
                             name="fk_dated_draft_policy"),
    )
    schedule_id: Mapped[str] = mapped_column(String(38), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    year_start: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    weekly_policy_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mode: Mapped[str] = mapped_column(String(8), nullable=False, default="weekly", server_default="weekly")
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), unique=True, nullable=False)


class DatedDraftCurrentRecord(Base):
    __tablename__ = "dated_draft_current"
    __table_args__ = (
        ForeignKeyConstraint(["schedule_id", "version"], ["dated_draft_revisions.schedule_id", "dated_draft_revisions.version"],
                             name="fk_dated_draft_current"),
        CheckConstraint("mode IN ('weekly', 'cp', 'custom')", name="ck_dated_current_mode"),
        Index("uq_dated_draft_week", "week_start", unique=True, sqlite_where=text("mode = 'weekly'")),
    )
    schedule_id: Mapped[str] = mapped_column(String(38), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    week_start: Mapped[date] = mapped_column(Date, nullable=False)
    mode: Mapped[str] = mapped_column(String(8), nullable=False, default="weekly", server_default="weekly")


class RosterWeekRecord(Base):
    __tablename__ = "roster_weeks"
    __table_args__ = (
        CheckConstraint(
            "history_priority_multiplier >= 0.8 AND history_priority_multiplier <= 2.0",
            name="ck_roster_week_history_priority_multiplier",
        ),
        CheckConstraint(
            "status IN ('draft', 'published', 'withdrawn')",
            name="ck_roster_week_status",
        ),
        CheckConstraint(
            "assist_assignment_mode IN ('legacy_fixed_weekday', 'flexible_weekly')",
            name="ck_roster_week_assist_assignment_mode",
        ),
        Index(
            "uq_roster_weeks_active_week_start",
            "week_start",
            unique=True,
            sqlite_where=text("status IN ('draft', 'published')"),
        ),
        Index("ix_roster_weeks_status_week_start_id", "status", "week_start", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    week_start: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    version: Mapped[int] = mapped_column(Integer, default=1)
    policy_version: Mapped[str] = mapped_column(String(32))
    history_priority_multiplier: Mapped[float] = mapped_column(Float, default=1.0, server_default="1.0")
    assist_assignment_mode: Mapped[str] = mapped_column(
        String(32),
        default="legacy_fixed_weekday",
        server_default="legacy_fixed_weekday",
    )
    generated_at: Mapped[datetime] = mapped_column(DateTime)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    withdrawal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class RosterAssignmentRecord(Base):
    __tablename__ = "roster_assignments"
    __table_args__ = (UniqueConstraint("roster_week_id", "day", "post_code", "slot_index", name="uq_roster_slot"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    roster_week_id: Mapped[int] = mapped_column(ForeignKey("roster_weeks.id", ondelete="CASCADE"))
    day: Mapped[str] = mapped_column(String(16))
    post_code: Mapped[str] = mapped_column(String(32))
    slot_index: Mapped[int] = mapped_column(Integer, default=1)
    prefect_id: Mapped[str | None] = mapped_column(ForeignKey("prefects.id", ondelete="SET NULL"), nullable=True)
    prefect_name_snapshot: Mapped[str] = mapped_column(String(120))
    prefect_role_snapshot: Mapped[str | None] = mapped_column(String(32), nullable=True)
    weight: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="active")


class RosterDayClosureRecord(Base):
    """An operator-approved whole-day exception for one roster week."""

    __tablename__ = "roster_day_closures"
    __table_args__ = (
        UniqueConstraint("roster_week_id", "day", name="uq_roster_day_closure"),
        CheckConstraint(
            "day IN ('MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY')",
            name="ck_roster_day_closure_day",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    roster_week_id: Mapped[int] = mapped_column(
        ForeignKey("roster_weeks.id", ondelete="CASCADE")
    )
    day: Mapped[str] = mapped_column(String(16))
    reason_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class RosterSlotExceptionRecord(Base):
    """An operator-approved unavailable duty slot for one roster week."""

    __tablename__ = "roster_slot_exceptions"
    __table_args__ = (
        UniqueConstraint(
            "roster_week_id",
            "day",
            "post_code",
            "slot_index",
            name="uq_roster_slot_exception",
        ),
        CheckConstraint(
            "day IN ('MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY')",
            name="ck_roster_slot_exception_day",
        ),
        CheckConstraint("kind = 'unavailable'", name="ck_roster_slot_exception_kind"),
        CheckConstraint(
            "(post_code IN ('ASSIST_IN_CHARGE', 'ROOM_302') AND slot_index = 1) OR "
            "(post_code IN ('ROOM_303', 'ROOM_202') AND slot_index IN (1, 2))",
            name="ck_roster_slot_exception_cell",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    roster_week_id: Mapped[int] = mapped_column(
        ForeignKey("roster_weeks.id", ondelete="CASCADE")
    )
    day: Mapped[str] = mapped_column(String(16))
    post_code: Mapped[str] = mapped_column(String(32))
    slot_index: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(24), default="unavailable", server_default="unavailable")
    reason_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class FairnessLedgerRecord(Base):
    __tablename__ = "fairness_ledger"
    __table_args__ = (
        Index("ix_fairness_ledger_prefect_id", "prefect_id"),
        Index(
            "ix_fairness_ledger_roster_week_created_id",
            "roster_week_id",
            "created_at",
            "id",
        ),
        UniqueConstraint(
            "operation_id",
            "assignment_id",
            "prefect_id",
            "event_type",
            name="uq_fairness_operation_entry",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prefect_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"))
    roster_week_id: Mapped[int] = mapped_column(ForeignKey("roster_weeks.id"))
    assignment_id: Mapped[int | None] = mapped_column(ForeignKey("roster_assignments.id"), nullable=True)
    delta: Mapped[float] = mapped_column(Float)
    duty_delta: Mapped[int] = mapped_column(Integer, default=0)
    event_type: Mapped[str] = mapped_column(String(48))
    source_type: Mapped[str] = mapped_column(String(32))
    source_id: Mapped[str] = mapped_column(String(64))
    operation_id: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime)


class LeaveAdjustmentRecord(Base):
    __tablename__ = "leave_adjustments"
    __table_args__ = (
        UniqueConstraint("command_id", name="uq_leave_adjustment_command"),
        Index(
            "ix_leave_adjustments_roster_week_created_id",
            "roster_week_id",
            "created_at",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    roster_week_id: Mapped[int] = mapped_column(ForeignKey("roster_weeks.id"))
    assignment_id: Mapped[int] = mapped_column(ForeignKey("roster_assignments.id"))
    original_prefect_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    original_prefect_name: Mapped[str] = mapped_column(String(120))
    replacement_prefect_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    replacement_prefect_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))
    command_id: Mapped[str] = mapped_column(String(64))
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    committed_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class LeaveDeclarationRecord(Base):
    """A pre-generation absence constraint for a specific roster week."""

    __tablename__ = "leave_declarations"
    __table_args__ = (
        UniqueConstraint("week_start", "prefect_id", "day", name="uq_leave_declaration"),
        CheckConstraint("version >= 1", name="ck_leave_declaration_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    week_start: Mapped[date] = mapped_column(Date)
    prefect_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"))
    day: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class AuditEventRecord(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_command_id", "command_id"),
        Index("ix_audit_events_request_reference", "request_reference"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(64))
    roster_week_id: Mapped[int | None] = mapped_column(ForeignKey("roster_weeks.id"), nullable=True)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    actor_subject: Mapped[str | None] = mapped_column(String(160), nullable=True)
    actor_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    command_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime)


class BackupRunRecord(Base):
    __tablename__ = "backup_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(64))
    roster_week_id: Mapped[int | None] = mapped_column(ForeignKey("roster_weeks.id"), nullable=True)
    backup_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    success: Mapped[bool] = mapped_column(Boolean)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


Index(
    "ix_backup_runs_created_id",
    BackupRunRecord.created_at.desc(),
    BackupRunRecord.id.desc(),
)


class OperationCommandRecord(Base):
    """A durable receipt binding one idempotency key to one canonical command."""

    __tablename__ = "operation_commands"
    __table_args__ = (
        CheckConstraint("typeof(backup_policy_version) = 'integer' AND backup_policy_version IN (1, 2)",
                        name="ck_command_backup_policy_version"),
    )

    command_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    operation_type: Mapped[str] = mapped_column(String(64))
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="committed", server_default="committed")
    result_json: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    backup_policy_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class BackupObligationRecord(Base):
    """A recoverable obligation created atomically with a committed command."""

    __tablename__ = "backup_obligations"
    __table_args__ = (
        UniqueConstraint("command_id", name="uq_backup_obligation_command"),
        Index("ix_backup_obligations_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    command_id: Mapped[str] = mapped_column(
        ForeignKey("operation_commands.command_id", ondelete="CASCADE")
    )
    operation_type: Mapped[str] = mapped_column(String(64))
    roster_week_id: Mapped[int | None] = mapped_column(ForeignKey("roster_weeks.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    backup_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ExternalShareOutboxRecord(Base):
    """A durable, replay-safe share request bound to roster version and digest."""

    __tablename__ = "external_share_outbox"
    __table_args__ = (
        UniqueConstraint("command_id", name="uq_external_share_outbox_command"),
        UniqueConstraint("share_id", name="uq_external_share_outbox_share"),
        CheckConstraint("roster_version >= 1", name="ck_external_share_outbox_roster_version"),
        CheckConstraint("attempts >= 0", name="ck_external_share_outbox_attempts"),
        CheckConstraint("(roster_week_id IS NULL) != (publication_id IS NULL)", name="ck_external_share_source"),
        ForeignKeyConstraint(["publication_id", "roster_version"], ["publication_revisions.schedule_id", "publication_revisions.version"], name="fk_share_publication_revision"),
        Index("ix_external_share_outbox_status_updated", "status", "updated_at"),
        Index("ix_external_share_publication_version", "publication_id", "roster_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    command_id: Mapped[str] = mapped_column(
        ForeignKey("operation_commands.command_id", ondelete="CASCADE")
    )
    share_id: Mapped[str] = mapped_column(String(64))
    roster_week_id: Mapped[int | None] = mapped_column(ForeignKey("roster_weeks.id"), nullable=True)
    publication_id: Mapped[str | None] = mapped_column(String(39), nullable=True)
    roster_version: Mapped[int] = mapped_column(Integer)
    content_digest: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
