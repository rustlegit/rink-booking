"""backfill max_players on reserved slots

Revision ID: c7a1f3d20b84
Revises: 46b4b4bccac6
Create Date: 2026-08-24 21:20:00.000000

Data only — no schema change. slots.max_players already exists and already
holds a roll-up's member-chosen maximum; Reserved wrote NULL there and had
every later check re-read rink_capacity from live configuration instead.

Reserved slots created from now on snapshot the capacity at creation. This
fills in the ones already in the database so the rule is total: after it, no
active Reserved slot depends on live config for its cap, and the edit path can
stop reading one.

The value is the greater of the club's rink_capacity and the number of players
actually on the slot. Taking rink_capacity alone would leave a booking that is
already larger than the current setting refusing every edit, which is the
defect being fixed — an over-size booking is grandfathered at the size it has
rather than made unusable.

Cancelled slots are left alone: nothing edits them, and they are the record of
what was booked.

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c7a1f3d20b84'
down_revision = '46b4b4bccac6'
branch_labels = None
depends_on = None


# Read from club_settings.toml rather than hardcoded, so a club whose rinks
# differ backfills its own number. Falls back to 8 only if the file cannot be
# read at all, which the app itself refuses to start without.
def _rink_capacity():
    try:
        import tomllib
        from pathlib import Path
        path = Path(__file__).resolve().parents[2] / "config" / "club_settings.toml"
        with open(path, "rb") as fh:
            return tomllib.load(fh).get("booking", {}).get("rink_capacity", 8)
    except Exception:
        return 8


def upgrade():
    cap = _rink_capacity()
    conn = op.get_bind()
    # CASE rather than a max()/GREATEST call: the two engines spell that
    # function differently and this stays readable on either.
    players = """(SELECT COUNT(*) + 1
                    FROM slot_partners
                   WHERE slot_partners.slot_id = slots.id
                     AND slot_partners.withdrawn_at IS NULL)"""
    result = conn.execute(sa.text(f"""
        UPDATE slots
           SET max_players = CASE WHEN {players} > :cap THEN {players} ELSE :cap END
         WHERE booking_type_key = 'reserved'
           AND cancelled_at IS NULL
           AND max_players IS NULL
    """), {"cap": cap})
    print(f"Reserved slots given a snapshotted cap of at least {cap}: {result.rowcount}")


def downgrade():
    # Back to the state the old code expected: Reserved carries no cap of its
    # own and every check re-reads rink_capacity.
    conn = op.get_bind()
    result = conn.execute(sa.text("""
        UPDATE slots
           SET max_players = NULL
         WHERE booking_type_key = 'reserved'
           AND cancelled_at IS NULL
    """))
    print(f"Reserved slots returned to no stored cap: {result.rowcount}")
