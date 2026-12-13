"""Explicit current obligation ownership, fresh initialization only."""
from alembic import op
import sqlalchemy as sa

revision = "20260920_ownership"
down_revision = "20260920_intervals"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().exec_driver_sql("SELECT COUNT(*) FROM reciprocal_obligations").scalar():
        raise RuntimeError("Use a separate fresh database; do not convert existing obligations.")
    with op.batch_alter_table("reciprocal_obligations") as batch:
        batch.add_column(sa.Column("obligor_person_id", sa.String(64)))
        batch.add_column(sa.Column("entitled_person_id", sa.String(64)))
        batch.add_column(sa.Column("ownership_version", sa.Integer()))
        batch.create_foreign_key("fk_obligation_obligor_person", "prefects", ["obligor_person_id"], ["id"])
        batch.create_foreign_key("fk_obligation_entitled_person", "prefects", ["entitled_person_id"], ["id"])
        batch.create_check_constraint("ck_obligation_ownership",
            "(ownership_version IS NULL AND obligor_person_id IS NULL AND entitled_person_id IS NULL) OR "
            "(ownership_version IS NOT NULL AND typeof(ownership_version) = 'integer' AND ownership_version >= 2 AND ownership_version <= version AND obligor_person_id IS NOT NULL AND entitled_person_id IS NOT NULL "
            "AND obligor_person_id <> entitled_person_id)")


def downgrade():
    raise RuntimeError("Retain the matching database/source pair; no destructive downgrade.")
