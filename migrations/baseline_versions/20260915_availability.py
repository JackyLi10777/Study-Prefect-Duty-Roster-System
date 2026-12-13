"""Dated availability foundation, admitted only for a fresh isolated database."""
from alembic import op
import sqlalchemy as sa

revision = "20260915_availability"
down_revision = "20260913_draft_requests"
branch_labels = None
depends_on = None


def upgrade():
    teams = op.create_table("teams", sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False))
    op.bulk_insert(teams, [{"id": "study_prefects", "name": "Study Prefects"}])
    op.create_table("availability_changes",
        sa.Column("sequence", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("team_id", sa.String(), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("person_id", sa.String(), sa.ForeignKey("prefects.id"), nullable=False),
        sa.Column("rule_profile", sa.String(16), nullable=False),
        sa.Column("weekday", sa.Integer(), nullable=False), sa.Column("allowed", sa.Boolean(), nullable=False),
        sa.Column("start_date", sa.Date()), sa.Column("end_date", sa.Date()),
        sa.Column("command_id", sa.String(), sa.ForeignKey("operation_commands.command_id"), nullable=False),
        sa.Column("request_id", sa.String(), sa.ForeignKey("availability_reductions.id")),
        sa.Column("committed_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("rule_profile IN ('weekly','cp')", name="ck_availability_profile"),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_availability_weekday"),
        sa.CheckConstraint("(start_date IS NULL AND end_date IS NULL) OR "
            "(start_date IS NOT NULL AND end_date IS NOT NULL AND start_date <= end_date)", name="ck_availability_dates"),
        sqlite_autoincrement=True)
    op.create_index("ix_availability_scope", "availability_changes", ["team_id", "rule_profile", "person_id", "sequence"])


def downgrade():
    raise RuntimeError("Keep the matching isolated source/database pair; do not discard decision ordering.")
