"""Member identity and Head policy on the current prelaunch baseline.

The existing fresh-database guard remains: this file does not authorize an
in-place upgrade of any running database or rehearsal generation.
"""
from alembic import op

revision = "20260913_members"
down_revision = "20260909_sharing_baseline"
branch_labels = None
depends_on = None


def upgrade():
    statements = (
        "CREATE TABLE member_emails (prefect_id VARCHAR NOT NULL PRIMARY KEY REFERENCES prefects(id), email VARCHAR(254) NOT NULL, subject VARCHAR(71) NOT NULL, command_id VARCHAR NOT NULL REFERENCES operation_commands(command_id), CONSTRAINT uq_member_email UNIQUE (email), CONSTRAINT uq_member_mailbox_subject UNIQUE (subject))",
        "CREATE TABLE member_accounts (id VARCHAR(36) NOT NULL PRIMARY KEY, prefect_id VARCHAR NOT NULL REFERENCES member_emails(prefect_id), subject VARCHAR(71) NOT NULL, status VARCHAR(16) NOT NULL, authority VARCHAR(16) NOT NULL, version INTEGER NOT NULL, verified_at DATETIME NOT NULL, command_id VARCHAR NOT NULL REFERENCES operation_commands(command_id), CONSTRAINT uq_member_account_person UNIQUE (prefect_id), CONSTRAINT uq_member_account_subject UNIQUE (subject), CONSTRAINT ck_member_status CHECK (status IN ('active','suspended')), CONSTRAINT ck_member_authority CHECK (authority IN ('member','head')), CONSTRAINT ck_member_version CHECK (version >= 1))",
        "CREATE TABLE collaboration_policy_revisions (revision INTEGER NOT NULL PRIMARY KEY, document TEXT NOT NULL, actor_id VARCHAR NOT NULL REFERENCES member_accounts(id), command_id VARCHAR NOT NULL UNIQUE REFERENCES operation_commands(command_id), created_at DATETIME NOT NULL, CONSTRAINT ck_collaboration_revision CHECK (revision >= 1))",
        "CREATE TABLE collaboration_policy_current (id INTEGER NOT NULL PRIMARY KEY, revision INTEGER NOT NULL REFERENCES collaboration_policy_revisions(revision), CONSTRAINT ck_collaboration_singleton CHECK (id = 1))",
        "CREATE TABLE availability_reductions (id VARCHAR(36) NOT NULL PRIMARY KEY, prefect_id VARCHAR NOT NULL REFERENCES prefects(id), applicant_id VARCHAR NOT NULL REFERENCES member_accounts(id), reviewed_person_version INTEGER NOT NULL, intent TEXT NOT NULL, reason TEXT NOT NULL, status VARCHAR(16) NOT NULL, version INTEGER NOT NULL, created_at DATETIME NOT NULL, command_id VARCHAR NOT NULL UNIQUE REFERENCES operation_commands(command_id), decided_at DATETIME, decision_actor_id VARCHAR REFERENCES member_accounts(id), decision TEXT, decision_command_id VARCHAR UNIQUE REFERENCES operation_commands(command_id), CONSTRAINT ck_availability_reduction_status CHECK (status IN ('pending','approved','rejected','withdrawn')), CONSTRAINT ck_availability_reduction_version CHECK (version >= 1))",
        "CREATE INDEX ix_availability_reduction_queue ON availability_reductions (status, created_at)",
        "CREATE INDEX ix_availability_reduction_person ON availability_reductions (prefect_id, created_at)",
    )
    for statement in statements:
        op.execute(statement)


def downgrade():
    raise RuntimeError("Retain the matching database/release pair; member history cannot be dropped implicitly.")
