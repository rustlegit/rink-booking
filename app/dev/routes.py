# app/dev/routes.py — development backdoor login routes.
#
# Only registered when config/dev.toml is present (see app/__init__.py).
# Never imported or reachable in production.

from flask import render_template, redirect, url_for, flash, current_app, jsonify

from app.dev import bp
from app.models import Member, Steward, AdminUser


def _do_login(user):
    # The real /auth/login helper, so a dev login sets and clears exactly what a
    # password login does (steward elevation, kiosk member, admin lock and mark).
    from app.auth.routes import _do_login as _password_login
    _password_login(user)


@bp.route("/")
def index():
    """Show available backdoor login links."""
    members = Member.query.filter_by(active=True).order_by(Member.person_id).all()
    return render_template("dev/index.html", members=members)


@bp.route("/login-as/admin")
def login_as_admin():
    cfg = current_app.config["APP_CONFIG"]
    _do_login(AdminUser(cfg["ADMIN_NAME"], cfg["ADMIN_EMAIL"]))
    return redirect(url_for("staff.index"))


@bp.route("/login-as/steward")
def login_as_steward():
    """Log in as the member who holds steward status (for testing the PIN chip flow)."""
    steward = Steward.query.filter_by(active=True).first()
    if steward is None or steward.member is None:
        flash("No steward member found. Have you run seed_dev.py?", "danger")
        return redirect(url_for("dev.index"))
    _do_login(steward.member)
    return redirect(url_for("main.index"))


@bp.route("/login-as/member/<person_id>")
def login_as_member(person_id):
    member = Member.query.filter_by(person_id=person_id).first()
    if member is None:
        flash(f"No member with person_id '{person_id}' found.", "danger")
        return redirect(url_for("dev.index"))
    _do_login(member)
    return redirect(url_for("main.index"))


@bp.route("/run-tasks")
def run_tasks():
    """Manually trigger all background tasks. Useful for testing with fake_today."""
    from app.tasks import _run_provisional_expiry
    app = current_app._get_current_object()
    _run_provisional_expiry(app)
    return jsonify({"ok": True, "message": "Tasks run — check terminal for email output"})
