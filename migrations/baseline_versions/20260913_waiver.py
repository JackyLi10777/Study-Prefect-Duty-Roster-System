"""Obligation-only waiver requests, fresh isolated databases only."""
from alembic import op
import sqlalchemy as sa
revision = "20260913_waiver"
down_revision = "20260913_settlement"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("member_exchanges", recreate="always") as batch:
        batch.alter_column("final_deadline", existing_type=sa.DateTime(), nullable=True)
        batch.create_check_constraint("ck_exchange_cutoff_required",
            "final_deadline IS NOT NULL OR COALESCE(json_extract(document, '$.kind'), 'DIRECT') = 'RECIPROCAL_WAIVER'")
    op.execute("ALTER TABLE reciprocal_obligations ADD COLUMN waiver_request_id VARCHAR(36) REFERENCES member_exchanges(id)")
    op.create_index("ix_reciprocal_waiver_request", "reciprocal_obligations", ["waiver_request_id"], unique=True)


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; waiver history cannot be discarded.")
