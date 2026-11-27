"""steward member_id fk

Revision ID: e2f792624421
Revises: 83086ed463b7
Create Date: 2026-05-11 22:22:21.567087

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e2f792624421'
down_revision = '83086ed463b7'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('stewards', schema=None) as batch_op:
        batch_op.add_column(sa.Column('member_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_stewards_member_id', 'members', ['member_id'], ['id'])


def downgrade():
    with op.batch_alter_table('stewards', schema=None) as batch_op:
        batch_op.drop_constraint('fk_stewards_member_id', type_='foreignkey')
        batch_op.drop_column('member_id')
