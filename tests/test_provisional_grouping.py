#!/usr/bin/env python3
"""Provisional-grouping regression checks (D10 and D11).

Run it directly, from the project root, with the virtualenv active:

    python tests/test_provisional_grouping.py

There is no pytest in this project, so this is a script rather than a test case.
It drives the real /booking/edit endpoint through the dev login backdoor and the
real _run_provisional_expiry(), because both bugs were about what the code left
behind in the database rather than about any single function's return value.

What it guards, both of which failed silently and neither of which any other
check would notice coming back:

  D10  Editing a lone booking to provisional left it in no group. The group is
       where the confirmation deadline lives and both warning emails iterate
       SlotGroup, so it got no reminder and no pre-cancel warning and was then
       auto-cancelled two days out. Two real bookings on production were found
       in exactly this state, due to vanish on the mornings of 6 and 10 Aug 2026.

  D11  Regrouping a staff proxy booking recomputed expires_at and so ended an
       exemption it was supposed to keep, after which it was auto-cancelled like
       any other booking.

IT WRITES TO THE DATABASE, then puts it back. The backup and restore are its
own, and it refuses to start unless config/dev.toml is present -- that file's
absence is what marks production throughout this project, and the dev login
backdoor this script needs does not exist without it.
"""
import atexit
import filecmp
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if not (ROOT / "config" / "dev.toml").exists():
    sys.exit("Refusing to run: config/dev.toml is absent, so this is not a development\n"
             "environment. This script creates and cancels bookings.")


from app import create_app
from app.models import db, Member, Slot, SlotGroup, Rink, CompetitionType
from app.utils import get_today
import app.tasks as tasks
import app.email as email_mod

app = create_app()
FAILS = []
SESSIONS = [930, 1130, 1400, 1600, 1815]


def database_file():
    """The SQLite file behind this app, or exit if it is not a plain local file."""
    uri = app.config["SQLALCHEMY_DATABASE_URI"]
    if not uri.startswith("sqlite:///"):
        sys.exit(f"Refusing to run: expected a SQLite file, got {uri!r}")
    return Path(uri.replace("sqlite:///", "", 1))


DB      = database_file()
BACKUP  = Path(tempfile.gettempdir()) / f"{DB.name}.regression-backup"
shutil.copy2(DB, BACKUP)
print(f"backed up {DB} -> {BACKUP}")


def restore():
    """Put the database back exactly as found, and say so either way.

    Runs whether the checks passed, failed or threw. The comparison matters:
    "restored" without verifying it is the same claim the old cancel-regardless
    code was making about doing no harm.
    """
    shutil.copy2(BACKUP, DB)
    if filecmp.cmp(BACKUP, DB, shallow=False):
        print(f"database restored from {BACKUP}, byte-identical")
        BACKUP.unlink()
    else:
        print(f"*** RESTORE DID NOT MATCH. The backup is still at {BACKUP} — "
              f"copy it over {DB} by hand.")


atexit.register(restore)


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else '*** FAIL'}  {name}")
    if not ok:
        print(f"          expected {want!r}\n          got      {got!r}")
        FAILS.append(name)


def free_rink(date, session_time):
    """A rink not taken for that date+session, or None — slots are UNIQUE on the three."""
    used = {s.rink_id for s in Slot.query.filter_by(date=date, session_time=session_time).all()}
    for r in Rink.query.order_by(Rink.id).all():
        if r.id not in used:
            return r.id
    return None


def free_place(date):
    """(date, session) with a spare rink on that date."""
    for st in SESSIONS:
        if free_rink(date, st):
            return date, st
    raise RuntimeError(f"every rink is booked on {date}")


def free_place_within_two_days(today):
    """Somewhere the auto-cancel query will look: Slot.date < today + 2 days."""
    for d in (today + timedelta(days=1), today):
        for st in SESSIONS:
            if free_rink(d, st):
                return d, st
    raise RuntimeError("no free rink inside the auto-cancel window")


def unused_competitions(member, today, n):
    """Competitions this member has no future booking in.

    existing_same_comp pulls in every future booking for the same category and
    format, and the route then requires they all have the same number of
    sessions — so one seeded double-session booking rejects the edit before it
    reaches the grouping code under test.
    """
    taken = {(s.competition_category, s.competition_format)
             for s in Slot.query.filter(Slot.member_id == member.id,
                                        Slot.date >= today,
                                        Slot.cancelled_at.is_(None)).all()}
    out = [(c.category, c.format) for c in CompetitionType.query.all()
           if (c.category, c.format) not in taken]
    if len(out) < n:
        raise RuntimeError(f"only {len(out)} unused competitions, need {n}")
    return out[:n]


def make_slot(member, date, session_time, status="confirmed",
              group=None, cat="Club Mens", fmt="Singles"):
    """Build a slot the way the app does — the booking-type snapshot columns are
    NOT NULL, and copying them onto the row is the snapshot principle itself."""
    from app.booking.routes import _snapshot_bt
    from flask import current_app
    bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"]["competition"]
    rink = free_rink(date, session_time)
    assert rink, f"no free rink on {date} {session_time}"
    s = Slot(
        date=date, session_time=session_time, rink_id=rink,
        member_id=member.id, status=status,
        competition_category=cat, competition_format=fmt,
        slot_group_id=group.id if group else None,
        is_double_session=False,
        created_by_role="member",
        created_at=datetime.now(timezone.utc),
        **_snapshot_bt(bt_cfg),
    )
    db.session.add(s)
    db.session.commit()
    return s


def edit_to_provisional(client, slot, cat, fmt):
    resp = client.post("/booking/edit", json={
        "slot_id": slot.id,
        "date": slot.date.isoformat(),
        "competition_category": cat,
        "competition_format": fmt,
        "partner_ids": [],
        "provisional_choice": "provisional",
        "double_session": False,
    }).get_json()
    if not resp.get("ok"):
        print(f"        route said: {resp}")
    return resp


with app.app_context():
    member = Member.query.filter_by(person_id="M001").first()
    today  = get_today()
    client = app.test_client()
    client.get(f"/dev/login-as/member/{member.person_id}")
    (c1, f1), (c2, f2), (c3, f3) = unused_competitions(member, today, 3)
    print(f"using competitions: {c1}/{f1} · {c2}/{f2} · {c3}/{f3}")

    print("\n== D10: editing a LONE booking to provisional ==")
    d, st = free_place(today + timedelta(days=30))
    s = make_slot(member, d, st, cat=c1, fmt=f1)
    check("precondition: no group", s.slot_group_id, None)
    resp = edit_to_provisional(client, s, c1, f1)
    db.session.expire_all()
    s = Slot.query.get(s.id)
    check("edit accepted", resp.get("ok"), True)
    check("became provisional", s.status, "provisional")
    check("NOW HAS A GROUP (was the bug)", s.slot_group_id is not None, True)
    grp = SlotGroup.query.get(s.slot_group_id)
    check("group is open", grp.status, "open")
    check("group has a deadline", grp.expires_at is not None, True)

    print("\n== D10: that group is now visible to the warning emails ==")
    # Steps 2 and 3 of _run_provisional_expiry only ever look at SlotGroup rows.
    seen = SlotGroup.query.filter(SlotGroup.status == "open",
                                  SlotGroup.expires_at.isnot(None),
                                  SlotGroup.id == grp.id).first()
    check("pre-cancel warning query finds it", seen is not None, True)

    print("\n== D11: a proxy booking's exemption survives a merge ==")
    proxy_grp = SlotGroup(status="open", expires_at=None, created_by=member.id)
    db.session.add(proxy_grp); db.session.commit()
    d1, st1 = free_place(today + timedelta(days=31))
    d2, st2 = free_place(today + timedelta(days=32))
    p     = make_slot(member, d1, st1, status="provisional", group=proxy_grp, cat=c2, fmt=f2)
    other = make_slot(member, d2, st2, status="confirmed", cat=c2, fmt=f2)
    resp = edit_to_provisional(client, p, c2, f2)
    db.session.expire_all()
    p = Slot.query.get(p.id)
    check("edit accepted", resp.get("ok"), True)
    check("still grouped", p.slot_group_id is not None, True)
    merged = SlotGroup.query.get(p.slot_group_id)
    check("EXEMPTION KEPT — no deadline (was the bug)", merged.expires_at, None)
    check("the merged-in booking joined it", Slot.query.get(other.id).slot_group_id, merged.id)

    print("\n== D11: a normal booking still GETS a deadline when merged ==")
    d3, st3 = free_place(today + timedelta(days=33))
    d4, st4 = free_place(today + timedelta(days=34))
    a = make_slot(member, d3, st3, status="confirmed", cat=c3, fmt=f3)
    b = make_slot(member, d4, st4, status="confirmed", cat=c3, fmt=f3)
    resp = edit_to_provisional(client, a, c3, f3)
    db.session.expire_all()
    a = Slot.query.get(a.id)
    check("edit accepted", resp.get("ok"), True)
    g2 = SlotGroup.query.get(a.slot_group_id) if a.slot_group_id else None
    check("deadline present for a non-proxy merge", bool(g2 and g2.expires_at), True)

    print("\n== orphan provisional is no longer silently cancelled ==")
    od, ost = free_place_within_two_days(today)
    orphan = make_slot(member, od, ost, status="provisional", cat=c1, fmt=f1)
    check("precondition: ungrouped provisional, inside the window", orphan.slot_group_id, None)

    alerts = []
    real_send = email_mod.send_email
    email_mod.send_email = lambda to, subj, body: alerts.append(subj)
    try:
        tasks._run_provisional_expiry(app)
    finally:
        email_mod.send_email = real_send
    db.session.expire_all()
    orphan = Slot.query.get(orphan.id)
    check("NOT cancelled (was the bug)", orphan.cancelled_at, None)
    check("still provisional", orphan.status, "provisional")
    check("admin was alerted", any("no group" in a for a in alerts), True)

    print("\n== a properly grouped overdue provisional IS still cancelled ==")
    dd, dst = free_place_within_two_days(today)
    g3 = SlotGroup(status="open",
                   expires_at=datetime.now(timezone.utc) - timedelta(days=1),
                   created_by=member.id)
    db.session.add(g3); db.session.commit()
    doomed = make_slot(member, dd, dst, status="provisional", group=g3, cat=c2, fmt=f2)
    email_mod.send_email = lambda to, subj, body: None
    try:
        tasks._run_provisional_expiry(app)
    finally:
        email_mod.send_email = real_send
    db.session.expire_all()
    doomed = Slot.query.get(doomed.id)
    check("grouped overdue provisional still cancelled", doomed.status, "cancelled")

    print("\n== a PAST ungrouped provisional is tidied silently, not reported ==")
    past = today - timedelta(days=10)
    pd_, pst = free_place(past)
    old = make_slot(member, pd_, pst, status="provisional", cat=c3, fmt=f3)
    check("precondition: ungrouped, past", (old.slot_group_id, old.date < today), (None, True))
    alerts2 = []
    email_mod.send_email = lambda to, subj, body: alerts2.append(body)
    try:
        tasks._run_provisional_expiry(app)
    finally:
        email_mod.send_email = real_send
    db.session.expire_all()
    old = Slot.query.get(old.id)
    check("past orphan IS cancelled", old.status, "cancelled")
    # The FUTURE orphan from the earlier block is still there by design and still
    # alerts, so the test is that this past slot is not among those named.
    check("not named in any alert", any(f"slot {old.id}:" in b for b in alerts2), False)

print(f"\n{'ALL PASS' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
