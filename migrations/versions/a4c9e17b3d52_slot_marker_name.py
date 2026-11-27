"""slots.marker_name

Revision ID: a4c9e17b3d52
Revises: d2f8a61c4e90
Create Date: 2026-10-10 21:00:00.000000

The name of the marker for a singles competition game, typed by the booker.
Free text: a marker is usually a club member but need not be. NULL on every
existing booking and on every booking that is not a singles competition.

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a4c9e17b3d52'
down_revision = 'd2f8a61c4e90'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('slots', sa.Column('marker_name', sa.String(), nullable=True))


def downgrade():
    with op.batch_alter_table('slots') as batch_op:
        batch_op.drop_column('marker_name')
