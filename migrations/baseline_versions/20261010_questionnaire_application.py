"""Durable questionnaire application evidence; historical receipts stay immutable."""
from alembic import op

revision = '20261010_questionnaire_application'
down_revision = '20261008_availability_collection'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('ALTER TABLE availability_response_revisions ADD COLUMN application_required BOOLEAN NOT NULL DEFAULT 0 CHECK(application_required IN (0,1))')
    op.execute("""CREATE TABLE availability_applications (
        command_id VARCHAR(64) PRIMARY KEY NOT NULL,
        collection_id VARCHAR(36) NOT NULL, person_id VARCHAR(64) NOT NULL,
        response_revision INTEGER NOT NULL, membership_id VARCHAR(36) NOT NULL,
        status VARCHAR(16) NOT NULL, before_days TEXT NOT NULL, after_days TEXT NOT NULL,
        ledger_sequences TEXT NOT NULL, conflicts TEXT NOT NULL,
        actor_subject VARCHAR(71) NOT NULL, actor_account_id VARCHAR(36) NOT NULL, intent_evidence TEXT NOT NULL,
        membership_version_before INTEGER NOT NULL, membership_version_after INTEGER NOT NULL,
        resolution_of VARCHAR(64), created_at DATETIME NOT NULL,
        UNIQUE(resolution_of),
        FOREIGN KEY(command_id) REFERENCES operation_commands(command_id) ON DELETE RESTRICT,
        FOREIGN KEY(actor_account_id) REFERENCES member_accounts(id) ON DELETE RESTRICT,
        FOREIGN KEY(collection_id,person_id,response_revision) REFERENCES availability_response_revisions(collection_id,person_id,revision) ON DELETE RESTRICT,
        FOREIGN KEY(membership_id,person_id) REFERENCES team_memberships(membership_id,person_id) ON DELETE RESTRICT,
        FOREIGN KEY(resolution_of) REFERENCES availability_applications(command_id) ON DELETE RESTRICT,
        CHECK(status IN ('applied','pending')),
        CHECK(membership_version_before>=1 AND membership_version_after>=membership_version_before)
    )""")
    op.execute('CREATE INDEX ix_availability_application_response ON availability_applications(collection_id,person_id,response_revision)')


def downgrade():
    raise RuntimeError('Retain the matching source/database pair; no destructive downgrade.')
