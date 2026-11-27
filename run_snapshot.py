#!/usr/bin/env python3
# run_snapshot.py — render the upcoming steward daily sheets to one PDF and
# upload it off-site to Backblaze B2.
#
# The human-readable disaster-recovery fallback: a recent record of who is booked
# on which rink, openable and cleanly printable even if the live system is down.
# The office-PC Windows Task Scheduler job downloads the same PDF for the next few
# days so the club can still operate if the internet itself is down.
#
# Intended for a PythonAnywhere *scheduled task*, once per day, alongside the DB
# backup (run_backup.py). Example, daily at 03:30 UTC:
#   /home/<username>/.virtualenvs/rink-booking/bin/python /home/<username>/rink-booking/run_snapshot.py
#
# Skipped with a warning until the B2 credentials are set in secrets.toml, so it
# is harmless to schedule before B2 is wired up. Requires weasyprint (and its
# native libraries) to be installed in the virtualenv.

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import create_app
from app.snapshot import run_snapshot


def main():
    app = create_app()
    run_snapshot(app)


if __name__ == "__main__":
    main()
