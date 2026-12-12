"""Immutable versions of global roster presentation settings and default choices."""

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class ExportProfileRevisionRecord(Base):
    __tablename__ = "export_profile_revisions"
    __table_args__ = (
        CheckConstraint("typeof(version) = 'integer' AND version >= 1", name="ck_export_profile_version"),
        CheckConstraint("archived IN (0, 1)", name="ck_export_profile_archived"),
    )

    profile_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False, unique=True)


class ExportProfileDefaultRecord(Base):
    __tablename__ = "export_profile_defaults"
    __table_args__ = (
        CheckConstraint("typeof(revision) = 'integer' AND revision >= 1", name="ck_export_default_revision"),
        CheckConstraint("typeof(profile_version) = 'integer' AND profile_version >= 1", name="ck_export_default_version"),
    )

    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[str] = mapped_column(String(64), nullable=False)
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey("operation_commands.command_id"), nullable=False, unique=True)
