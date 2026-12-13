"""Frozen fresh-baseline questionnaire schema; no populated-data conversion."""
from alembic import op

revision = '20261008_availability_collection'
down_revision = '20260920_delivery'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE availability_collection_revisions (
        collection_id VARCHAR(36) NOT NULL, version INTEGER NOT NULL,
        team_id VARCHAR(64) NOT NULL,
        year_start INTEGER NOT NULL, is_open BOOLEAN NOT NULL,
        definition_version VARCHAR(64) NOT NULL, limit_codepoints INTEGER NOT NULL,
        actor_account_id VARCHAR(36) NOT NULL,
        actor_subject VARCHAR(71) NOT NULL, intent_evidence TEXT NOT NULL,
        command_id VARCHAR(64) NOT NULL,
        created_at DATETIME NOT NULL, PRIMARY KEY(collection_id,version),
        UNIQUE(command_id),
        FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE RESTRICT,
        FOREIGN KEY(actor_account_id) REFERENCES member_accounts(id) ON DELETE RESTRICT,
        FOREIGN KEY(command_id) REFERENCES operation_commands(command_id) ON DELETE RESTRICT,
        CHECK(typeof(version)='integer' AND version>=1),
        CHECK(typeof(year_start)='integer' AND year_start BETWEEN 1 AND 9998),
        CHECK(is_open IN (0,1)),
        CHECK(team_id='study_prefects' AND definition_version='first_ever_study_prefect/1' AND limit_codepoints=1000)
    )""")
    op.execute("""CREATE TABLE availability_collection_current (
        collection_id VARCHAR(36) PRIMARY KEY NOT NULL, current_version INTEGER NOT NULL,
        team_id VARCHAR(64) NOT NULL, year_start INTEGER NOT NULL,
        FOREIGN KEY(team_id) REFERENCES teams(id) ON DELETE RESTRICT,
        UNIQUE(team_id,year_start),
        FOREIGN KEY(collection_id,current_version) REFERENCES availability_collection_revisions(collection_id,version) ON DELETE RESTRICT
    )""")
    op.execute("""CREATE TABLE availability_response_revisions (
        collection_id VARCHAR(36) NOT NULL, person_id VARCHAR(64) NOT NULL,
        revision INTEGER NOT NULL, collection_version INTEGER NOT NULL, membership_id VARCHAR(36) NOT NULL,
        actor_account_id VARCHAR(36) NOT NULL,
        identity_id VARCHAR(36) NOT NULL,
        actor_subject VARCHAR(71) NOT NULL, person_version INTEGER NOT NULL, membership_version INTEGER NOT NULL,
        name_snapshot VARCHAR(240) NOT NULL, class_snapshot VARCHAR(16) NOT NULL,
        answer_kind VARCHAR(32) NOT NULL, weekday_mask INTEGER NOT NULL, explanation TEXT NOT NULL,
        first_ever BOOLEAN, origin VARCHAR(16) NOT NULL, definition_version VARCHAR(64) NOT NULL,
        intent_evidence TEXT NOT NULL,
        command_id VARCHAR(64) NOT NULL,
        created_at DATETIME NOT NULL, PRIMARY KEY(collection_id,person_id,revision),
        UNIQUE(command_id),
        FOREIGN KEY(person_id) REFERENCES prefects(id) ON DELETE RESTRICT,
        FOREIGN KEY(actor_account_id) REFERENCES member_accounts(id) ON DELETE RESTRICT,
        FOREIGN KEY(identity_id) REFERENCES login_identities(id) ON DELETE RESTRICT,
        FOREIGN KEY(command_id) REFERENCES operation_commands(command_id) ON DELETE RESTRICT,
        FOREIGN KEY(collection_id,collection_version) REFERENCES availability_collection_revisions(collection_id,version) ON DELETE RESTRICT,
        FOREIGN KEY(membership_id,person_id) REFERENCES team_memberships(membership_id,person_id) ON DELETE RESTRICT,
        CHECK(typeof(revision)='integer' AND revision>=1 AND person_version>=1 AND membership_version>=1),
        CHECK(typeof(weekday_mask)='integer' AND ((answer_kind='weekdays' AND weekday_mask BETWEEN 1 AND 31) OR (answer_kind='none_available' AND weekday_mask=0))),
        CHECK(first_ever IS NULL OR first_ever IN (0,1)),
        CHECK(origin IN ('website','historical') AND (origin<>'website' OR first_ever IS NOT NULL)),
        CHECK(definition_version='first_ever_study_prefect/1')
    )""")
    op.execute("""CREATE TABLE availability_response_current (
        collection_id VARCHAR(36) NOT NULL, person_id VARCHAR(64) NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(collection_id,person_id),
        FOREIGN KEY(collection_id,person_id,revision) REFERENCES availability_response_revisions(collection_id,person_id,revision) ON DELETE RESTRICT
    )""")


def downgrade():
    raise RuntimeError('Retain the matching source/database pair; no destructive downgrade.')
