#!/usr/bin/env python
"""Apply config/competition_types.csv to a database that is already populated.

setup_production.py seeds competition types only when the table is empty, so on a
live system the CSV is inert — the database is authoritative and the staff panel
editor is the normal way to change a type. This script is the bulk path: it is how
a committee revision affecting many competitions at once gets in, and how the club
loads sessions_required and note for the first time.

It is additive and non-destructive by design:
  - a CSV row matching an existing (category, format) UPDATES team_size,
    sessions_required and note;
  - a CSV row with no match is ADDED;
  - a database row absent from the CSV is REPORTED and left alone.

That last rule is deliberate. A truncated or half-edited CSV must never silently
deactivate live competition types, and deactivation is a decision for a human in the
staff panel — where the consequences are visible — not a side effect of a file being
short. (Member sync takes the same line with absent members.)

Dry run by default. Nothing is written without --apply.

    python tools/sync_competition_types.py            # show what would change
    python tools/sync_competition_types.py --apply    # write it
"""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from app import create_app
from app.competition_types import load_competition_csv
from app.models import db, CompetitionType

SESSIONS_LABEL = {0: "member chooses", 1: "1 session", 2: "2 sessions"}


def _fmt_note(note):
    if not note:
        return "(none)"
    return f'"{note}"' if len(note) <= 60 else f'"{note[:57]}..."'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="write the changes (default is a dry run)")
    parser.add_argument("--csv", default=None,
                        help="path to the CSV (default: config/competition_types.csv)")
    args = parser.parse_args()

    try:
        rows = load_competition_csv(args.csv)
    except (ValueError, OSError) as e:
        print(f"ERROR: {e}")
        return 1

    app = create_app()
    with app.app_context():
        existing = {(ct.category, ct.format): ct for ct in CompetitionType.query.all()}
        seen = set()
        updates, additions = [], []

        for r in rows:
            key = (r["category"], r["format"])
            seen.add(key)
            ct = existing.get(key)

            if ct is None:
                additions.append(r)
                continue

            changes = []
            if ct.team_size != r["team_size"]:
                changes.append(f"team_size {ct.team_size} -> {r['team_size']}")
            if ct.sessions_required != r["sessions_required"]:
                changes.append(
                    f"sessions {SESSIONS_LABEL[ct.sessions_required]} "
                    f"-> {SESSIONS_LABEL[r['sessions_required']]}"
                )
            if (ct.note or "") != r["note"]:
                changes.append(f"note {_fmt_note(ct.note)} -> {_fmt_note(r['note'])}")
            if changes:
                updates.append((ct, r, changes))

        absent = [ct for key, ct in existing.items() if key not in seen]

        print(f"CSV rows: {len(rows)}   database rows: {len(existing)}\n")

        if updates:
            print(f"UPDATE ({len(updates)}):")
            for ct, _r, changes in updates:
                print(f"  {ct.category} / {ct.format}")
                for c in changes:
                    print(f"      {c}")
            print()

        if additions:
            print(f"ADD ({len(additions)}):")
            for r in additions:
                print(f"  {r['category']} / {r['format']}  "
                      f"team_size={r['team_size']}, "
                      f"{SESSIONS_LABEL[r['sessions_required']]}, note={_fmt_note(r['note'])}")
            print()

        if absent:
            print(f"IN DATABASE BUT NOT IN THE CSV ({len(absent)}) — left untouched:")
            for ct in absent:
                state = "active" if ct.active else "inactive"
                print(f"  {ct.category} / {ct.format}  ({state})")
            print("  If any of these should go, deactivate them in the staff panel.\n")

        if not updates and not additions:
            print("Nothing to do — the database already matches the CSV.")
            return 0

        if not args.apply:
            print("DRY RUN — nothing written. Re-run with --apply to make these changes.")
            return 0

        now = datetime.now(timezone.utc)
        for ct, r, _changes in updates:
            ct.team_size         = r["team_size"]
            ct.sessions_required = r["sessions_required"]
            ct.note              = r["note"]
        for r in additions:
            db.session.add(CompetitionType(
                category=r["category"], format=r["format"], team_size=r["team_size"],
                sessions_required=r["sessions_required"], note=r["note"],
                created_at=now, active=True,
            ))
        db.session.commit()
        print(f"Applied: {len(updates)} updated, {len(additions)} added.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
