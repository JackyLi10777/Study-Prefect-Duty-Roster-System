"""Fresh-only frozen publication-notice audiences; no populated-data conversion."""
from alembic import op

revision = '20261020_publication_notices'
down_revision = '20261013_member_profile_settings'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE publication_notice_events (
        command_id VARCHAR(64) NOT NULL PRIMARY KEY,
        event_id VARCHAR(64) NOT NULL,
        schedule_id VARCHAR(39) NOT NULL,
        version INTEGER NOT NULL,
        document TEXT NOT NULL,
        created_at DATETIME NOT NULL,
        UNIQUE(event_id),
        FOREIGN KEY(command_id) REFERENCES operation_commands(command_id) ON DELETE RESTRICT,
        FOREIGN KEY(schedule_id,version) REFERENCES publication_revisions(schedule_id,version) ON DELETE RESTRICT,
        UNIQUE(schedule_id,version),
        CHECK(length(event_id)=64 AND event_id NOT GLOB '*[^0-9a-f]*'),
        CHECK(typeof(version)='integer' AND version BETWEEN 1 AND 9223372036854775807))""")


def downgrade():
    raise RuntimeError('Retain the matching source/database pair; no destructive downgrade.')
