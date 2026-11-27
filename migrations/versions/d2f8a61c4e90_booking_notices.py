"""booking_notices table

Revision ID: d2f8a61c4e90
Revises: b61e0c3f9a27
Create Date: 2026-10-09 17:30:00.000000

One row per person owed a combined email about a booking — the recipient, what
it is about (a competition match, or one booking of any other type), and when
the changes began and last happened. Rows are written when a member makes or
changes a booking and deleted when the one email goes (app/digest.py). Starts
empty.

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd2f8a61c4e90'
down_revision = 'b61e0c3f9a27'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'booking_notices',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('recipient_id', sa.Integer(), nullable=False),
        sa.Column('booker_id', sa.Integer(), nullable=False),
        sa.Column('category', sa.String(), nullable=False),
        sa.Column('fmt', sa.String(), nullable=False),
        sa.Column('slot_id', sa.Integer(), nullable=False),
        sa.Column('first_at', sa.DateTime(), nullable=False),
        sa.Column('last_at', sa.DateTime(), nullable=False),
        sa.Column('already_told', sa.Boolean(), nullable=False),
        sa.Column('self_acted', sa.Boolean(), nullable=False),
        sa.Column('gone_by_other', sa.Boolean(), nullable=False),
        sa.Column('note', sa.String(), nullable=True),
        sa.Column('changed_by_id', sa.Integer(), nullable=True),
        sa.Column('staff_told_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['recipient_id'], ['members.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('recipient_id', 'booker_id', 'category', 'fmt', 'slot_id',
                            name='uq_booking_notice_subject'),
    )


def downgrade():
    op.drop_table('booking_notices')
