"""Durable member-session denial; fresh isolated databases only."""
from alembic import op
import sqlalchemy as sa

revision = "20260913_sessions"
down_revision = "20260913_waiver"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("member_session_revocations",
        sa.Column("session_digest", sa.String(64), primary_key=True),
        sa.Column("expires_at", sa.Integer(), nullable=False),
        sa.Column("revoked_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("length(session_digest) = 64 AND session_digest NOT GLOB '*[^0-9a-f]*'",
            name="ck_member_session_digest"),
        sa.CheckConstraint("typeof(expires_at) = 'integer' AND typeof(revoked_at) = 'integer' "
            "AND revoked_at > 0 AND expires_at >= revoked_at", name="ck_member_session_times"))
    op.create_index("ix_member_session_expiry", "member_session_revocations", ["expires_at"])


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; session denial cannot be discarded.")
