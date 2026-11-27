"""add password_reset_required to members

Revision ID: 5d2ef8667b46
Revises: c796af5bd75e
Create Date: 2026-05-08 19:09:43.568762

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '5d2ef8667b46'
down_revision = 'c796af5bd75e'
branch_labels = None
depends_on = None


def upgrade():
    # Direct ALTER TABLE avoids batch_alter_table's full table-recreate, which
    # fails on SQLite when FK-referencing tables (slots, slot_partners) exist.
    # SQLite supports ADD COLUMN with a DEFAULT on non-empty tables.
    op.execute(
        "ALTER TABLE members ADD COLUMN password_reset_required BOOLEAN NOT NULL DEFAULT 0"
    )


def downgrade():
    # SQLite does not support DROP COLUMN on older versions; batch approach needed.
    with op.batch_alter_table('members', schema=None) as batch_op:
        batch_op.drop_column('password_reset_required')
