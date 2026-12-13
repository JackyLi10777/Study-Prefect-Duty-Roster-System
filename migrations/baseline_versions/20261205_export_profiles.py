"""Export styles belong to the formal fresh baseline."""

import sqlalchemy as sa
from alembic import op

revision = "20261205_export_profiles"
down_revision = "20261031_data_lifecycle"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("export_profile_revisions",
        sa.Column("profile_id", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("document", sa.Text(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("command_id", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("profile_id", "version"),
        sa.ForeignKeyConstraint(["command_id"], ["operation_commands.command_id"]),
        sa.UniqueConstraint("command_id"),
        sa.CheckConstraint("typeof(version) = 'integer' AND version >= 1", name="ck_export_profile_version"),
        sa.CheckConstraint("archived IN (0, 1)", name="ck_export_profile_archived"))
    op.create_table("export_profile_defaults",
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.String(64), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("command_id", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("revision"),
        sa.ForeignKeyConstraint(["command_id"], ["operation_commands.command_id"]),
        sa.UniqueConstraint("command_id"),
        sa.CheckConstraint("typeof(revision) = 'integer' AND revision >= 1", name="ck_export_default_revision"),
        sa.CheckConstraint("typeof(profile_version) = 'integer' AND profile_version >= 1", name="ck_export_default_version"))


def downgrade():
    raise RuntimeError("Retain the matching source and database rather than dropping export profile history.")
