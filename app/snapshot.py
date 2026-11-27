# app/snapshot.py — off-site PDF snapshot of the steward daily sheets.
#
# Renders the next `pdf_snapshot_days_ahead` days of steward daily sheets into a
# single PDF and uploads it to Backblaze B2. This is the human-readable fallback:
# if the live system is unreachable, a steward can still open (and cleanly print)
# a recent record of who is booked on which rink.
#
# The same PDF is what the office-PC Windows Task Scheduler job downloads for the
# next few days, so the club can operate even if both the system AND B2 are
# unreachable (internet down).
#
# A second, one-day PDF (today only) is uploaded alongside it. That one is not a
# fallback: it is the steward's routine sheet, opened from a desktop shortcut on
# the office PC and printed without logging in.
#
# It reuses ONE source of truth for the sheet layout: build_daily_sheet_context()
# and the staff/daily_sheet.html template that the live /daily-sheet route uses,
# so the snapshot is always identical to the on-screen/printed sheet.
#
# Driven once a day by run_snapshot.py as a PythonAnywhere scheduled task,
# alongside the DB backup. Skipped with a warning if B2 is not configured.
#
# weasyprint is the one component with OS-level native dependencies (Pango etc.).
# It runs ONLY here — an offline scheduled task rendering our own template against
# our own data, never attacker-controlled input and never in the web request path.
# If a host cannot provide weasyprint, this feature degrades (logs and skips); the
# self-contained HTML it renders could be stored instead with a small change.

from datetime import datetime, timezone, timedelta

from app.backup import upload_to_b2, alert_if_near_miss, SNAPSHOT_PREFIX, BackupError
from app.email import send_email, alert_recipient

try:
    from weasyprint import HTML
    _WEASYPRINT_IMPORT_ERROR = None
except Exception as e:  # native libs missing, etc.
    HTML = None
    _WEASYPRINT_IMPORT_ERROR = e


def run_snapshot(app):
    """Render the upcoming daily sheets to one PDF and upload it to B2.

    Daily scheduled-task entry point. Skips (with a warning) when B2 is not
    configured or weasyprint is unavailable. On failure, emails the admin and
    re-raises so the scheduled-task log shows the traceback.
    """
    with app.app_context():
        cfg     = app.config["APP_CONFIG"]
        key_id  = cfg.get("B2_KEY_ID", "")
        app_key = cfg.get("B2_APPLICATION_KEY", "")
        bucket  = cfg.get("B2_BUCKET_NAME", "")

        if not (key_id and app_key and bucket):
            if cfg.get("ENVIRONMENT", "") == "production":
                e = BackupError("PDF snapshot: B2_KEY_ID, B2_APPLICATION_KEY or "
                                "B2_BUCKET_NAME is blank in secrets.toml")
                _send_failure_alert(app, e)
                raise e
            app.logger.warning(
                "PDF snapshot skipped: B2 not configured (B2_* blank in secrets.toml)."
            )
            return

        try:
            # Both go through the handler below, so they alert and the task
            # fails, as every other failure here does.
            if HTML is None:
                raise BackupError(
                    f"weasyprint unavailable ({_WEASYPRINT_IMPORT_ERROR}). "
                    "Install weasyprint and its native libraries on this host.")
            pdf_bytes, day_count, first_day = build_snapshot_pdf(app)
            if not pdf_bytes:
                raise BackupError("no days with session config to render — nothing uploaded")
            stamp     = first_day.strftime("%Y%m%d")
            file_name = f"{SNAPSHOT_PREFIX}daily-sheets-{stamp}.pdf"
            retries   = upload_to_b2(app, file_name, pdf_bytes, content_type="application/pdf")
            app.logger.info(
                f"PDF snapshot uploaded to B2: {file_name} "
                f"({day_count} day(s), {len(pdf_bytes)} bytes)"
            )
            alert_if_near_miss(app, "daily-sheet PDF snapshot", file_name, retries)

            # A second PDF containing today alone, under its own name. The office
            # PC downloads it beside the 14-day file, and a desktop shortcut opens
            # it — so a steward can print the day's sheet without logging in and
            # without the PIN elevation the live /daily-sheet route requires.
            #
            # Deliberately a separate render rather than the first page or two of
            # the 14-day PDF: days with no session config are skipped entirely, so
            # a fixed page range is not reliably today, and a day is not reliably
            # one page.
            #
            # It needs no "generated at" stamp. The sheet's heading is the date it
            # covers, so a one-day sheet that is stale announces itself by showing
            # yesterday's date at the top. Bookings made after this runs are
            # expected to be missing: stewards check the kiosk within the hour
            # before each session and write in any late ones by hand, which is what
            # the one-hour booking cutoff exists to make possible.
            #
            # Uploaded second on purpose. The 14-day snapshot is the recovery
            # artefact and the one-day sheet is a convenience, so if B2 is unwell
            # and only one upload survives, it should be the one the club falls
            # back on when everything else is down.
            today_bytes, _, _ = build_snapshot_pdf(app, days_ahead=1)
            if not today_bytes:
                app.logger.warning(
                    "Today-sheet PDF: today has no session config — nothing uploaded."
                )
            else:
                today_name = f"{SNAPSHOT_PREFIX}today-sheet-{stamp}.pdf"
                retries = upload_to_b2(app, today_name, today_bytes,
                                       content_type="application/pdf")
                app.logger.info(
                    f"Today-sheet PDF uploaded to B2: {today_name} "
                    f"({len(today_bytes)} bytes)"
                )
                alert_if_near_miss(app, "today-sheet PDF", today_name, retries)
        except Exception as e:
            app.logger.error(f"PDF snapshot FAILED: {e}")
            _send_failure_alert(app, e)
            raise


def build_snapshot_pdf(app, days_ahead=None):
    """Render the next `days_ahead` daily sheets into one PDF (bytes).

    Returns (pdf_bytes, day_count, first_day). Days with no session config are
    skipped. Returns (b"", 0, first_day) if no day has any sessions. Requires an
    app context. Importable for generating a sample without touching B2.
    """
    from app.utils import get_today
    from app.staff.routes import build_daily_sheet_context

    cfg = app.config["APP_CONFIG"]
    if days_ahead is None:
        days_ahead = cfg["SETTINGS"].get("backup", {}).get("pdf_snapshot_days_ahead", 14)

    first_day = get_today()

    # Render straight through Jinja rather than flask.render_template: this runs
    # headless (no request/session), and the template is self-contained and uses
    # only the context we pass, so it needs none of Flask's request-scoped
    # context processors (which would fail outside a request).
    template = app.jinja_env.get_template("staff/daily_sheet.html")

    documents = []
    rendered_days = 0
    for offset in range(days_ahead):
        day = first_day + timedelta(days=offset)
        ctx = build_daily_sheet_context(day)
        if not ctx["session_times_list"]:
            continue  # no session config for this date — a blank sheet is not worth a page
        html = template.render(**ctx)
        # The template is fully self-contained (inline CSS, no external assets),
        # so no base_url is needed to resolve resources.
        documents.append(HTML(string=html).render())
        rendered_days += 1

    if not documents:
        return b"", 0, first_day

    # Merge every day's page(s) into a single PDF (weasyprint's documented
    # multi-document merge: collect pages, write from a copy of the first doc).
    all_pages = [page for doc in documents for page in doc.pages]
    pdf_bytes = documents[0].copy(all_pages).write_pdf()
    return pdf_bytes, rendered_days, first_day


def _send_failure_alert(app, error):
    """Email the admin that the PDF snapshot failed. Never raises."""
    try:
        cfg   = app.config["APP_CONFIG"]
        admin = alert_recipient(cfg)
        club  = cfg.get("CLUB_NAME", "the booking system")
        when  = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        subject = f"[{cfg.get('CLUB_SHORT_NAME', 'Rink Booking')}] Daily-sheet PDF snapshot FAILED"
        body = (
            f"The scheduled daily-sheet PDF snapshot for {club} failed at {when}.\n\n"
            f"Error: {error}\n\n"
            "No snapshot was uploaded to Backblaze B2 on this run. The database backup\n"
            "is a separate task and is unaffected. Please check the scheduled-task log\n"
            "on PythonAnywhere. The next scheduled run will try again automatically.\n"
        )
        send_email(admin, subject, body)
    except Exception as e:  # alerting must never mask the original failure
        try:
            app.logger.error(f"Snapshot failure-alert email could not be sent: {e}")
        except Exception:
            pass
