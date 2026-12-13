"""Fresh-only annual data contacts and independent membership classification."""
from alembic import op

revision = '20261013_member_profile_settings'
down_revision = '20261010_questionnaire_application'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE head_contact_revisions (
        team_id VARCHAR(64) NOT NULL, year_start INTEGER NOT NULL, revision INTEGER NOT NULL,
        membership_id VARCHAR(36) NOT NULL, person_id VARCHAR(64) NOT NULL,
        actor_account_id VARCHAR(36) NOT NULL, actor_subject VARCHAR(71) NOT NULL,
        command_id VARCHAR(64) NOT NULL, review TEXT NOT NULL, created_at DATETIME NOT NULL,
        PRIMARY KEY(team_id,year_start,revision),
        UNIQUE(command_id),
        FOREIGN KEY(team_id) REFERENCES teams(id),
        FOREIGN KEY(membership_id,person_id) REFERENCES team_memberships(membership_id,person_id),
        FOREIGN KEY(actor_account_id) REFERENCES member_accounts(id),
        FOREIGN KEY(command_id) REFERENCES operation_commands(command_id) ON DELETE RESTRICT,
        CHECK(year_start BETWEEN 1 AND 9998), CHECK(revision>=1))""")
    op.execute("""CREATE TABLE head_contact_current (
        team_id VARCHAR(64) NOT NULL, year_start INTEGER NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(team_id,year_start),
        FOREIGN KEY(team_id,year_start,revision) REFERENCES head_contact_revisions(team_id,year_start,revision) ON DELETE RESTRICT)""")
    op.execute("""CREATE TABLE membership_classification_revisions (
        membership_id VARCHAR(36) NOT NULL, revision INTEGER NOT NULL, person_id VARCHAR(64) NOT NULL,
        actor_account_id VARCHAR(36) NOT NULL, actor_subject VARCHAR(71) NOT NULL,
        command_id VARCHAR(64) NOT NULL, review TEXT NOT NULL, created_at DATETIME NOT NULL,
        PRIMARY KEY(membership_id,revision),
        UNIQUE(command_id),
        FOREIGN KEY(membership_id,person_id) REFERENCES team_memberships(membership_id,person_id),
        FOREIGN KEY(actor_account_id) REFERENCES member_accounts(id),
        FOREIGN KEY(command_id) REFERENCES operation_commands(command_id) ON DELETE RESTRICT,
        CHECK(revision>=1))""")


def downgrade():
    raise RuntimeError('Retain the matching source/database pair; no destructive downgrade.')
