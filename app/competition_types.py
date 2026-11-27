"""Reader for config/competition_types.csv.

The CSV is the *source* of competition types for a fresh database (setup_production,
seed_dev) and the input to tools/sync_competition_types.py, which applies committee
revisions to a database that is already populated. It is not read by the running app:
once seeded, the database is authoritative and the staff panel editor is how types
change. See docs/admin-guide.txt.

Columns: category, format, team_size, sessions_required, note
"""
import csv
from pathlib import Path

COMPETITION_TYPES_CSV = Path(__file__).parent.parent / "config" / "competition_types.csv"

HEADER = ["category", "format", "team_size", "sessions_required", "note"]


def load_competition_csv(path=None):
    """Return a list of dicts, one per competition type, in file order.

    Raises ValueError with the line number on any malformed row — these files are
    hand-edited by the club, so a precise complaint is worth more than a traceback.
    """
    path = Path(path) if path else COMPETITION_TYPES_CSV
    rows = []
    seen = set()

    with open(path, newline="", encoding="utf-8-sig") as f:
        for line_no, row in enumerate(csv.reader(f), 1):
            if not row or all(c.strip() == "" for c in row):
                continue
            # Optional header line, so the file is self-explanatory in a spreadsheet.
            if line_no == 1 and [c.strip().lower() for c in row[:2]] == HEADER[:2]:
                continue
            if len(row) != 5:
                raise ValueError(
                    f"{path.name} line {line_no}: expected 5 columns "
                    f"(category, format, team_size, sessions_required, note), got {len(row)}"
                )

            cat, fmt, ts, sr, note = (c.strip() for c in row)

            if not cat or not fmt:
                raise ValueError(f"{path.name} line {line_no}: blank category or format")

            if (cat, fmt) in seen:
                raise ValueError(f"{path.name} line {line_no}: duplicate entry '{cat} / {fmt}'")
            seen.add((cat, fmt))

            try:
                team_size = int(ts)
            except ValueError:
                raise ValueError(f"{path.name} line {line_no}: team_size '{ts}' is not a number")
            if team_size < 1 or team_size > 4:
                raise ValueError(f"{path.name} line {line_no}: team_size must be 1–4, got {team_size}")

            try:
                sessions_required = int(sr)
            except ValueError:
                raise ValueError(
                    f"{path.name} line {line_no}: sessions_required '{sr}' is not a number "
                    "(use 1, 2, or 0 for 'member chooses')"
                )
            if sessions_required not in (0, 1, 2):
                raise ValueError(
                    f"{path.name} line {line_no}: sessions_required must be 1, 2, "
                    f"or 0 for 'member chooses' — got {sessions_required}"
                )

            rows.append({
                "category":          cat,
                "format":            fmt,
                "team_size":         team_size,
                "sessions_required": sessions_required,
                "note":              note,
            })

    if not rows:
        raise ValueError(f"{path.name}: no competition types found")
    return rows
