"""Neutral source/event storage, no real adapter or team provisioning."""
from alembic import op
from nicegui_app.persistence.coordination_models import CoordinationSourceRecord, CoordinationEventRecord

revision = "20260920_coordination"
down_revision = "20260920_ownership"
branch_labels = None
depends_on = None


def upgrade():
    for model in (CoordinationSourceRecord, CoordinationEventRecord):
        model.__table__.create(op.get_bind())


def downgrade():
    raise RuntimeError("Keep the matching source/database pair; no destructive downgrade.")
