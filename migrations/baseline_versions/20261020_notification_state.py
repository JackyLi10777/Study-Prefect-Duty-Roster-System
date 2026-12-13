"""Fresh-baseline personal inbox state and frozen command-linked history."""
from alembic import op

revision = '20261020_notification_state'
down_revision = '20261020_publication_notices'
branch_labels = None
depends_on = None


def upgrade():
    for table in ('person_notices', 'member_notifications'):
        op.execute(f"ALTER TABLE {table} ADD COLUMN archived_at DATETIME")
        op.execute(f"ALTER TABLE {table} ADD COLUMN state_version INTEGER NOT NULL DEFAULT 0 "
                   "CHECK(typeof(state_version)='integer' AND state_version BETWEEN 0 AND 9223372036854775807)")
    op.execute("""CREATE TABLE notification_state_history (
        id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
        owner_kind VARCHAR(16) NOT NULL,
        owner_id VARCHAR(64) NOT NULL,
        scope VARCHAR(16) NOT NULL,
        request_id VARCHAR(64) NOT NULL,
        version INTEGER NOT NULL,
        sequence INTEGER NOT NULL,
        command_id VARCHAR(64) NOT NULL REFERENCES operation_commands(command_id) ON DELETE RESTRICT,
        document TEXT NOT NULL,
        created_at DATETIME NOT NULL,
        CONSTRAINT uq_notice_state_sequence UNIQUE(owner_kind,owner_id,scope,request_id,version,sequence),
        CONSTRAINT uq_notice_state_command UNIQUE(command_id,owner_kind,owner_id,scope,request_id,version),
        CHECK(owner_kind IN ('account','person')),
        CHECK(scope IN ('exchange','reciprocal','person')),
        CHECK((owner_kind='person') = (scope='person')),
        CHECK(typeof(version)='integer' AND version BETWEEN 1 AND 9223372036854775807),
        CHECK(typeof(sequence)='integer' AND sequence BETWEEN 1 AND 9223372036854775807))""")
    op.execute('CREATE INDEX ix_notice_state_owner ON notification_state_history(owner_kind,owner_id,id)')


def downgrade():
    raise RuntimeError('Retain the matching source/database pair; no destructive downgrade.')
