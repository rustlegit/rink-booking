#!/usr/bin/env python
"""Re-apply the card appearance in config/booking_types.toml to slots already booked.

Booking type rules are SNAPSHOTTED onto each slot when it is created, so editing
booking_types.toml changes new bookings only and leaves existing ones alone. That
is deliberate and it is right for rules: a policy change must never retroactively
alter what an already-made booking means.

Appearance is the exception, because appearance means nothing. Left alone, a
palette or type-size change produces a mixed grid — two shades of "Ladder" side by
side, or one card's booker name larger than the next — which members reasonably
read as significant. This script is the way to make the grid consistent again.

Resynced (see APPEARANCE_FIELDS): the three colours, and the style and size of the
three card lines. That is nine columns, and the limit is the point:

  - line1/2/3_SOURCE is NOT resynced, though it sits in the same block of the
    model. Source decides *what the card says* — the booker's name, or the booking
    note, or the pool count. Changing it on an existing booking changes the
    information shown about it, which is a different kind of decision from changing
    how that information looks. Add it here only deliberately.

  - The BEHAVIOURAL fields — partner_entry, provisional_allowed,
    reallocation_allowed and the rest — must never be added. They are the terms
    bookings were made under. If a rule genuinely must change for existing slots,
    that needs thinking through, not a resync.

Which database it writes to is decided by the machine it runs on, not by an
argument — DATABASE_URL from secrets.toml, overridden by database_url in dev.toml
if that file is present (config.py:73-86). There is no environment override. So the
script prints the path it resolved and requires confirmation before writing;
reading that line is the check that you are not on production by accident.

Cancelled slots are included. They are not drawn on the grid, but leaving them on a
retired palette serves no purpose.

Nothing is written to booking_audit: this changes appearance, not any booking.

Dry run by default. Nothing is written without --apply.

    python tools/resync_slot_appearance.py            # show what would change
    python tools/resync_slot_appearance.py --apply    # write it (asks to confirm)
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from flask import current_app
from sqlalchemy import func, or_

from app import create_app
from app.models import db, Slot

# (slot column, booking_types.toml key). The only columns this script may touch.
# Read the docstring before adding to this list: it stays cosmetic.
APPEARANCE_FIELDS = (
    ("booking_type_background_colour", "background_colour"),
    ("booking_type_border_colour",     "border_colour"),
    ("booking_type_text_colour",       "text_colour"),
    ("booking_type_line1_style",       "line1_style"),
    ("booking_type_line2_style",       "line2_style"),
    ("booking_type_line3_style",       "line3_style"),
    ("booking_type_line1_size",        "line1_size"),
    ("booking_type_line2_size",        "line2_size"),
    ("booking_type_line3_size",        "line3_size"),
)


def _describe_database(url):
    """Human-readable target for the confirmation line, without leaking a password."""
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):] or "(in-memory)"
    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", url)


def _fmt(value):
    """Style and size are routinely empty — show that rather than printing nothing."""
    return '""' if value in (None, "") else value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="write the changes (default is a dry run)")
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        cfg = current_app.config["APP_CONFIG"]
        booking_types = cfg["BOOKING_TYPES"]
        database = _describe_database(cfg["DATABASE_URL"])

        total_slots = db.session.query(func.count(Slot.id)).scalar()

        print(f"Database: {database}")
        print(f"Slots:    {total_slots}\n")

        # Every distinct appearance actually present, per booking type.
        columns = [getattr(Slot, col) for col, _toml_key in APPEARANCE_FIELDS]
        rows = db.session.query(
            Slot.booking_type_key, *columns, func.count(Slot.id),
        ).group_by(
            Slot.booking_type_key, *columns,
        ).order_by(Slot.booking_type_key).all()

        planned, unknown, matched = [], {}, 0

        for row in rows:
            key, count = row[0], row[-1]
            current = tuple(row[1:1 + len(APPEARANCE_FIELDS)])

            bt = booking_types.get(key)
            if bt is None:
                unknown[key] = unknown.get(key, 0) + count
                continue

            target = tuple(bt.get(toml_key, "") for _col, toml_key in APPEARANCE_FIELDS)
            if current == target:
                matched += count
                continue
            planned.append((key, current, target, count))

        if planned:
            print(f"WOULD RESTYLE ({sum(p[3] for p in planned)} slots):")
            for key, current, target, count in planned:
                print(f"  {key}  ({count} slot{'s' if count != 1 else ''})")
                for (col, _toml_key), now, new in zip(APPEARANCE_FIELDS, current, target):
                    if now != new:
                        label = col.replace("booking_type_", "")
                        print(f"      {label:<20} {_fmt(now)}  ->  {_fmt(new)}")
            print()

        if unknown:
            print(f"BOOKING TYPES NOT IN booking_types.toml ({len(unknown)}) — left untouched:")
            for key, count in sorted(unknown.items()):
                print(f"  {key}  ({count} slots)")
            print("  A renamed or removed type. Restyle these by hand if they matter.\n")

        if matched:
            print(f"Already correct: {matched} slots.\n")

        if not planned:
            print("Nothing to do — every slot already matches booking_types.toml.")
            return 0

        if not args.apply:
            print("DRY RUN — nothing written. Re-run with --apply to make these changes.")
            return 0

        print(f"About to restyle {sum(p[3] for p in planned)} slots in:")
        print(f"  {database}")
        if input("Type YES to apply: ").strip() != "YES":
            print("Cancelled — nothing written.")
            return 1

        applied = 0
        for key in {p[0] for p in planned}:
            bt = booking_types[key]
            values = {col: bt.get(toml_key, "") for col, toml_key in APPEARANCE_FIELDS}
            applied += Slot.query.filter(
                Slot.booking_type_key == key,
                or_(*[getattr(Slot, col) != value for col, value in values.items()]),
            ).update(values, synchronize_session=False)
        db.session.commit()

        print(f"Applied: {applied} slots restyled.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
