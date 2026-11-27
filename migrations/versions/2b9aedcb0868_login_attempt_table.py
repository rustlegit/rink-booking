"""login_attempt table for the password login and admin unlock throttles

Revision ID: 2b9aedcb0868
Revises: c5d1e8a7f302
Create Date: 2026-11-16 09:30:00

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '2b9aedcb0868'
down_revision = 'c5d1e8a7f302'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('login_attempt',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('member_id', sa.Integer(), nullable=True),
    sa.Column('is_admin', sa.Boolean(), nullable=False),
    sa.Column('ip', sa.String(length=45), nullable=True),
    sa.Column('subject', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('success', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['member_id'], ['members.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('login_attempt', schema=None) as batch_op:
        batch_op.create_index('ix_login_attempt_member_created', ['member_id', 'created_at'], unique=False)
        batch_op.create_index('ix_login_attempt_kind_ip_created', ['kind', 'ip', 'created_at'], unique=False)
        batch_op.create_index('ix_login_attempt_kind_admin_created', ['kind', 'is_admin', 'created_at'], unique=False)
        batch_op.create_index('ix_login_attempt_kind_subject_ip_created', ['kind', 'subject', 'ip', 'created_at'], unique=False)


def downgrade():
    with op.batch_alter_table('login_attempt', schema=None) as batch_op:
        batch_op.drop_index('ix_login_attempt_kind_subject_ip_created')
        batch_op.drop_index('ix_login_attempt_kind_admin_created')
        batch_op.drop_index('ix_login_attempt_kind_ip_created')
        batch_op.drop_index('ix_login_attempt_member_created')

    op.drop_table('login_attempt')
