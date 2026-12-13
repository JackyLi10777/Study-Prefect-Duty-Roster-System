"""Append-only exception/policy revisions and small current-version pointers."""
from datetime import datetime
from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Integer, String, Text, DateTime, Index
from sqlalchemy.orm import Mapped, mapped_column
from nicegui_app.persistence.models import Base


class AttendancePolicyRevisionRecord(Base):
    __tablename__ = 'attendance_policy_revisions'
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id'), nullable=False, unique=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey('member_accounts.id'), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    __table_args__ = (CheckConstraint("typeof(revision)='integer' AND revision>=1", name='ck_attendance_policy_revision'),)


class AttendancePolicyCurrentRecord(Base):
    __tablename__ = 'attendance_policy_current'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(ForeignKey('attendance_policy_revisions.revision'), nullable=False)
    __table_args__ = (CheckConstraint('id=1', name='ck_attendance_policy_singleton'),)


class AttendanceExceptionRevisionRecord(Base):
    __tablename__ = 'attendance_exception_revisions'
    exception_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    publication_id: Mapped[str] = mapped_column(String(200), nullable=False)
    publication_version: Mapped[int] = mapped_column(Integer, nullable=False)
    cell: Mapped[str] = mapped_column(String(200), nullable=False)
    policy_revision: Mapped[int] = mapped_column(ForeignKey('attendance_policy_revisions.revision'), nullable=False)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id'), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    __table_args__ = (CheckConstraint("typeof(version)='integer' AND version>=1 AND typeof(publication_version)='integer' AND publication_version>=1", name='ck_attendance_revision_versions'),
        Index('ix_attendance_publication_cell', 'publication_id', 'cell', 'publication_version'))


class AttendanceExceptionCurrentRecord(Base):
    __tablename__ = 'attendance_exception_current'
    exception_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (ForeignKeyConstraint(['exception_id', 'version'],
        ['attendance_exception_revisions.exception_id', 'attendance_exception_revisions.version'], ondelete='RESTRICT'),)
