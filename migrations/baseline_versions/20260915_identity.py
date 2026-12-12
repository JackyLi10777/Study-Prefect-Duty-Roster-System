"""Separated identity and memberships, for fresh isolated databases only."""
from alembic import op
import sqlalchemy as sa

revision = "20260915_identity"
down_revision = "20260915_availability"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().exec_driver_sql("SELECT COUNT(*) FROM prefects").scalar():
        raise RuntimeError("Use a separate fresh database; do not convert rehearsal identities.")
    with op.batch_alter_table("prefects") as batch:
        batch.drop_index("uq_prefects_active_name_zh")
        batch.drop_index("uq_prefects_active_assist_fixed_weekday")
        batch.drop_constraint("ck_prefect_role_code", type_="check")
        for name in ("form", "class_name", "role_code", "history_weight", "history_duties",
                     "history_weight_anchor", "history_duties_anchor", "needs_mentoring",
                     "fixed_general_duty", "remarks", "active"):
            batch.drop_column(name)
    op.create_table("team_memberships",
        sa.Column("membership_id", sa.String(36), primary_key=True),
        sa.Column("person_id", sa.String(64), sa.ForeignKey("prefects.id"), nullable=False),
        sa.Column("team_id", sa.String(64), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("year_start", sa.Integer(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_before", sa.Date(), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("membership_version", sa.Integer(), nullable=False),
        sa.Column("form", sa.String(8), nullable=False),
        sa.Column("class_name", sa.String(16), nullable=False),
        sa.Column("role_code", sa.String(32), nullable=False),
        sa.Column("history_weight", sa.Float(), nullable=False),
        sa.Column("history_duties", sa.Integer(), nullable=False),
        sa.Column("history_weight_anchor", sa.Float(), nullable=False),
        sa.Column("history_duties_anchor", sa.Integer(), nullable=False),
        sa.Column("needs_mentoring", sa.Boolean(), nullable=False),
        sa.Column("fixed_general_duty", sa.String(16), nullable=False),
        sa.Column("remarks", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.CheckConstraint("role_code IN ('head', 'assistant_head', 'study_prefect')", name="ck_prefect_role_code"),
        sa.CheckConstraint("year_start BETWEEN 1 AND 9998", name="ck_membership_year"),
        sa.CheckConstraint("starts_on < ends_before", name="ck_membership_dates"),
        sa.CheckConstraint("membership_version >= 1", name="ck_membership_version"),
        sa.UniqueConstraint("person_id", "team_id", "year_start", name="uq_membership_year"),
        sa.UniqueConstraint("membership_id", "person_id", name="uq_membership_person"))
    with op.batch_alter_table("prefect_availability") as batch:
        batch.add_column(sa.Column("membership_id", sa.String(36), nullable=False))
        batch.drop_constraint("uq_prefect_availability", type_="unique")
        batch.create_unique_constraint("uq_prefect_availability", ["membership_id", "day"])
        batch.create_foreign_key("fk_baseline_membership_person", "team_memberships",
            ["membership_id", "prefect_id"], ["membership_id", "person_id"])
    with op.batch_alter_table("availability_changes", table_kwargs={"sqlite_autoincrement": True}) as batch:
        batch.add_column(sa.Column("membership_id", sa.String(36), nullable=False))
        batch.create_foreign_key("fk_change_membership_person", "team_memberships",
            ["membership_id", "person_id"], ["membership_id", "person_id"])
    op.create_index("uq_membership_current", "team_memberships", ["person_id", "team_id"],
        unique=True, sqlite_where=sa.text("is_current = 1"))
    op.create_index("uq_prefects_active_assist_fixed_weekday", "team_memberships",
        ["team_id", "year_start", "fixed_general_duty"], unique=True,
        sqlite_where=sa.text("active = 1 AND is_current = 1 AND role_code = 'assistant_head' AND fixed_general_duty <> 'NONE'"))
    with op.batch_alter_table("member_accounts", naming_convention={
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}) as batch:
        batch.drop_constraint("fk_member_accounts_prefect_id_member_emails", type_="foreignkey")
        batch.create_foreign_key("fk_member_accounts_person", "prefects", ["prefect_id"], ["id"])
    op.create_table("login_identities",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("member_accounts.id"), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("mailbox_subject", sa.String(71), nullable=False),
        sa.Column("issuer", sa.String(320), nullable=False),
        sa.Column("provider_subject", sa.String(320)),
        sa.Column("subject", sa.String(71), unique=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("bound", sa.Boolean(), nullable=False),
        sa.Column("verified_at", sa.DateTime()),
        sa.Column("valid_after", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("command_id", sa.String(64), sa.ForeignKey("operation_commands.command_id"), nullable=False),
        sa.UniqueConstraint("issuer", "provider_subject", name="uq_login_provider"),
        sa.CheckConstraint("version >= 1", name="ck_login_version"))
    op.create_index("uq_login_bound_email", "login_identities", ["email"], unique=True, sqlite_where=sa.text("bound = 1"))
    op.create_table("login_transfers",
        sa.Column("login_id", sa.String(36), sa.ForeignKey("login_identities.id"), primary_key=True),
        sa.Column("source_account_id", sa.String(36), sa.ForeignKey("member_accounts.id"), nullable=False),
        sa.Column("target_account_id", sa.String(36), sa.ForeignKey("member_accounts.id"), nullable=False),
        sa.Column("authorizer_id", sa.String(36), sa.ForeignKey("member_accounts.id"), nullable=False),
        sa.Column("authorizer_grant_version", sa.Integer(), nullable=False),
        sa.Column("state_fingerprint", sa.String(64), nullable=False),
        sa.Column("minimum_issued_at", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False), sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("command_id", sa.String(64), sa.ForeignKey("operation_commands.command_id"), nullable=False),
        sa.CheckConstraint("source_account_id != target_account_id", name="ck_transfer_distinct"),
        sa.CheckConstraint("status IN ('pending','completed','cancelled')", name="ck_transfer_status"),
        sa.CheckConstraint("version >= 1", name="ck_transfer_version"))
    op.create_table("global_grants",
        sa.Column("account_id", sa.String(36), sa.ForeignKey("member_accounts.id"), primary_key=True),
        sa.Column("grant", sa.String(32), primary_key=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("command_id", sa.String(64), sa.ForeignKey("operation_commands.command_id"), nullable=False),
        sa.CheckConstraint("grant = 'system_administrator'", name="ck_global_grant"),
        sa.CheckConstraint("version >= 1", name="ck_global_grant_version"))
    op.create_table("identity_security_events",
        sa.Column("sequence", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("command_id", sa.String(64), sa.ForeignKey("operation_commands.command_id"), nullable=False, unique=True),
        sa.Column("actor_account_id", sa.String(36), sa.ForeignKey("member_accounts.id")),
        sa.Column("target_account_id", sa.String(36), sa.ForeignKey("member_accounts.id"), nullable=False),
        sa.Column("kind", sa.String(64), nullable=False), sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False), sqlite_autoincrement=True)
    op.create_table("person_notices",
        sa.Column("event_id", sa.String(64), primary_key=True),
        sa.Column("person_id", sa.String(64), sa.ForeignKey("prefects.id"), primary_key=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("command_id", sa.String(64), sa.ForeignKey("operation_commands.command_id"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False), sa.Column("read_at", sa.DateTime()))
    op.create_table("person_source_mappings",
        sa.Column("namespace", sa.String(120), primary_key=True),
        sa.Column("source_key", sa.String(160), primary_key=True),
        sa.Column("person_id", sa.String(64), sa.ForeignKey("prefects.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("command_id", sa.String(64), sa.ForeignKey("operation_commands.command_id"), nullable=False),
        sa.CheckConstraint("version >= 1", name="ck_source_mapping_version"))
    op.create_table("person_corrections",
        sa.Column("command_id", sa.String(64), sa.ForeignKey("operation_commands.command_id"), primary_key=True),
        sa.Column("actor_account_id", sa.String(36), sa.ForeignKey("member_accounts.id"), nullable=False),
        sa.Column("person_id", sa.String(64), sa.ForeignKey("prefects.id"), nullable=False),
        sa.Column("action", sa.String(32), nullable=False), sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False))
    op.create_table("person_merges",
        sa.Column("source_id", sa.String(64), sa.ForeignKey("prefects.id"), primary_key=True),
        sa.Column("target_id", sa.String(64), sa.ForeignKey("prefects.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False), sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("restoration", sa.Text(), nullable=False), sa.Column("after_fingerprint", sa.String(64), nullable=False),
        sa.Column("command_id", sa.String(64), sa.ForeignKey("operation_commands.command_id"), nullable=False),
        sa.CheckConstraint("source_id != target_id", name="ck_merge_distinct"),
        sa.CheckConstraint("version >= 1", name="ck_merge_version"))


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; identity history is not disposable.")
