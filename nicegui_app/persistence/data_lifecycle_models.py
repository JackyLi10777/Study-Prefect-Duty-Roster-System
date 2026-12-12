"""Category policy, explicit holds and content-only disposal attestations."""
from datetime import datetime
from sqlalchemy import String,Integer,Text,DateTime,Boolean,ForeignKey,ForeignKeyConstraint,CheckConstraint
from sqlalchemy.orm import Mapped,mapped_column
from .models import Base


class DataLifecyclePolicyRecord(Base):
    __tablename__ = 'data_lifecycle_policy_revisions'
    revision: Mapped[int] = mapped_column(Integer,primary_key=True)
    document: Mapped[str] = mapped_column(Text,nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id'),nullable=False,unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime,nullable=False)
    __table_args__ = (CheckConstraint("typeof(revision)='integer' AND revision>=1"),)


class DataLifecyclePolicyCurrentRecord(Base):
    __tablename__ = 'data_lifecycle_policy_current'
    id: Mapped[int] = mapped_column(Integer,primary_key=True)
    revision: Mapped[int] = mapped_column(ForeignKey('data_lifecycle_policy_revisions.revision'),nullable=False)
    __table_args__ = (CheckConstraint('id=1'),)


class DataLifecycleHoldRecord(Base):
    __tablename__ = 'data_lifecycle_hold_revisions'
    hold_id: Mapped[str] = mapped_column(String(64),primary_key=True)
    version: Mapped[int] = mapped_column(Integer,primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean,nullable=False)
    document: Mapped[str] = mapped_column(Text,nullable=False)
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id'),nullable=False,unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime,nullable=False)
    __table_args__ = (CheckConstraint("typeof(version)='integer' AND version>=1 AND active IN (0,1)"),)


class DataLifecycleHoldCurrentRecord(Base):
    __tablename__ = 'data_lifecycle_hold_current'
    hold_id: Mapped[str] = mapped_column(String(64),primary_key=True)
    version: Mapped[int] = mapped_column(Integer,nullable=False)
    __table_args__ = (ForeignKeyConstraint(['hold_id','version'],
        ['data_lifecycle_hold_revisions.hold_id','data_lifecycle_hold_revisions.version'],ondelete='RESTRICT'),)


class DataLifecycleDisposalRecord(Base):
    __tablename__ = 'data_lifecycle_disposals'
    command_id: Mapped[str] = mapped_column(ForeignKey('operation_commands.command_id'),primary_key=True)
    document: Mapped[str] = mapped_column(Text,nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime,nullable=False)


class QuestionnaireContentTombstoneRecord(Base):
    __tablename__ = 'questionnaire_content_tombstones'
    collection_id: Mapped[str] = mapped_column(String(36),primary_key=True)
    person_id: Mapped[str] = mapped_column(String(64),primary_key=True)
    response_revision: Mapped[int] = mapped_column(Integer,primary_key=True)
    disposal_command_id: Mapped[str] = mapped_column(ForeignKey('data_lifecycle_disposals.command_id'),nullable=False)
    document: Mapped[str] = mapped_column(Text,nullable=False)
    __table_args__ = (ForeignKeyConstraint(['collection_id','person_id','response_revision'],
        ['availability_response_revisions.collection_id','availability_response_revisions.person_id',
         'availability_response_revisions.revision'],ondelete='RESTRICT'),)
