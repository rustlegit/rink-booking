# app/maintenance.py — site-wide maintenance mode (update window).
#
# Purpose: let an admin take the site offline to members for the few minutes it
# takes to apply a database migration or a bulk data change, without anyone
# booking against a half-migrated schema. Code-only / dependency-only deploys do
# NOT need this — a plain Reload is graceful. See docs/maintenance.txt.
#
# Mechanism: a sentinel FILE at the project root. Its mere presence switches the
# site into maintenance mode. Toggle it from a console with no Reload needed
# (it is checked live on every request):
#
#     touch MAINTENANCE      # members see the friendly page; booking is blocked
#     rm    MAINTENANCE      # site live again
#
# While active:
#   - admin bypasses entirely (so they can deploy and verify behind the gate),
#   - the auth blueprint stays open (so an admin can still log in),
#   - static assets stay served (so the page can style itself),
#   - the grid poll endpoints answer with a small JSON {maintenance: true} flag
#     so an already-open member page shows a banner and resumes automatically,
#   - everyone else gets a friendly HTML page (HTTP 503 + Retry-After).
#
# The HTML page is rendered straight through Jinja (not flask.render_template)
# so it does NOT trigger the app's context processors — one of which queries the
# database. That keeps the maintenance page renderable even while a migration is
# rebuilding tables, which is exactly when it is needed.

from pathlib import Path

from flask import request, jsonify, current_app
from flask_login import current_user

# Sentinel file at the project root (one level above this app/ package).
MAINTENANCE_FILE = Path(__file__).resolve().parent.parent / "MAINTENANCE"

# Endpoints the grid polls every 30s — answered with a JSON flag, not the page.
# (Mirrors the same set used for activity tracking in the app factory.)
_POLL_ENDPOINTS = {"main.grid_data_endpoint", "main.kiosk_grid_data"}


def maintenance_active():
    """True when the sentinel file is present. Checked live on each request."""
    return MAINTENANCE_FILE.exists()


def init_maintenance(app):
    """Register the before_request gate. Call early in the app factory so it
    runs before other before_request hooks (the first hook to return a response
    short-circuits the rest)."""

    @app.before_request
    def _maintenance_gate():
        if not maintenance_active():
            return  # normal operation

        # Static assets: always allow (the maintenance page styles itself inline,
        # but other static may be referenced and there's no reason to block it).
        endpoint = request.endpoint or ""
        if endpoint == "static" or endpoint.endswith(".static"):
            return

        # Admin bypasses completely — deploy and smoke-test behind the gate.
        # Reading current_user can query members (a member's session or
        # remember cookie); mid-migration that may fail, and then the visitor
        # is simply not the admin and gets the page below.
        try:
            is_admin = current_user.is_authenticated and getattr(current_user, "is_admin", False)
        except Exception:
            is_admin = False
        if is_admin:
            return

        # Login and logout only, so the admin can sign in during a window. The
        # rest of /auth (activation, codes, passwords, PINs) writes to the
        # members and attempt tables and waits like everything else.
        if endpoint in ("auth.login", "auth.logout"):
            return

        # Diagnostic probes stay answerable — a maintenance window is exactly
        # when you want to know whether the server is responding (and the probe
        # timings across a window are worth having).
        if request.blueprint == "probe":
            return

        # Grid polls: hand back a flag so the open page shows a banner and
        # recovers on its own once maintenance is lifted (see grid.html).
        if endpoint in _POLL_ENDPOINTS:
            return jsonify({"maintenance": True}), 503

        # A booking action is a fetch() that reads JSON: answer in JSON, so the
        # page says why rather than "Network error".
        if request.is_json:
            return jsonify({"ok": False, "maintenance": True,
                            "error": "The booking system is down for a short update. "
                                     "Please try again in a few minutes."}), 503

        # Everyone else: the friendly page. Rendered via the Jinja environment
        # directly so the app's DB-touching context processors don't run — the
        # page must render even mid-migration.
        cfg = current_app.config["APP_CONFIG"]
        html = current_app.jinja_env.get_template("maintenance.html").render(
            club_name=cfg.get("CLUB_NAME", "the booking system"),
        )
        return html, 503, {"Retry-After": "300"}
