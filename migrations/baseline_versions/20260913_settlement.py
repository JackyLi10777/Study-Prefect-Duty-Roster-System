"""Durable settlement and distinct notification streams, fresh baseline only."""
from alembic import op
import sqlalchemy as sa

revision = "20260913_settlement"
down_revision = "20260913_returns"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reciprocal_obligations", sa.Column("due_at", sa.DateTime(), nullable=True))
    op.add_column("reciprocal_obligations", sa.Column("exception_version", sa.Integer(), nullable=True))
    op.create_index("ix_reciprocal_due", "reciprocal_obligations", ["status", "due_at"])
    with op.batch_alter_table("member_notifications", recreate="always", naming_convention={"pk": "pk_%(table_name)s"}) as batch:
        batch.add_column(sa.Column("scope", sa.String(16), nullable=False, server_default="exchange"))
        batch.drop_constraint("pk_member_notifications", type_="primary")
        batch.create_primary_key("pk_member_notifications", ["scope", "request_id", "version", "account_id"])
        batch.create_check_constraint("ck_notification_scope", "scope IN ('exchange','reciprocal')")


def downgrade():
    raise RuntimeError("Retain matching source/database pairs; do not discard obligation decisions.")
