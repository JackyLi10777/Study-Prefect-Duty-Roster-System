"""Fresh-baseline explicit teacher reader capability and command proof."""
from alembic import op

revision = '20261023_teacher_readers'
down_revision = '20261020_notification_state'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE member_accounts ADD COLUMN account_kind VARCHAR(24) NOT NULL DEFAULT 'member' "
               "CHECK(account_kind IN ('member','teacher_reader'))")
    op.execute('''CREATE TABLE teacher_reader_current (
        id VARCHAR(36) NOT NULL PRIMARY KEY,
        person_id VARCHAR(64) NOT NULL REFERENCES prefects(id),
        account_id VARCHAR(36) REFERENCES member_accounts(id),
        email VARCHAR(254) NOT NULL,
        mailbox_subject VARCHAR(71) NOT NULL,
        issuer VARCHAR(320) NOT NULL,
        active BOOLEAN NOT NULL CHECK(active IN (0,1)),
        version INTEGER NOT NULL CHECK(typeof(version)='integer' AND version>=1),
        command_id VARCHAR(64) NOT NULL REFERENCES operation_commands(command_id),
        UNIQUE(person_id), UNIQUE(account_id), UNIQUE(email), UNIQUE(mailbox_subject))''')
    op.execute('''CREATE TABLE teacher_reader_revisions (
        reader_id VARCHAR(36) NOT NULL REFERENCES teacher_reader_current(id),
        version INTEGER NOT NULL CHECK(typeof(version)='integer' AND version>=1),
        command_id VARCHAR(64) NOT NULL REFERENCES operation_commands(command_id),
        document TEXT NOT NULL,
        created_at DATETIME NOT NULL,
        PRIMARY KEY(reader_id,version), UNIQUE(command_id))''')


def downgrade():
    raise RuntimeError('Retain the matching source/database pair; no destructive downgrade.')
