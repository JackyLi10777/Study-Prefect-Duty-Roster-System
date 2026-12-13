"""Append-only choices of which existing policies apply on duty dates."""
from sqlalchemy import CheckConstraint, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class PolicyCalendarRecord(Base):
    __tablename__ = 'policy_calendar_revisions'
    __table_args__ = (
        CheckConstraint("typeof(year_start) = 'integer' AND year_start BETWEEN 1 AND 9998", name='ck_policy_calendar_year'),
        CheckConstraint("typeof(revision) = 'integer' AND revision >= 1", name='ck_policy_calendar_revision'),
    )
    year_start: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id'), nullable=False, unique=True)
