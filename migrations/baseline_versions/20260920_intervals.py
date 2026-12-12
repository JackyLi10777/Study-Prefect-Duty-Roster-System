"""Assignment-based interval index, admitted only during fresh initialization."""
from alembic import op
import sqlalchemy as sa

revision = "20260920_intervals"
down_revision = "20260915_identity"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().exec_driver_sql("SELECT COUNT(*) FROM publication_revisions").scalar():
        raise RuntimeError("Use a separate fresh database; do not convert existing publication data.")
    # Initialization only: no existing history is transformed or discarded.
    op.drop_table("publication_occupancy")
    op.create_table("publication_occupancy",
        sa.Column("person_id", sa.String(64), sa.ForeignKey("prefects.id"), nullable=False),
        sa.Column("duty_date", sa.Date(), primary_key=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("schedule_id", sa.String(39), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("business", sa.String(40), primary_key=True),
        sa.Column("seat_index", sa.Integer(), primary_key=True),
        sa.Column("team_id", sa.String(64), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("start_minute", sa.Integer(), nullable=False),
        sa.Column("end_minute", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["schedule_id", "version"], ["publication_revisions.schedule_id", "publication_revisions.version"], name="fk_occupancy_publication"),
        sa.CheckConstraint("mode IN ('weekly', 'cp')", name="ck_occupancy_mode"),
        sa.CheckConstraint("typeof(seat_index) = 'integer' AND seat_index >= 1", name="ck_occupancy_seat"),
        sa.UniqueConstraint("schedule_id", "duty_date", "business", "seat_index", name="uq_occupancy_seat"),
        sa.CheckConstraint("typeof(start_minute) = 'integer' AND typeof(end_minute) = 'integer' AND 0 <= start_minute AND start_minute < end_minute AND end_minute <= 1440", name="ck_occupancy_interval"))
    op.create_index("ix_occupancy_person_interval", "publication_occupancy", ["person_id", "duty_date", "start_minute", "end_minute"])


def downgrade():
    raise RuntimeError("No destructive downgrade. Retain the old database and use a separate fresh database.")
