# app/dev/__init__.py — development-only blueprint.
#
# This blueprint is registered ONLY when config/dev.toml is present.
# It is physically absent in production — the blueprint is never imported,
# never registered, and the routes do not exist.
#
# Provides instant login-as routes for development convenience:
#   /dev/                              — index listing all active members with login links
#   /dev/login-as/admin               — log in as the seeded admin account
#   /dev/login-as/steward             — log in as the seeded steward account
#   /dev/login-as/member/<person_id>  — log in as the member with that person_id

from flask import Blueprint

bp = Blueprint("dev", __name__, template_folder="templates")

from app.dev import routes  # noqa: E402, F401
