"""drop created_by_id from competition_types

Revision ID: a1b2c3d4e5f6
Revises: e90cb83b2a64
Create Date: 2026-05-20

"""
from alembic import op

revision = 'a1b2c3d4e5f6'
down_revision = 'e90cb83b2a64'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('competition_types') as batch_op:
        batch_op.drop_column('created_by_id')


def downgrade():
    import sqlalchemy as sa
    with op.batch_alter_table('competition_types') as batch_op:
        batch_op.add_column(sa.Column('created_by_id', sa.Integer(), nullable=True))
