#!/usr/bin/env python3
# run_daily_tasks.py — run the daily background jobs once, then exit.
#
# Runs the provisional-expiry and late-finish auto-decision jobs a single time.
#
# Intended for a PythonAnywhere *scheduled task* (once per day). In production
# the web app does NOT run these jobs in-process: it runs under several web
# workers, and each would otherwise fire the jobs and duplicate participant
# emails. This script is the single, reliable place they run.
#
# Schedule it (PythonAnywhere → Tasks → scheduled task), daily at 05:01 UTC:
#   /home/<username>/.virtualenvs/rink-booking/bin/python /home/<username>/rink-booking/run_daily_tasks.py
#
# The jobs are idempotent and safe to re-run.

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import create_app
from app.tasks import run_daily_tasks


def main():
    app = create_app()
    run_daily_tasks(app)


if __name__ == "__main__":
    main()
