"""Fresh-baseline command-linked delivery policy; teacher authority precedes it."""
from alembic import op
from nicegui_app.persistence.notification_delivery_models import NotificationDeliveryPolicyRecord, NotificationDeliveryPolicyHistoryRecord

revision = "20261023_delivery_exclusions"
down_revision = "20261023_teacher_readers"
branch_labels = None
depends_on = None


def upgrade():
    # 20260920_delivery creates the fresh outbox from the source-owned model,
    # including creation_policy. Existing noncurrent databases remain refused.
    for model in (NotificationDeliveryPolicyRecord, NotificationDeliveryPolicyHistoryRecord):
        model.__table__.create(op.get_bind())


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; no destructive downgrade.")
