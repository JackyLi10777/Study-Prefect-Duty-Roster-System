"""Neutral Phase B facts; no external accounts, credentials or guessed mappings."""
from datetime import datetime
from sqlalchemy import String, Integer, Text, DateTime, ForeignKey, UniqueConstraint, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column
from .models import Base


class CoordinationSourceRecord(Base):
    __tablename__ = "coordination_sources"
    namespace: Mapped[str] = mapped_column(String(120), primary_key=True)
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    adapter: Mapped[str] = mapped_column(String(24), nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    __table_args__ = (CheckConstraint("revision > 0 AND adapter = 'synthetic'", name="ck_coordination_source"),)


class CoordinationEventRecord(Base):
    __tablename__ = "coordination_events"
    namespace: Mapped[str] = mapped_column(ForeignKey("coordination_sources.namespace"), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    __table_args__ = (UniqueConstraint("namespace", "revision", name="uq_coordination_revision"),)


class MembershipDepartureRecord(Base):
    __tablename__ = "membership_departures"
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), primary_key=True)
    membership_id: Mapped[str] = mapped_column(ForeignKey("team_memberships.membership_id"), nullable=False, unique=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    __table_args__ = (CheckConstraint("version >= 1", name="ck_departure_version"),)
