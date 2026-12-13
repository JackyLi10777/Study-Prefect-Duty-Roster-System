"""Fresh synthetic baseline only; never upgrades an existing operational DB."""
from alembic import op

revision = '20261031_attendance_exceptions'
down_revision = '20261031_notification_smtp'
branch_labels = None
depends_on = None


def upgrade():
    # These baseline tables are empty at this point in a fresh install.
    # Existing old baselines stay paired with their old source; migration admission
    # is still owned by database.migrate_database, never by this revision alone.
    connection = op.get_bind()
    for table in ('global_grants', 'operation_commands', 'member_accounts'):
        if connection.exec_driver_sql('SELECT 1 FROM ' + table + ' LIMIT 1').first() is not None:
            raise RuntimeError('Fresh attendance baseline refuses existing account or command data.')
    op.execute('DROP TABLE global_grants')
    op.execute('''CREATE TABLE global_grants (
        account_id VARCHAR(36) NOT NULL REFERENCES member_accounts(id),
        grant VARCHAR(32) NOT NULL CHECK(grant IN ('system_administrator','teacher_attendance_exception')),
        active BOOLEAN NOT NULL,
        version INTEGER NOT NULL CHECK(version>=1),
        command_id VARCHAR(64) NOT NULL REFERENCES operation_commands(command_id),
        PRIMARY KEY(account_id,grant))''')
    op.execute('''CREATE TABLE attendance_policy_revisions (
        revision INTEGER NOT NULL PRIMARY KEY CHECK(typeof(revision)='integer' AND revision>=1),
        document TEXT NOT NULL, command_id VARCHAR(64) NOT NULL REFERENCES operation_commands(command_id),
        actor_id VARCHAR(36) NOT NULL REFERENCES member_accounts(id), created_at DATETIME NOT NULL,
        UNIQUE(command_id))''')
    op.execute('''CREATE TABLE attendance_policy_current (
        id INTEGER NOT NULL PRIMARY KEY CHECK(id=1),
        revision INTEGER NOT NULL REFERENCES attendance_policy_revisions(revision))''')
    op.execute('''CREATE TABLE attendance_exception_revisions (
        exception_id VARCHAR(64) NOT NULL, version INTEGER NOT NULL,
        publication_id VARCHAR(200) NOT NULL, publication_version INTEGER NOT NULL,
        cell VARCHAR(200) NOT NULL, policy_revision INTEGER NOT NULL REFERENCES attendance_policy_revisions(revision),
        document TEXT NOT NULL, command_id VARCHAR(64) NOT NULL REFERENCES operation_commands(command_id),
        created_at DATETIME NOT NULL, PRIMARY KEY(exception_id,version),
        CHECK(typeof(version)='integer' AND version>=1 AND typeof(publication_version)='integer' AND publication_version>=1), UNIQUE(command_id))''')
    op.execute('''CREATE TABLE attendance_exception_current (
        exception_id VARCHAR(64) NOT NULL PRIMARY KEY, version INTEGER NOT NULL,
        FOREIGN KEY(exception_id,version) REFERENCES attendance_exception_revisions(exception_id,version) ON DELETE RESTRICT)''')
    op.execute('CREATE INDEX ix_attendance_publication_cell ON attendance_exception_revisions(publication_id,cell,publication_version)')


def downgrade():
    raise RuntimeError('Keep the matching source/database pair; no destructive downgrade.')
