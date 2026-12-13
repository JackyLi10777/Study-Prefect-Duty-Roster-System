"""Explicit membership termination cases, independent of accounts and duties."""
from alembic import op
from nicegui_app.persistence.coordination_models import MembershipDepartureRecord

revision = "20260920_departures"
down_revision = "20260920_coordination"
branch_labels = None
depends_on = None


def upgrade():
    MembershipDepartureRecord.__table__.create(op.get_bind())


def downgrade():
    raise RuntimeError("Keep the source/database pair; no destructive downgrade.")
