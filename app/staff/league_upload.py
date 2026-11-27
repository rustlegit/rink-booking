# app/staff/league_upload.py — league CSV parsing, rink assignment, and diff engine.
#
# Handles the per-match format used for league batch uploads:
#   league_name, session_time, date, home_team, away_team
#
# Column positions are fixed (not configurable) — the format is specific to league.
# Rinks are assigned randomly from free rinks for each (date, session) group.
#
# Identity key: (date, session_time, line1, line2, line3) — any change to any field
# appears as a cancel + re-add rather than an in-place modification.

import csv
import io
import random
from datetime import datetime, date as date_type


def _parse_time_str(s):
    """Parse "9.30am" / "1.00pm" → integer (930 / 1300). Returns None on failure."""
    s = s.strip().lower()
    if s.endswith("am"):
        am_pm, s = "am", s[:-2]
    elif s.endswith("pm"):
        am_pm, s = "pm", s[:-2]
    else:
        return None

    parts = s.split(".")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (1 <= h <= 12) or not (0 <= m <= 59):
        return None

    if am_pm == "am":
        h = 0 if h == 12 else h
    else:
        h = h if h == 12 else h + 12

    return h * 100 + m


def _fmt_time(t):
    h, m = divmod(t, 100)
    suffix = "am" if h < 12 else "pm"
    if h > 12:
        h -= 12
    if h == 0:
        h = 12
    return f"{h}:{m:02d}{suffix}"


def parse_league_csv(file_bytes):
    """Parse a league CSV with columns: league_name, session_time, date, home_team, away_team.

    Returns (rows, errors).

    rows — list of dicts:
        {
            'date':    str,  ISO date e.g. "2025-09-16"
            'session': int,  numeric session time e.g. 930
            'line1':   str,  league name
            'line2':   str,  home team
            'line3':   str,  away team
        }
    """
    text = file_bytes.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text))

    rows   = []
    errors = []

    for i, raw in enumerate(reader, start=1):
        if not any(c.strip() for c in raw):
            continue

        def col(n):
            return raw[n - 1].strip() if len(raw) >= n else ""

        league_name = col(1)
        time_str    = col(2)
        date_str    = col(3)
        home_team   = col(4)
        away_team   = col(5)

        if not date_str:
            errors.append(f"Row {i}: date is blank — row skipped.")
            continue
        try:
            try:
                row_date = datetime.strptime(date_str, "%d/%m/%y").date()
            except ValueError:
                row_date = datetime.strptime(date_str, "%d/%m/%Y").date()
        except ValueError:
            errors.append(f"Row {i}: cannot parse date '{date_str}' — row skipped.")
            continue

        if not time_str:
            errors.append(f"Row {i} ({date_str}): session time is blank — row skipped.")
            continue
        session_int = _parse_time_str(time_str)
        if session_int is None:
            errors.append(f"Row {i} ({date_str}): cannot parse session time '{time_str}' — row skipped.")
            continue

        if not league_name:
            errors.append(f"Row {i} ({date_str} {_fmt_time(session_int)}): league name is blank — row skipped.")
            continue
        if not home_team:
            errors.append(f"Row {i} ({date_str} {_fmt_time(session_int)}): home team is blank — row skipped.")
            continue
        if not away_team:
            errors.append(f"Row {i} ({date_str} {_fmt_time(session_int)}): away team is blank — row skipped.")
            continue

        rows.append({
            "date":    row_date.isoformat(),
            "session": session_int,
            "line1":   league_name,
            "line2":   home_team,
            "line3":   away_team,
        })

    return rows, errors


def _assign_rinks(new_slots, all_rinks, freed_by_group=None):
    """Assign rinks to new league slots from free rinks for each (date, session) group.

    Mutates new_slots in place: adds 'rink_number' and 'num_sessions' = 1 to each row.

    freed_by_group — {(date_iso, session_time): {rink_id, ...}} of rinks this same
    diff is about to free by cancelling their slots. A cell occupied only by a slot
    this diff cancels is free for this diff's purposes: league identity is the whole
    row, so any fixture edit is a cancel + re-add, and on a fully-booked league night
    the outgoing slot would otherwise count against its own replacement. apply_diff
    cancels and flushes before creating, so the cell really is free by then.

    If any (date, session) group has more fixtures than free rinks, the upload is
    rejected entirely. Returns a list of fatal error strings (non-empty means reject)
    or an empty list on success.
    """
    from app.models import Slot
    from collections import defaultdict

    freed_by_group = freed_by_group or {}

    groups = defaultdict(list)
    for idx, row in enumerate(new_slots):
        groups[(row["date"], row["session"])].append(idx)

    fatal_errors = []
    free_by_group = {}   # (date_str, session_time) -> [Rink]  (reused when assigning)

    for (date_str, session_time), indices in groups.items():
        d = date_type.fromisoformat(date_str)

        occupied_rink_ids = {
            s.rink_id for s in Slot.query.filter(
                Slot.date == d,
                Slot.session_time == session_time,
                Slot.cancelled_at == None,
            ).all()
        }
        freed = freed_by_group.get((date_str, session_time), set())
        occupied_rink_ids -= freed

        free_rinks = [r for r in all_rinks if r.id not in occupied_rink_ids]
        free_by_group[(date_str, session_time)] = free_rinks
        needed = len(indices)
        available = len(free_rinks)

        if needed > available:
            names = ", ".join(
                f"{new_slots[idx]['line2']} v {new_slots[idx]['line3']}"
                for idx in indices
            )
            freed_note = ""
            freed_here = len([r for r in free_rinks if r.id in freed])
            if freed_here:
                freed_note = (
                    f" ({freed_here} of them freed by this upload's own cancellations)"
                )
            fatal_errors.append(
                f"{date_str} {_fmt_time(session_time)}: {needed} fixture(s) but only "
                f"{available} free rink(s){freed_note} — upload rejected. Fixtures: {names}."
            )

    if fatal_errors:
        return fatal_errors

    # All groups have enough rinks — assign them from the same free lists.
    for (date_str, session_time), indices in groups.items():
        free_rinks = list(free_by_group[(date_str, session_time)])
        random.shuffle(free_rinks)

        for pos, idx in enumerate(indices):
            row = new_slots[idx]
            row["rink_number"]  = free_rinks[pos].number
            row["num_sessions"] = 1

    return []


def build_league_diff(incoming_rows, existing_slots, all_rinks, today=None):
    """Build a diff for a league upload.

    incoming_rows  — list of dicts from parse_league_csv (session times validated).
    existing_slots — list of active primary Slot ORM objects from the existing batch.
    all_rinks      — list of active Rink ORM objects.
    today          — date object; rows dated before this are excluded from new additions
                     and existing slots dated before this are excluded from cancellations.
                     Pass None to skip past-date filtering (tests / re-use in other contexts).

    Identity key: (date, session_time, line1, line2, line3).
    Any change to any field = cancel + re-add (no modified_slots category).

    Returns (diff, anomalies) on success, or (None, error_list) if the upload must
    be rejected (e.g. insufficient rinks for a fixture group).
    """
    # Split existing slots into past (frozen) and future (eligible for cancellation).
    if today is not None:
        existing_future = [s for s in existing_slots if s.date >= today]
        existing_past   = [s for s in existing_slots if s.date <  today]
    else:
        existing_future = existing_slots
        existing_past   = []

    existing_by_key = {
        (s.date.isoformat(), s.session_time, s.line1, s.line2, s.line3): s
        for s in existing_future
    }
    incoming_by_key = {
        (r["date"], r["session"], r["line1"], r["line2"], r["line3"]): r
        for r in incoming_rows
        if today is None or date_type.fromisoformat(r["date"]) >= today
    }

    # Check for duplicate rows in the CSV (same identity key appearing more than once).
    seen = {}
    duplicates = []
    for r in incoming_rows:
        if today is not None and date_type.fromisoformat(r["date"]) < today:
            continue
        key = (r["date"], r["session"], r["line1"], r["line2"], r["line3"])
        if key in seen:
            duplicates.append(
                f"{r['date']} {_fmt_time(r['session'])} {r['line2']} v {r['line3']}: "
                "duplicate row — only first occurrence kept."
            )
        else:
            seen[key] = r

    new_slots_raw = [
        dict(r) for key, r in incoming_by_key.items()
        if key not in existing_by_key
    ]

    removed_slots = [
        {
            "slot_id":     s.id,
            "date":        key[0],
            "session":     key[1],
            "rink_number": s.rink.number,
            "line1":       s.line1,
            "line2":       s.line2,
            "line3":       s.line3,
            "num_sessions": 1,
        }
        for key, s in existing_by_key.items()
        if key not in incoming_by_key
    ]

    no_change = sum(1 for key in incoming_by_key if key in existing_by_key)
    no_change += len(existing_past)

    # Rinks this diff frees by cancelling their slots — available to its own new
    # fixtures. League slots are always single-session, so a removed slot frees
    # exactly its own cell and there is no continuation arithmetic here.
    freed_by_group = {}
    for key, s in existing_by_key.items():
        if key not in incoming_by_key:
            freed_by_group.setdefault((key[0], key[1]), set()).add(s.rink_id)

    result = _assign_rinks(new_slots_raw, all_rinks, freed_by_group)
    if result:
        return None, duplicates + result

    diff = {
        "new_slots":          new_slots_raw,
        "removed_slots":      removed_slots,
        "modified_slots":     [],
        "admin_modified_ids": [],
        "no_change":          no_change,
    }

    return diff, duplicates
