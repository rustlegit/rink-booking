"""hour choice: one-hour roll-up players and ladder hours

Revision ID: b61e0c3f9a27
Revises: a4d9e6b17c52
Create Date: 2026-10-07 20:00:00.000000

Three columns, all additive:

  slots.booking_type_hour_choice  the type's rule, snapshotted like the others
  slots.booker_hours              a roll-up booker's own mark
  slot_partners.hours             everyone else's

The snapshot column is backfilled, for slots not yet played, from
booking_types.toml as it stands when the migration runs. Ladder events are
uploaded weeks ahead and their slots already exist, so without the backfill the
choice would not be offered on any of them until each batch was uploaded again.
Past slots stay "none": nothing about them can change now. No person's row is
changed — every existing participant stays unmarked, which on a roll-up is the
whole session and on a ladder is "2 games if space permits".

"""
import os
import tomllib

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b61e0c3f9a27'
down_revision = 'a4d9e6b17c52'
branch_labels = None
depends_on = None


def _hour_choices():
    path = os.path.join(os.path.dirname(__file__), "..", "..", "config", "booking_types.toml")
    with open(path, "rb") as f:
        types = tomllib.load(f).get("booking_types", [])
    return {
        bt["key"]: bt["hour_choice"]
        for bt in types
        if bt.get("hour_choice") in ("one_hour", "first_second")
    }


def upgrade():
    with op.batch_alter_table('slots', schema=None) as batch_op:
        batch_op.add_column(sa.Column('booking_type_hour_choice', sa.String(),
                                      nullable=False, server_default='none'))
        batch_op.add_column(sa.Column('booker_hours', sa.String(), nullable=True))
    with op.batch_alter_table('slot_partners', schema=None) as batch_op:
        batch_op.add_column(sa.Column('hours', sa.String(), nullable=True))

    bind = op.get_bind()
    for key, choice in _hour_choices().items():
        bind.execute(
            sa.text(
                "UPDATE slots SET booking_type_hour_choice = :choice "
                "WHERE booking_type_key = :key AND cancelled_at IS NULL "
                "AND date >= date('now')"
            ),
            {"choice": choice, "key": key},
        )


def downgrade():
    with op.batch_alter_table('slot_partners', schema=None) as batch_op:
        batch_op.drop_column('hours')
    with op.batch_alter_table('slots', schema=None) as batch_op:
        batch_op.drop_column('booker_hours')
        batch_op.drop_column('booking_type_hour_choice')
