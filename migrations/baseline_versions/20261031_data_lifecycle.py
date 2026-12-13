"""Fresh-baseline primary content disposal and retained governance proof."""
from alembic import op

revision = '20261031_data_lifecycle'
down_revision = '20261031_attendance_exceptions'
branch_labels = None
depends_on = None


def upgrade():
    # Keep existing older DBs paired with their old source. Fresh-only admission
    # is still owned by database.migrate_database, not a populated-data rewrite.
    connection = op.get_bind()
    if connection.exec_driver_sql('SELECT 1 FROM operation_commands LIMIT 1').first() is not None:
        raise RuntimeError('Lifecycle schema requires a separate fresh baseline.')
    op.execute("ALTER TABLE availability_response_revisions ADD COLUMN content_state VARCHAR(16) NOT NULL DEFAULT 'retained' CHECK(content_state IN ('retained','erased') AND (content_state='retained' OR (name_snapshot='' AND class_snapshot='' AND answer_kind='none_available' AND weekday_mask=0 AND explanation='' AND first_ever=0)))")
    from nicegui_app.persistence.data_lifecycle_models import (DataLifecyclePolicyRecord,DataLifecyclePolicyCurrentRecord,
        DataLifecycleHoldRecord,DataLifecycleHoldCurrentRecord,DataLifecycleDisposalRecord,QuestionnaireContentTombstoneRecord)
    for model in (DataLifecyclePolicyRecord,DataLifecyclePolicyCurrentRecord,DataLifecycleHoldRecord,
                  DataLifecycleHoldCurrentRecord,DataLifecycleDisposalRecord,QuestionnaireContentTombstoneRecord):
        model.__table__.create(connection)


def downgrade():
    raise RuntimeError('Retain the matching source/database pair; no destructive downgrade.')
