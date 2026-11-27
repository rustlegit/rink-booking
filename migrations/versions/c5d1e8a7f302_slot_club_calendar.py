"""slots.on_calendar, slots.calendar_time

Revision ID: c5d1e8a7f302
Revises: b7e3c19d5f20
Create Date: 2026-11-02 12:00:00.000000

The club website's calendar is read from the booking system. on_calendar says
whether a booking appears on it; calendar_time is the start time it shows
there, as a number like session_time (930 = 9:30 am), NULL meaning the session
time. Both are set on the primary slot of a multi-session booking only.
Every existing booking starts off the calendar; tools/calendar_initial_load.py
sets the ones the website's calendar held at the switch.

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c5d1e8a7f302'
down_revision = 'b7e3c19d5f20'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('slots', sa.Column('on_calendar', sa.Boolean(), nullable=False,
                                     server_default=sa.false()))
    op.add_column('slots', sa.Column('calendar_time', sa.Integer(), nullable=True))


def downgrade():
    with op.batch_alter_table('slots') as batch_op:
        batch_op.drop_column('calendar_time')
        batch_op.drop_column('on_calendar')
