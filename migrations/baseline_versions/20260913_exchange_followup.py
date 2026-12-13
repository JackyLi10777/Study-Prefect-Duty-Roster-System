"""Durable recheck marker and private inbox read state; fresh baseline only."""
from alembic import op

revision = "20260913_exchange_followup"
down_revision = "20260913_exchanges"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE member_exchanges ADD COLUMN needs_recheck BOOLEAN NOT NULL DEFAULT 0 CHECK (needs_recheck IN (0,1))")
    op.execute("CREATE INDEX ix_exchange_recheck ON member_exchanges (needs_recheck,status,updated_at)")
    op.execute("ALTER TABLE member_notifications ADD COLUMN read_at DATETIME")
    op.execute("CREATE INDEX ix_member_notification_unread ON member_notifications (account_id,read_at,created_at)")


def downgrade():
    raise RuntimeError("Keep the matching source/database pair; do not discard collaboration history.")
