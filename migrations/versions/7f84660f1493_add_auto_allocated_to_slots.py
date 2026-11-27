"""add auto_allocated to slots

Revision ID: 7f84660f1493
Revises: 5d2ef8667b46
Create Date: 2026-05-08 20:47:37.769579

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '7f84660f1493'
down_revision = '5d2ef8667b46'
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "ALTER TABLE slots ADD COLUMN auto_allocated BOOLEAN NOT NULL DEFAULT 0"
    )


def downgrade():
    with op.batch_alter_table('slots', schema=None) as batch_op:
        batch_op.drop_column('auto_allocated')
