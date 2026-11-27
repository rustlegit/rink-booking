"""member_sync_records table

Revision ID: a4d9e6b17c52
Revises: c7a1f3d20b84
Create Date: 2026-10-05 10:40:00.000000

One row per membership file applied — its name, when it was confirmed, and a
one-line summary — so the Members page can say which file the member accounts
were last updated from. Starts empty: nothing recorded the files applied before
this, so the page shows no line until the next sync.

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a4d9e6b17c52'
down_revision = 'c7a1f3d20b84'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'member_sync_records',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('filename', sa.String(), nullable=False),
        sa.Column('applied_at', sa.DateTime(), nullable=False),
        sa.Column('summary', sa.String(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade():
    op.drop_table('member_sync_records')
