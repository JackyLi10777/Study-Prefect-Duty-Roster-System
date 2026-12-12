"""Fresh-only frozen command backup applicability; legacy records default to v1."""
from alembic import op

revision = "20261025_command_backup_policy"
down_revision = "20261023_delivery_exclusions"
branch_labels = None
depends_on = None


def upgrade():
    # migrate_database refuses a pre-existing database at any older head.
    # Column-local CHECK is equivalent to the named ORM table constraint.
    op.execute("ALTER TABLE operation_commands ADD COLUMN backup_policy_version INTEGER NOT NULL DEFAULT 1 "
               "CONSTRAINT ck_command_backup_policy_version CHECK "
               "(typeof(backup_policy_version) = 'integer' AND backup_policy_version IN (1, 2))")


def downgrade():
    raise RuntimeError("Retain the matching source/database pair; no destructive downgrade.")
