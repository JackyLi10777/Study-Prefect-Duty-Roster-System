"""Independent delivery bookkeeping; a receipt is not consent or delivery proof."""
from datetime import datetime
from sqlalchemy import String, Integer, Text, DateTime, ForeignKey, UniqueConstraint, CheckConstraint, Index, Boolean
from sqlalchemy.orm import Mapped, mapped_column
from .models import Base


class NotificationOutboxRecord(Base):
    __tablename__ = "notification_outbox"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    person_id: Mapped[str] = mapped_column(ForeignKey("prefects.id"), nullable=False)
    channel: Mapped[str] = mapped_column(String(24), nullable=False, default="synthetic")
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    creation_policy: Mapped[str] = mapped_column(String(32), nullable=False, default="legacy", server_default="legacy")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    lease_id: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    __table_args__ = (UniqueConstraint("command_id", "person_id", "channel", name="uq_delivery_event_recipient"),
        CheckConstraint("channel IN ('synthetic','smtp') AND status IN ('pending','leased','retry','accepted','unknown','rejected') AND attempts>=0", name="ck_delivery_state"),
        CheckConstraint("creation_policy IN ('legacy','internal-only-v1','identity-notice-v1','synthetic-v1','local-synthetic-smtp-v1')", name="ck_delivery_creation_policy"),
        Index("ix_delivery_due", "status", "next_attempt_at"))


class NotificationAttemptRecord(Base):
    __tablename__ = "notification_attempts"
    outbox_id: Mapped[str] = mapped_column(ForeignKey("notification_outbox.id"), primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    receipt: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (CheckConstraint("attempt>=1 AND outcome IN ('leased','accepted','retry','lease_expired','unknown','rejected')", name="ck_delivery_attempt"),)


class NotificationDeliveryPolicyRecord(Base):
    """Current pointer only; the command, audit and full history prove its value."""
    __tablename__ = "notification_delivery_policy"
    outbox_id: Mapped[str] = mapped_column(ForeignKey("notification_outbox.id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    excluded: Mapped[bool] = mapped_column(Boolean, nullable=False)
    document_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    __table_args__ = (CheckConstraint("typeof(sequence)='integer' AND sequence BETWEEN 1 AND 9223372036854775807", name="ck_delivery_policy_sequence"),)


class NotificationDeliveryPolicyHistoryRecord(Base):
    __tablename__ = "notification_delivery_policy_history"
    outbox_id: Mapped[str] = mapped_column(ForeignKey("notification_outbox.id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    __table_args__ = (UniqueConstraint("command_id", "outbox_id", name="uq_delivery_policy_command"),
        CheckConstraint("typeof(sequence)='integer' AND sequence BETWEEN 1 AND 9223372036854775807", name="ck_delivery_policy_history_sequence"))
