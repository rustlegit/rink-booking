"""Dev-only: create, list and clear closed-week maps straight in the database.

Written before the staff panel could do this, and kept for the one thing the
panel deliberately cannot do: put a map into a fixed state in one command, past
dates and all, so a scenario can be set up and torn down repeatedly.

⚠ IT HAS NO BOOKING GUARD. The panel refuses any change that would close a
session a member has booked; this writes the row regardless. A map created here
can therefore close a booked session, which then shows up later as a refusal
somewhere else — deleting the map that was holding that closure off, for
instance. If you are testing behaviour rather than setting up a fixture, use the
panel.

Refuses to run without config/dev.toml, so it cannot touch production: the map it
writes governs what members may book.

  python dev_closed_week_map.py show
  python dev_closed_week_map.py set 2026-09-14 "winter week" Sat=1600,1815 Sun=1400,1600,1815
  python dev_closed_week_map.py set 2026-09-01 "all open"
  python dev_closed_week_map.py clear

'set' replaces any map already on that date. Day names are Mon Tue Wed Thu Fri Sat Sun.
"""

import os
import sys
from datetime import date, datetime, timezone

if not os.path.exists(os.path.join("config", "dev.toml")):
    sys.exit("Refusing to run: config/dev.toml is not present, so this is not a "
             "development environment.")

from app import create_app
from app.models import db, ClosedWeekMap, ClosedWeekCell, ClosedWeekException

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def show():
    maps = ClosedWeekMap.query.order_by(ClosedWeekMap.effective_from_date).all()
    if not maps:
        print("No maps. Every session is open (the state production is in).")
    for m in maps:
        by_day = {}
        for c in m.cells:
            by_day.setdefault(c.weekday, []).append(c.session_time)
        shape = "  ".join(
            f"{DAYS[wd]}={','.join(str(t) for t in sorted(by_day[wd]))}"
            for wd in sorted(by_day)
        ) or "(nothing shut)"
        print(f"from {m.effective_from_date}  {m.note or '-':<20} {shape}")
    for e in ClosedWeekException.query.order_by(ClosedWeekException.date).all():
        print(f"exception: {e.date} {e.session_time} open  {e.note or ''}")


def set_map(args):
    eff = date.fromisoformat(args[0])
    note = args[1] if len(args) > 1 and "=" not in args[1] else ""
    shape_args = args[2:] if note else args[1:]

    existing = ClosedWeekMap.query.filter_by(effective_from_date=eff).first()
    if existing:
        db.session.delete(existing)
        db.session.flush()

    m = ClosedWeekMap(
        effective_from_date=eff,
        note=note,
        created_at=datetime.now(timezone.utc),
        created_by="dev script",
    )
    for arg in shape_args:
        day, _, times = arg.partition("=")
        day = day.strip().title()[:3]
        if day not in DAYS:
            sys.exit(f"Unknown day '{day}' — use one of {' '.join(DAYS)}")
        for t in times.split(","):
            if t.strip():
                m.cells.append(ClosedWeekCell(weekday=DAYS.index(day),
                                              session_time=int(t)))
    db.session.add(m)
    db.session.commit()
    print(f"Map written: from {eff}, {len(m.cells)} closed cell(s).")


def clear():
    ClosedWeekException.query.delete()
    ClosedWeekCell.query.delete()
    ClosedWeekMap.query.delete()
    db.session.commit()
    print("All maps, cells and exceptions deleted.")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    with create_app().app_context():
        if cmd == "show":
            show()
        elif cmd == "set":
            set_map(sys.argv[2:])
            print()
            show()
        elif cmd == "clear":
            clear()
        else:
            sys.exit(__doc__)
