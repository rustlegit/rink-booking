#!/usr/bin/env python3
# run_backup.py — send the night's backup off-site to Backblaze B2.
#
# Two files go up each night, sharing one timestamp:
#
#   db-backups/rink-20260722-030314.db              the data
#   code-archives/rink-code-20260722-030314.bundle  the program
#
# The database half is a transactionally-consistent SQLite snapshot, safe to take
# while the app is serving. The code half is a git bundle of the whole repository
# — every commit, not just the current version — so a rebuild needs neither
# GitHub nor the developer's machine. The shared timestamp is the pairing: the
# code that goes with any backup is the archive of the same name.
#
# On failure it emails the admin and exits non-zero so the failure shows up in
# the scheduled-task log. The two halves report separately, because a failed code
# archive with the database safely uploaded is a very different morning from a
# failed database backup.
#
# This file is only a launcher. The work is in app/backup.py — run_backup() —
# so that it runs inside the Flask app context with config, logging and email
# available. Changes belong there; this file should rarely need touching.
#
# Intended for a PythonAnywhere *scheduled task*, once per day, separate from the
# daily-jobs task (run_daily_tasks.py). Example, daily at 03:00 UTC:
#   /home/<username>/.virtualenvs/rink-booking/bin/python /home/<username>/rink-booking/run_backup.py
#
# Until the B2 credentials are set in secrets.toml the run is skipped with a
# warning, so it is harmless to schedule before B2 is wired up.
#
# Retrieving any of this: run_restore.py. Full procedure: docs/break-glass-recovery.txt

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import create_app
from app.backup import run_backup


def main():
    app = create_app()
    run_backup(app)


if __name__ == "__main__":
    main()
