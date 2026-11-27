# rink_booking.py — application entry point and custom CLI commands.
#
# Run with: flask --app rink_booking run
#
# Custom commands:
#   flask --app rink_booking apply-session-times YYYY-MM-DD
#       Insert a new SessionConfig record from club_settings.toml, effective
#       from the given date. The date must be after all existing slot dates.

import click
from datetime import date, timedelta

from app import create_app

app = create_app()


@app.cli.command("apply-session-times")
@click.argument("effective_date")
def apply_session_times(effective_date):
    """Apply new session times from club_settings.toml effective from EFFECTIVE_DATE.

    EFFECTIVE_DATE must be in YYYY-MM-DD format and must be later than both the
    most recent session config record and the latest slot date in the database.
    Existing bookings are unaffected — they remain under the old session times.
    """
    from sqlalchemy import func
    from app.models import db, SessionConfig, Slot

    try:
        new_date = date.fromisoformat(effective_date)
    except ValueError:
        raise click.ClickException(f"'{effective_date}' is not a valid date — use YYYY-MM-DD")

    cfg = app.config["APP_CONFIG"]
    times = cfg["SETTINGS"].get("session_times", {}).get("times", [])
    if not times:
        raise click.ClickException("[session_times] times not found in club_settings.toml")
    times_sorted = sorted(times)
    times_str = ",".join(str(t) for t in times_sorted)

    latest_cfg = SessionConfig.query.order_by(SessionConfig.effective_from_date.desc()).first()
    if latest_cfg and new_date <= latest_cfg.effective_from_date:
        raise click.ClickException(
            f"{new_date} must be after the most recent config record "
            f"({latest_cfg.effective_from_date})"
        )

    latest_slot_date = db.session.query(func.max(Slot.date)).filter(Slot.cancelled_at.is_(None)).scalar()
    if latest_slot_date and new_date <= latest_slot_date:
        earliest_safe = latest_slot_date + timedelta(days=1)
        raise click.ClickException(
            f"{new_date} is not after the latest slot date ({latest_slot_date}). "
            f"Earliest safe date: {earliest_safe}"
        )

    sc = SessionConfig(effective_from_date=new_date, session_times=times_str)
    db.session.add(sc)
    db.session.commit()

    def _fmt(t):
        h, m = divmod(int(t), 100)
        p = "am" if h < 12 else "pm"
        if h > 12:
            h -= 12
        if h == 0:
            h = 12
        return f"{h}:{m:02d}{p}"

    human = ", ".join(_fmt(t) for t in times_sorted)
    click.echo(f"Done. Session config effective {new_date}: {human}")
