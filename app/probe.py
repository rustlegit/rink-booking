# app/probe.py — three deliberately boring endpoints used to locate slow requests.
#
# Why they exist: production shows requests taking 20–60s, but only on the grid
# endpoints — which are also the only endpoints anything polls, so they are the
# only ones with traffic in flight at an arbitrary moment. That makes "only the
# grid stalls" unsafe to believe: it may be exposure, not cause.
#
# These three are probed on an identical cadence from outside the club, so the
# exposure is matched and the endpoints differ in exactly one variable each:
#
#   /healthz          no database, no session, ~2 bytes   -> web tier / queueing
#   /healthz/db       one trivial query, ~60 bytes        -> storage (the db file)
#   /healthz/payload  no database, ~35 KB                 -> response transfer
#
# So: if /healthz stalls too, nothing about our query or our payload can be the
# cause. If only /healthz/db stalls, it is the database file. If only
# /healthz/payload stalls, it is the transfer of a large body to a slow client.
#
# All three are unauthenticated on purpose — a probe that needs a login session
# is a probe that stops working the day the session expires. None of them
# discloses anything: a fixed string, a duration in milliseconds, and filler.

import os
import sqlite3
import time
from pathlib import Path

from flask import Blueprint, current_app, jsonify

bp = Blueprint("probe", __name__)

# Built once at import so serving it costs no CPU and no allocation of note.
# 35 KB is the measured size of a busy day's /grid-data payload.
_FILLER_BYTES = 35000
_FILLER = "x" * _FILLER_BYTES


@bp.route("/healthz")
def healthz():
    """No database, no session, minimal body."""
    return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}


@bp.route("/healthz/db")
def healthz_db():
    """One trivial read, so the only added variable is touching the db file.

    Deliberately NOT the pooled SQLAlchemy session, and deliberately not
    SELECT 1. A pooled connection has already opened the file, and SELECT 1 is a
    constant expression that reads no pages — between them the endpoint would
    answer in microseconds without going near storage, and would sail straight
    through the stall it exists to detect.

    So: a fresh read-only connection every time, which opens the file, and a
    count over a small real table, which reads pages through it. On a network
    filesystem the open alone is a round trip to the file server, and a round
    trip that never comes back is the whole hypothesis.
    """
    uri = current_app.config["SQLALCHEMY_DATABASE_URI"]
    if not uri.startswith("sqlite:"):
        return jsonify(ok=False, error="not sqlite"), 501
    # sqlite:////abs/path -> /abs/path;  sqlite:///rel/path -> rel/path, which is
    # resolved against the project root rather than the worker's cwd.
    path = uri.split("sqlite:///", 1)[-1]
    if not path.startswith("/"):
        path = str(Path(__file__).resolve().parent.parent / path)
    if not os.path.exists(path):
        return jsonify(ok=False, error="database not found"), 500

    t0 = time.perf_counter()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        rows = conn.execute("SELECT count(*) FROM rinks").fetchone()[0]
    finally:
        conn.close()
    db_ms = (time.perf_counter() - t0) * 1000
    return jsonify(ok=True, db_ms=round(db_ms, 3), rinks=rows)


@bp.route("/healthz/payload")
def healthz_payload():
    """No database; a body the size of a real grid response."""
    return jsonify(ok=True, filler=_FILLER)
