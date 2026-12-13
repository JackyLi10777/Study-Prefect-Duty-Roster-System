"""Exact return proposal and effective publication binding, fresh databases only."""
from alembic import op
revision = "20260913_returns"
down_revision = "20260913_reciprocal"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE reciprocal_obligations ADD COLUMN return_request_id VARCHAR(36) REFERENCES member_exchanges(id)")
    op.execute("ALTER TABLE reciprocal_obligations ADD COLUMN return_document TEXT")
    op.execute("CREATE UNIQUE INDEX ix_reciprocal_return_request ON reciprocal_obligations (return_request_id)")


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; do not discard return consent history.")
