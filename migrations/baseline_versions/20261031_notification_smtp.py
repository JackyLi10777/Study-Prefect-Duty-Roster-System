"""Fresh-baseline SMTP state; existing older databases retain their old bundle."""
from alembic import op
from sqlalchemy import inspect

revision = "20261031_notification_smtp"
down_revision = "20261025_command_backup_policy"
branch_labels = None
depends_on = None


def upgrade():
    # The earlier source-owned fresh-baseline model creation includes these
    # constraints. Keep the existing no-automatic-old-DB-upgrade boundary; this
    # is not permission to rebuild a populated outbox with foreign_keys disabled.
    inspector = inspect(op.get_bind())
    expected = {"notification_outbox":{
        "ck_delivery_state":("'smtp'", "'unknown'", "'rejected'"),
        "ck_delivery_creation_policy":("'local-synthetic-smtp-v1'",)},
        "notification_attempts":{"ck_delivery_attempt":("'unknown'", "'rejected'")}}
    for table, constraints in expected.items():
        actual = {item["name"]:item["sqltext"] for item in inspector.get_check_constraints(table)}
        for name, fragments in constraints.items():
            if name not in actual or any(fragment not in actual[name] for fragment in fragments):
                raise RuntimeError("SMTP requires a matching separate fresh baseline; retain the old database unchanged.")


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; no destructive downgrade.")
