"""Versioned duty-date activation choices in the formal fresh baseline."""
import sqlalchemy as sa
from alembic import op

revision = '20261205_policy_calendar'
down_revision = '20261205_export_profiles'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('policy_calendar_revisions',
        sa.Column('year_start', sa.Integer(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('document', sa.Text(), nullable=False),
        sa.Column('command_id', sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint('year_start', 'revision'),
        sa.ForeignKeyConstraint(['command_id'], ['operation_commands.command_id']),
        sa.UniqueConstraint('command_id'),
        sa.CheckConstraint("typeof(year_start) = 'integer' AND year_start BETWEEN 1 AND 9998", name='ck_policy_calendar_year'),
        sa.CheckConstraint("typeof(revision) = 'integer' AND revision >= 1", name='ck_policy_calendar_revision'))


def downgrade():
    raise RuntimeError('Restore the matching database and application; retain policy calendar history.')
