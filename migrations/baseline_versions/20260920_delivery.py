"""Synthetic-only independent notification outbox on the fresh baseline."""
from alembic import op
from nicegui_app.persistence.notification_delivery_models import NotificationOutboxRecord, NotificationAttemptRecord

revision = "20260920_delivery"
down_revision = "20260920_departures"
branch_labels = None
depends_on = None


def upgrade():
    for model in (NotificationOutboxRecord, NotificationAttemptRecord):
        model.__table__.create(op.get_bind())


def downgrade():
    raise RuntimeError("Keep the matching source/database pair; no destructive downgrade.")
