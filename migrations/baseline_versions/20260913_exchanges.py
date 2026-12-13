"""Exchange requests and assignment claims, fresh isolated databases only."""
from alembic import op

revision = "20260913_exchanges"
down_revision = "20260913_members"
branch_labels = None
depends_on = None


def upgrade():
    for sql in (
        "CREATE TABLE member_exchanges (id VARCHAR(36) PRIMARY KEY NOT NULL, schedule_id VARCHAR NOT NULL REFERENCES publication_series(schedule_id), applicant_id VARCHAR NOT NULL REFERENCES member_accounts(id), recipient_id VARCHAR NOT NULL REFERENCES member_accounts(id), policy_revision INTEGER NOT NULL REFERENCES collaboration_policy_revisions(revision), document TEXT NOT NULL, status VARCHAR(32) NOT NULL, version INTEGER NOT NULL, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, reply_deadline DATETIME, command_id VARCHAR NOT NULL UNIQUE REFERENCES operation_commands(command_id), CONSTRAINT ck_exchange_version CHECK (version>=1), CONSTRAINT ck_exchange_distinct_parties CHECK (applicant_id!=recipient_id), CONSTRAINT ck_exchange_status CHECK (status IN ('WAITING_RECIPIENT','WAITING_HEAD','AWAITING_PUBLICATION','APPLIED','DECLINED','CANCELLED','EXPIRED','INVALIDATED','NEEDS_RECONFIRMATION')))",
        "CREATE INDEX ix_exchange_applicant ON member_exchanges (applicant_id,created_at)",
        "CREATE INDEX ix_exchange_recipient ON member_exchanges (recipient_id,created_at)",
        "CREATE INDEX ix_exchange_schedule_status ON member_exchanges (schedule_id,status)",
        "CREATE INDEX ix_exchange_deadline ON member_exchanges (status,reply_deadline)",
        "ALTER TABLE member_exchanges ADD COLUMN final_deadline DATETIME NOT NULL",
        "CREATE INDEX ix_exchange_final_deadline ON member_exchanges (status,final_deadline)",
        "CREATE TABLE exchange_reservations (schedule_id VARCHAR NOT NULL REFERENCES publication_series(schedule_id), duty_date DATE NOT NULL, business VARCHAR(64) NOT NULL, seat_index INTEGER NOT NULL, request_id VARCHAR NOT NULL REFERENCES member_exchanges(id), PRIMARY KEY (schedule_id,duty_date,business,seat_index))",
        "CREATE INDEX ix_exchange_reservation_owner ON exchange_reservations (request_id)",
        "CREATE TABLE exchange_events (request_id VARCHAR NOT NULL REFERENCES member_exchanges(id), version INTEGER NOT NULL, action VARCHAR(40) NOT NULL, actor_id VARCHAR REFERENCES member_accounts(id), actor_basis VARCHAR(32) NOT NULL, evidence TEXT NOT NULL, created_at DATETIME NOT NULL, command_id VARCHAR NOT NULL REFERENCES operation_commands(command_id), PRIMARY KEY (request_id,version))",
        "CREATE TABLE member_notifications (request_id VARCHAR NOT NULL REFERENCES member_exchanges(id), version INTEGER NOT NULL, account_id VARCHAR NOT NULL REFERENCES member_accounts(id), kind VARCHAR(40) NOT NULL, created_at DATETIME NOT NULL, PRIMARY KEY (request_id,version,account_id))",
        "CREATE INDEX ix_member_notification_account ON member_notifications (account_id,created_at)",
    ):
        op.execute(sql)


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; never drop member consent history implicitly.")
