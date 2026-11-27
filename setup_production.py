#!/usr/bin/env python3
# setup_production.py — one-time production setup script.
#
# Run once after deployment to initialise the database with data that
# cannot be loaded via the admin UI and does not change after go-live.
#
# Safe to re-run: each step checks for existing data and skips if already done.
# Does NOT clear existing data — unlike seed_dev.py, this is safe on a live database.
#
# Usage (from repo root with venv active):
#   python setup_production.py

import csv
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import create_app
from app.competition_types import load_competition_csv
from app.models import db, CompetitionType, Rink, SessionConfig


def setup_rinks(num_rinks):
    existing = Rink.query.count()
    if existing > 0:
        print(f"Rinks already set up ({existing} rinks in database) — skipping.")
        return

    rinks = [Rink(number=n, active=True) for n in range(1, num_rinks + 1)]
    db.session.add_all(rinks)
    db.session.commit()
    print(f"Created {num_rinks} rinks (numbered 1–{num_rinks}).")


def setup_competition_types():
    existing = CompetitionType.query.count()
    if existing > 0:
        print(f"Competition types already set up ({existing} rows) — skipping.")
        return

    now = datetime.now(timezone.utc)
    rows = load_competition_csv()
    types = [
        CompetitionType(
            category=r["category"], format=r["format"], team_size=r["team_size"],
            sessions_required=r["sessions_required"], note=r["note"],
            created_at=now, active=True,
        )
        for r in rows
    ]
    db.session.add_all(types)
    db.session.commit()
    print(f"Created {len(types)} competition types from config/competition_types.csv.")


def setup_session_config(cfg):
    existing = SessionConfig.query.count()
    if existing > 0:
        print(f"Session config already set up ({existing} record(s)) — skipping.")
        return

    from app.utils import get_today
    from datetime import date as _date
    st = cfg["SETTINGS"]["session_times"]
    times = st["times"]
    times_str = ",".join(str(t) for t in sorted(times))

    # Effective-from date for the initial session config. Defaults to today, but an
    # explicit `effective_from` in [session_times] lets a fresh install accept batch
    # data dated earlier than the deploy day (e.g. the start of the indoor season).
    raw = st.get("effective_from")
    if raw:
        effective = raw if isinstance(raw, _date) else _date.fromisoformat(str(raw))
    else:
        effective = get_today()

    sc = SessionConfig(effective_from_date=effective, session_times=times_str)
    db.session.add(sc)
    db.session.commit()
    print(f"Created session config effective {effective}: {times_str}")


def main():
    app = create_app()
    with app.app_context():
        cfg = app.config["APP_CONFIG"]

        print("Running production setup...")
        setup_rinks(cfg["NUM_RINKS"])
        setup_competition_types()
        setup_session_config(cfg)
        print("Setup complete.")


if __name__ == "__main__":
    main()
