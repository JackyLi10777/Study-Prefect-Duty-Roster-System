"""Explicit draft request sources; only admitted during fresh initialization."""
from alembic import op
import sqlalchemy as sa

revision = "20260913_draft_requests"
down_revision = "20260913_sessions"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("member_exchanges", recreate="always") as batch:
        batch.alter_column("schedule_id", existing_type=sa.String(40), nullable=True)
        batch.add_column(sa.Column("draft_id", sa.String(38), nullable=True))
        batch.create_foreign_key("fk_exchange_draft", "dated_draft_current", ["draft_id"], ["schedule_id"])
        batch.create_check_constraint("ck_exchange_exact_source",
            "(schedule_id IS NOT NULL AND draft_id IS NULL AND COALESCE(json_extract(document, '$.kind'), 'DIRECT') != 'DRAFT_RECIPROCAL_RETURN') OR "
            "(schedule_id IS NULL AND draft_id IS NOT NULL AND COALESCE(json_extract(document, '$.kind'), '') = 'DRAFT_RECIPROCAL_RETURN' "
            "AND COALESCE(json_extract(document, '$.draftId'), '') = draft_id)")
        batch.create_unique_constraint("uq_exchange_draft_source", ["id", "draft_id"])
        batch.create_index("ix_exchange_draft_status", ["draft_id", "status"])
    op.create_table("draft_exchange_reservations",
        sa.Column("draft_id", sa.String(38), sa.ForeignKey("dated_draft_current.schedule_id"), primary_key=True),
        sa.Column("duty_date", sa.Date(), primary_key=True), sa.Column("business", sa.String(64), primary_key=True),
        sa.Column("seat_index", sa.Integer(), primary_key=True), sa.Column("request_id", sa.String(36), nullable=False),
        sa.ForeignKeyConstraint(["request_id", "draft_id"], ["member_exchanges.id", "member_exchanges.draft_id"], name="fk_draft_claim_owner"))
    op.create_index("ix_draft_exchange_reservation_owner", "draft_exchange_reservations", ["request_id"])


def downgrade():
    raise RuntimeError("Keep the matching isolated source/database pair; do not discard request evidence.")
