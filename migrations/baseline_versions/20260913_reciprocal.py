"""Linked reciprocal obligations; only fresh isolated initialization is admitted."""
from alembic import op

revision = "20260913_reciprocal"
down_revision = "20260913_exchange_followup"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE TABLE reciprocal_obligations (id VARCHAR(36) PRIMARY KEY NOT NULL REFERENCES member_exchanges(id), status VARCHAR(32) NOT NULL CHECK (status IN ('WAITING_RETURN','RETURN_PROPOSED','RETURN_EFFECTIVE','FULFILLED','UNFULFILLED','WAIVED','CANCELLED','NEEDS_COORDINATION')), version INTEGER NOT NULL CHECK (version>=1), first_publication_version INTEGER NOT NULL CHECK (first_publication_version>=2), created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)")
    op.execute("CREATE INDEX ix_reciprocal_status ON reciprocal_obligations (status,updated_at)")
    op.execute("CREATE TABLE reciprocal_events (obligation_id VARCHAR(36) NOT NULL REFERENCES reciprocal_obligations(id), version INTEGER NOT NULL, action VARCHAR(40) NOT NULL, actor_id VARCHAR REFERENCES member_accounts(id), actor_basis VARCHAR(32) NOT NULL, evidence TEXT NOT NULL, created_at DATETIME NOT NULL, command_id VARCHAR NOT NULL REFERENCES operation_commands(command_id), PRIMARY KEY (obligation_id,version))")


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; do not erase reciprocal obligations.")
