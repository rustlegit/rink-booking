#!/bin/bash
# utility_list_members.sh — dump all members currently in the system, column-aligned,
# for cross-checking against a beta test participant list.
#
# Run on PythonAnywhere from a Bash console, from the repo root:
#   bash utility_list_members.sh
#
# Writes member_list.txt in the current directory — view/download it from
# the PythonAnywhere Files tab.
#
# Optional first argument overrides the database path (defaults to the
# production path from docs/deployment-pythonanywhere.txt).

set -euo pipefail

DB_PATH="${1:-$HOME/rink-booking/db/rink.db}"
OUT_FILE="member_list.txt"

if [ ! -f "$DB_PATH" ]; then
    echo "Database not found at: $DB_PATH" >&2
    echo "Pass the correct path as an argument, e.g.:" >&2
    echo "  bash utility_list_members.sh db/rink.db" >&2
    exit 1
fi

sqlite3 "$DB_PATH" <<'SQL' > "$OUT_FILE"
.mode column
.headers on
.width 9 16 20 30 12 8
SELECT
    person_id,
    CASE WHEN instr(name, ' ') > 0 THEN substr(name, 1, instr(name, ' ') - 1) ELSE name END AS forename,
    CASE WHEN instr(name, ' ') > 0 THEN substr(name, instr(name, ' ') + 1) ELSE '' END AS surname,
    email,
    card_number,
    CASE WHEN active THEN 'active' ELSE deactivation_reason END AS status
FROM members
ORDER BY surname, forename;
SQL

COUNT=$(sqlite3 "$DB_PATH" "SELECT COUNT(*) FROM members;")
ACTIVE=$(sqlite3 "$DB_PATH" "SELECT COUNT(*) FROM members WHERE active;")

echo "Wrote $COUNT member(s) ($ACTIVE active) to $OUT_FILE"
