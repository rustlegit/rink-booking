# app/__init__.py — application factory.
#
# Creates and configures the Flask application. Called once at startup.
# All extensions are initialised here and all blueprints are registered here.
#
# The dev backdoor routes (/dev/login-as/<role>) are registered only when
# config/dev.toml is present. They are physically absent in production.

import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask
from flask_login import LoginManager, current_user
from flask_migrate import Migrate

from config import load_config
from app.logfiles import DatedFileHandler
from app.models import db, Member, AdminUser

login_manager = LoginManager()
migrate = Migrate()


def create_app():
    app = Flask(__name__)

    # --- Load and validate all config ---
    cfg = load_config()
    app.config["SECRET_KEY"]  = cfg["SECRET_KEY"]
    app.config["SQLALCHEMY_DATABASE_URI"] = cfg["DATABASE_URL"]
    app.config["APP_CONFIG"]  = cfg  # Full config dict available via current_app.config["APP_CONFIG"]

    # Cookie must outlive the admin JS auto-lock; otherwise an idle admin who
    # is moving the mouse (resetting the JS timer but not pinging the server)
    # has their cookie expire silently. Per-role idle cutoffs are still
    # enforced: members by the server-side last_activity check below, admin
    # by the JS auto-lock that redirects to /staff/lock.
    session_cfg    = cfg["SETTINGS"].get("session", {})
    member_timeout = session_cfg.get("member_session_timeout_minutes", 60)
    admin_timeout  = session_cfg.get("admin_inactivity_minutes",       15)
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=max(member_timeout, admin_timeout))
    # Grid poll responses must not overwrite the session cookie — if a poll
    # response arrives after a keepalive, it would clobber the updated
    # last_activity with a stale copy. Only send the cookie when data changed.
    app.config["SESSION_REFRESH_EACH_REQUEST"] = False
    # --- Cookie transport: one decision, every cookie ---
    # Flask and Flask-Login both default their Secure flag to False, so without
    # this the login cookies are offered on plain http as well — and each of them
    # is the whole credential for a member, a steward or the admin. Deliberately
    # not keyed on request.is_secure: there is no ProxyFix in the tree, so that
    # value reflects what the WSGI layer was told rather than what the browser did,
    # and guessing wrong drops the flag silently.
    #
    # INSECURE_COOKIES (secrets.toml, default false) is the single source for all
    # three cookie sites — this one, the remember-me cookie below, and the kiosk
    # bearer token in app/main/routes.py. It was previously two separate tests of
    # "is config/dev.toml present", written differently in each place; they agreed
    # only by luck, and either could have been edited into dropping Secure in
    # production. The kiosk token had also drifted onto a third spelling of the
    # same idea ("dev" not in current_app.blueprints).
    secure_cookies = not cfg["INSECURE_COOKIES"]
    app.config["SESSION_COOKIE_SECURE"] = secure_cookies
    # SameSite=Lax is this site's only defence against a cross-site POST: there is
    # no CSRF token. All three cookies carry it. Lax still sends the cookie on a
    # top-level GET, so a link in an email arrives logged in.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    # Flask-Login's remember-me cookie is NOT covered by SESSION_COOKIE_SECURE.
    # It is a standing credential with a one-year default life, set whenever a
    # member ticks "Keep me logged in" on the login form, and it had never been
    # given the flag at all.
    app.config["REMEMBER_COOKIE_SECURE"]   = secure_cookies
    app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"   # as the kiosk token already sets

    # --- Configure the file log ---
    # One file per day, named for the date, appended to and never renamed —
    # see app/logfiles.py for why rotation by rename cannot work here. Old
    # files are deleted by the daily task, not by this handler.
    log_dir = Path(__file__).parent.parent / "logs"
    log_dir.mkdir(exist_ok=True)
    file_handler = DatedFileHandler(log_dir)
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    app.logger.addHandler(file_handler)
    app.logger.setLevel(logging.INFO)
    # Don't propagate to the root logger: app.logger already has its own handlers
    # (this file handler + Flask's default stderr handler). Propagation would make
    # the root logger emit a second, bare-format copy of every line — which on
    # PythonAnywhere shows up as duplicated entries in the error log.
    app.logger.propagate = False

    # --- Initialise extensions ---
    db.init_app(app)
    migrate.init_app(app, db)

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please log in to access this page."
    login_manager.login_message_category = "info"
    from app.models import GuestUser
    login_manager.anonymous_user = GuestUser

    # --- Maintenance mode gate (registered early so it runs before other ---
    # before_request hooks; the first hook to return a response wins).
    from app.maintenance import init_maintenance
    init_maintenance(app)

    # --- Jinja filters ---
    def _session_time_filter(t):
        """Format a numeric session time integer (e.g. 1400) as '2:00pm'."""
        t = int(t)
        h, m = divmod(t, 100)
        period = "am" if h < 12 else "pm"
        if h > 12:
            h -= 12
        if h == 0:
            h = 12
        return f"{h}:{m:02d}{period}"

    app.jinja_env.filters["session_time"] = _session_time_filter

    def _local_time_filter(dt, fmt="%d %b %H:%M:%S"):
        """Format a stored (naive UTC) datetime in the club's local timezone."""
        from app.utils import to_local
        local = to_local(dt)
        return local.strftime(fmt) if local else ""

    app.jinja_env.filters["local_time"] = _local_time_filter

    # --- Template context: club name ---
    @app.context_processor
    def inject_club_config():
        cfg_app = app.config["APP_CONFIG"]
        hdr = cfg_app["SETTINGS"].get("header", {})
        line1 = hdr.get("club_name_line1", "")
        line2 = hdr.get("club_name_line2", "")
        return {
            "club_name":                cfg_app["CLUB_NAME"],
            "club_short_name":          cfg_app["CLUB_SHORT_NAME"],
            "booking_url":              cfg_app["BOOKING_URL"],
            "club_name_line1":          line1,
            "club_name_line2":          line2,
            "demo_mode":                cfg_app["DEMO_MODE"],
            "club_colour_primary":        hdr.get("colour_primary",        "#42aeed"),
            "club_colour_accent":         hdr.get("colour_accent",         "#0389cf"),
            "club_colour_steward_header": hdr.get("colour_steward_header", "#5a9a6e"),
            "club_colour_admin_header":   hdr.get("colour_admin_header",   "#cc6699"),
            "rollup_close_allowed":     cfg_app["SETTINGS"].get("rollup",      {}).get("rollup_close_allowed",  True),
            "rollup_budget_baseline":   cfg_app["SETTINGS"]["rollup"]["reduction_baseline"],
            "late_finish_allowed":      cfg_app["SETTINGS"].get("late_finish", {}).get("late_finish_allowed",  True),
            "admin_inactivity_ms":         cfg_app["SETTINGS"].get("session", {}).get("admin_inactivity_minutes",    15) * 60000,
            "member_inactivity_ms":        cfg_app["SETTINGS"].get("session", {}).get("member_inactivity_minutes",   15) * 60000,
            "member_session_timeout_ms":   cfg_app["SETTINGS"].get("session", {}).get("member_session_timeout_minutes", 30) * 60000,
        }

    # --- Template context: effective staff role (accounts for steward PIN elevation) ---
    @app.context_processor
    def inject_effective_role():
        from app.utils import steward_elevation_remaining_ms
        elevated = steward_elevation_remaining_ms() > 0
        return {
            "effective_is_admin": current_user.is_authenticated and current_user.is_admin,
            "effective_is_staff": (current_user.is_authenticated and current_user.is_staff) or elevated,
        }

    # --- Request timing: split "our code was slow" from "everything else" ---
    # PythonAnywhere's access log records one number per request (response-time),
    # measured at their front end. That number covers queueing for a worker, the
    # view itself, and writing the body back to the client — so a 40s entry says
    # nothing about which of the three was slow.
    #
    # X-App-Ms is the view's own duration. after_request runs once the view has
    # returned its body and BEFORE the body is written to the client, so it
    # excludes both queueing and transfer. Compare the two:
    #
    #   nginx 40s, X-App-Ms 20      -> the time was outside our code
    #   nginx 40s, X-App-Ms 39000   -> the time was inside our code
    #
    # Slow requests are also written to the app log, because a response header
    # only helps for a request someone is watching. The threshold keeps that to
    # an anomaly-only write: logs/ is on the same network filesystem as the
    # database, and a log line on every request would add the very kind of I/O
    # we are trying to measure.
    slow_log_s = cfg["SETTINGS"].get("diagnostics", {}).get("slow_request_log_seconds", 2.0)

    @app.before_request
    def _start_request_timer():
        from flask import g
        g._t_start = time.perf_counter()
        g._t_wall  = time.time()

    @app.after_request
    def _record_request_duration(response):
        from flask import g, request
        t_start = getattr(g, "_t_start", None)
        if t_start is None:
            return response
        elapsed = time.perf_counter() - t_start
        response.headers["X-App-Ms"] = f"{elapsed * 1000:.1f}"
        if elapsed >= slow_log_s:
            started = datetime.fromtimestamp(g._t_wall, timezone.utc).isoformat(timespec="milliseconds")
            app.logger.warning(
                "SLOW %s %s app_ms=%.0f started=%s status=%s",
                request.method, request.full_path, elapsed * 1000, started, response.status_code,
            )
        return response

    # --- Posts from another site (config [auth] foreign_origin_posts) ---
    origin_mode = cfg["SETTINGS"].get("auth", {}).get("foreign_origin_posts", "log")

    @app.before_request
    def _check_post_origin():
        from flask import request, abort
        from urllib.parse import urlsplit
        if request.method in ("GET", "HEAD", "OPTIONS") or origin_mode not in ("log", "refuse"):
            return
        source = request.headers.get("Origin") or request.headers.get("Referer")
        if not source:
            return
        host = urlsplit(source).netloc if source != "null" else "null"
        if host.lower() == request.host.lower():
            return
        app.logger.warning("FOREIGN-ORIGIN %s %s from=%s mode=%s",
                           request.method, request.path, source[:200], origin_mode)
        if origin_mode == "refuse":
            abort(403)

    # --- Prevent browser caching of authenticated pages, and of /auth ---
    # Without this, pressing Back after logout shows the cached authenticated page.
    #
    # The authenticated test alone left the /auth pages cacheable, because the
    # member setting a password is not logged in yet. Those pages are the ones
    # that must not linger: set-password and forced-reset each carry a signed
    # ticket in a hidden field and a password box, so a cached copy is a live
    # form that Back can resurrect after the member has walked away from a
    # shared browser -- the kiosk, the office PC, a household tablet.
    # Written against the blueprint rather than the three endpoint names so a
    # page added beside them later inherits it instead of being forgotten.
    @app.after_request
    def set_cache_headers(response):
        from flask import request
        if current_user.is_authenticated or request.blueprint == "auth":
            response.headers["Cache-Control"] = "no-store"
        return response

    # --- Security headers ---
    # SAMEORIGIN, not DENY: the grid prints the daily sheet through a hidden
    # iframe of this site. None of these stops the club website loading
    # /calendar.js. HSTS only where the cookies are Secure (not plain-http dev),
    # and without includeSubDomains, which would reach the club's other hosts.
    @app.after_request
    def set_security_headers(response):
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if secure_cookies:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    # --- Admin screen lock ---
    # While the admin's session is locked, every page and action waits behind
    # /staff/locked — the grid and the booking actions as well as the staff
    # panel. Only the lock page, the unlock, logout and static files pass.
    _LOCK_OPEN_ENDPOINTS = {"staff.locked", "staff.unlock", "staff.lock", "auth.logout", "static"}

    @app.before_request
    def hold_locked_admin():
        from flask import session, request, redirect, url_for, jsonify
        if not session.get("admin_locked") or not getattr(current_user, "is_admin", False):
            return
        if request.endpoint in _LOCK_OPEN_ENDPOINTS:
            return
        if request.is_json:
            return jsonify({"ok": False, "error": "The admin login is locked — unlock it to continue."}), 401
        return redirect(url_for("staff.locked"))

    # --- Member inactivity enforcement ---
    # The grid poll keeps the Flask session cookie alive, so we track last_activity
    # ourselves and only update it for real user requests (not polls).
    _POLL_ENDPOINTS = {"main.grid_data_endpoint", "main.kiosk_grid_data"}

    @app.before_request
    def check_member_activity():
        import time
        from flask import session, request, redirect, url_for, jsonify
        from flask_login import logout_user
        from app.models import Member
        from app.utils import SESSION_KIOSK_MEMBER_ID

        if not current_user.is_authenticated:
            return

        now = time.time()

        # Staff: bump last_activity on every request (including polls) so the
        # Flask session cookie is re-issued and stays alive. SESSION_REFRESH_EACH_REQUEST
        # is False, so the cookie is only refreshed when session data changes.
        if current_user.is_staff:
            session["last_activity"] = now
            return

        if not isinstance(current_user._get_current_object(), Member):
            return
        if session.get(SESSION_KIOSK_MEMBER_ID):
            return

        timeout_s = (
            app.config["APP_CONFIG"]["SETTINGS"]
            .get("session", {})
            .get("member_session_timeout_minutes", 30)
        ) * 60
        last = session.get("last_activity")

        if last is not None and (now - last) >= timeout_s:
            from app.utils import clear_steward_elevation
            session.pop("last_activity", None)
            # As /auth/logout does: an ended login keeps no steward elevation.
            clear_steward_elevation()
            logout_user()
            if request.is_json:
                return jsonify(ok=False, error="Session expired"), 401
            return redirect(url_for("auth.login"))

        if request.endpoint not in _POLL_ENDPOINTS:
            session["last_activity"] = now

    # --- SQLite foreign key enforcement ---
    # SQLite does not enforce foreign keys by default. This event listener
    # runs PRAGMA foreign_keys = ON for every new connection.
    # Has no effect on PostgreSQL (which enforces FKs natively).
    import sqlalchemy as sa
    from sqlalchemy import event
    from sqlalchemy.engine import Engine
    import sqlite3

    @event.listens_for(Engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        if isinstance(dbapi_connection, sqlite3.Connection):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    # --- Late finish notices to the chief steward ---
    # Session events, so every path that starts or ends an evening's late finish
    # is covered without calling anything itself. See app/booking/late_finish.py.
    from app.booking.late_finish import register_late_finish_notices
    register_late_finish_notices()

    # --- App-wide error handler: JSON for JSON requests ---
    # Every booking action is a fetch() that does r.json() on the response. An
    # unhandled exception returning Flask's HTML 500 page makes that parse fail,
    # so the member sees the misleading "Network error — please try again" for
    # what was really a server fault. This handler returns a JSON error body when
    # the request wanted JSON (and rolls back any half-open transaction so the
    # worker isn't left with a poisoned session); HTML requests get a plain 500,
    # and HTTPExceptions (404/401/redirects) pass through untouched. In debug the
    # interactive debugger still wins — exceptions propagate before reaching here.
    from werkzeug.exceptions import HTTPException

    @app.errorhandler(Exception)
    def handle_uncaught_exception(e):
        if isinstance(e, HTTPException):
            return e
        db.session.rollback()
        app.logger.exception("Unhandled exception")
        from flask import request, jsonify
        if request.is_json or request.path.startswith("/booking"):
            return jsonify(ok=False, error="Something went wrong — please try again."), 500
        return ("Something went wrong — please try again.", 500)

    # --- Register blueprints ---
    from app.main import bp as main_bp
    app.register_blueprint(main_bp)

    from app.auth import bp as auth_bp
    app.register_blueprint(auth_bp, url_prefix="/auth")

    from app.staff import bp as staff_bp
    app.register_blueprint(staff_bp, url_prefix="/staff")

    from app.booking import bp as booking_bp
    app.register_blueprint(booking_bp, url_prefix="/booking")

    from app.probe import bp as probe_bp
    app.register_blueprint(probe_bp)

    # --- Dev backdoor (only when config/dev.toml is present) ---
    _dev_path = Path(__file__).parent.parent / "config" / "dev.toml"
    if _dev_path.exists():
        from app.dev import bp as dev_bp
        app.register_blueprint(dev_bp, url_prefix="/dev")

    # --- Background tasks ---
    # The daily jobs run in-process (a daemon thread) only in development.
    # In production they are driven by run_daily_tasks.py as a scheduled task,
    # so the multiple web workers don't each fire them and duplicate emails.
    #
    # Started on the FIRST REQUEST rather than here, so that a Flask CLI command
    # never fires them. `flask --app rink_booking db upgrade` used to run the
    # daily jobs against the schema as it stood mid-upgrade: exercising the
    # break-glass runbook's "bring an old backup forward" step returned a wall of
    # traceback (no such table: kiosk_pin_attempt) for a migration that had in
    # fact succeeded, which is exactly the way to make an operator abandon a
    # recovery that was working. It also meant `flask shell` could cancel
    # provisional bookings. Production is unaffected either way — it has no
    # dev.toml, so this thread never existed there.
    if _dev_path.exists():
        import threading as _threading
        _tasks_lock    = _threading.Lock()
        _tasks_started = []

        @app.before_request
        def _start_dev_background_tasks():
            if _tasks_started:
                return
            with _tasks_lock:
                if not _tasks_started:
                    _tasks_started.append(True)
                    from app.tasks import start_background_tasks
                    start_background_tasks(app)

    app.logger.info("Application started")
    return app


@login_manager.user_loader
def load_user(user_id):
    """Flask-Login callback — load a user by the ID stored in the session.

    IDs are prefixed by type:
      "admin"             — the single admin account (credentials in secrets.toml)
      "person:<person_id>" — an active club member (see Member.get_id)

    The old "member:<row id>" form is no longer answered, so a session or
    remember-me cookie issued before the change resolves to nobody and that
    member logs in again once. A deactivated member resolves to nobody too.
    """
    from flask import current_app, session
    if user_id == "admin":
        # Only in a session the password login marked: a remember-me cookie
        # (one issued before the admin stopped being remembered) restores
        # nobody, so the admin logs in with the password again.
        if not session.get("admin_password_login"):
            return None
        cfg = current_app.config["APP_CONFIG"]
        return AdminUser(cfg["ADMIN_NAME"], cfg["ADMIN_EMAIL"])
    kind, _, person_id = user_id.partition(":")
    if kind == "person" and person_id:
        return Member.query.filter_by(person_id=person_id, active=True).first()
    return None
