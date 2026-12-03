# app/staff/routes.py — staff panel routes.
#
# Accessible to members with role 'steward' or 'admin'.
# Members are redirected away; the decorator _staff_required handles this.
#
# Panel areas:
#   Slot management       — Phase 6
#   Daily sheet           — Phase 16
#   Batch management      — Phase 4 (admin only)
#   Member accounts       — Phase 4 (admin only)
#   Steward management    — Phase 8 (admin only)
#
# Pending upload storage
# ----------------------
# CSV uploads (member sync and batch) require admin to review a diff before
# committing. The parsed data is stored in the pending_uploads table between
# upload and confirm. One row per admin per upload type is permitted — admin
# must confirm or cancel an existing pending upload before starting a new one.

import io
import json
import os
from datetime import datetime, timezone, timedelta, date as date_type
from functools import wraps
from urllib.parse import quote

from flask import render_template, redirect, url_for, request, flash, session, jsonify, current_app, abort
from flask_login import login_required, current_user
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.staff import bp
from app import hours as hours_mod
from app.booking.audit import write_audit, actor_info, format_slot_position
from app.booking.group import group_after_slot_departure, participants_losing_entry, reminder_deadline
from app.models import db, BookingAudit, ClosedWeekMap, ClosedWeekCell, ClosedWeekException, CompetitionType, Member, MemberSyncRecord, Steward, PendingUpload, Batch, Rink, SessionConfig, Slot, SlotGroup, SlotOpponent, SlotPartner
from app.utils import get_today, resolve_booking_horizon, surname_sort_key, to_local, local_day_bounds, steward_elevation_remaining_ms, refresh_steward_elevation, SESSION_KIOSK_MEMBER_ID, SESSION_STEWARD_PIN_VERIFIED_AT, SESSION_STEWARD_ID_ELEVATED, SESSION_STEWARD_ELEVATED_AT_KIOSK
from app.closed_week import closed_sessions_for_date, apply_timeline_change



def _validate_steward_pin(pin: str) -> str | None:
    """Return an error message if the PIN is invalid, or None if it's ok."""
    if not pin:
        return "PIN is required."
    if not pin.isdigit() or len(pin) != 6:
        return "PIN must be exactly 6 digits."
    return None


# Staff-blueprint endpoints reachable from a kiosk-elevated steward session.
# These are the in-grid steward actions (called by AJAX from the grid), which are
# the whole point of steward kiosk access. Everything else in the staff blueprint
# — the panel pages, batch upload, member sync, booking record, backups — is blocked at
# the kiosk (§9.7: the kiosk is member-facing and does not provide the staff panel).
#
# This is an ALLOWLIST on purpose: it fails CLOSED. A new staff route is invisible
# from the public kiosk by default and only becomes reachable when
# someone deliberately adds its endpoint name here. Do NOT convert this to a
# denylist — that fails open, and the next undecorated staff page would leak to a
# public screen. Do not add the daily-sheet print route: printing is not a kiosk
# function (§9.7 and §8).
KIOSK_ALLOWED_STAFF_ENDPOINTS = {
    "staff.slots_grid_move",   # move a slot
    "staff.slots_grid_swap",   # swap the rinks of two bookings in a session
    "staff.close_rink",        # block a rink as Closed
    "staff.book_other",        # book for another member / visitors
    "staff.edit_other_text",   # edit "Other" card text
    "staff.cancel_slot",       # cancel a booking
    "staff.slots_reinstate",   # reinstate a cancelled slot
    "staff.session_open",      # open a normally-closed session for booking
    "staff.session_close",     # and put it back
}


def _staff_audit_actor():
    """(actor_member_id, actor_role) for a staff action — the kiosk steward included."""
    from app.booking.routes import _staff_audit_actor as _actor
    return _actor()


def _staff_check_failed(html_redirect_to, message, elevation_expired=False):
    """Answer a failed staff check in a form the caller can actually read.

    The grid's steward actions are fetch() calls that do r.json() on whatever
    comes back. A redirect is followed by fetch, which then parses an HTML login
    page as JSON, throws, and lands in the catch that reports "Network error —
    please try again". A JSON request therefore gets a JSON 401 carrying the
    real reason; a browser navigation still gets its redirect. Mirrors the JSON
    401s the booking blueprint already returns for the same conditions.
    """
    if request.is_json:
        payload = {"ok": False, "error": message}
        if elevation_expired:
            # Tells the grid to stop the countdown and offer the PIN pad, rather
            # than the member-card prompt used for an ordinary kiosk timeout.
            payload["steward_elevation_expired"] = True
        return jsonify(payload), 401
    return redirect(html_redirect_to)


def _staff_required(f):
    """Decorator: allow stewards/admin or members with a valid steward PIN elevation."""
    @wraps(f)
    def decorated(*args, **kwargs):
        from flask_login import current_user
        if not current_user.is_authenticated and steward_elevation_remaining_ms() <= 0:
            return _staff_check_failed(url_for("auth.login"),
                                       "Steward privileges have timed out.",
                                       elevation_expired=True)
        if not (current_user.is_staff or steward_elevation_remaining_ms() > 0):
            return _staff_check_failed(url_for("main.index"),
                                       "Steward privileges have timed out.",
                                       elevation_expired=True)
        # Kiosk-elevated stewards get only the in-grid actions above; the staff
        # panel is invisible from the kiosk (404, so it's hidden rather than merely
        # refused — consistent with how the kiosk URL itself is hidden off-network).
        #
        # A kiosk elevation is by definition anonymous — /kiosk logs any user out,
        # and the PIN endpoint only sets this flag when nobody is logged in. So on
        # an authenticated request the flag can only be a leftover from an earlier
        # kiosk session in the same browser, and honouring it would 404 the whole
        # panel for a steward or admin who has since logged in properly.
        if (session.get(SESSION_STEWARD_ELEVATED_AT_KIOSK)
                and not current_user.is_authenticated
                and request.endpoint not in KIOSK_ALLOWED_STAFF_ENDPOINTS):
            abort(404)
        if getattr(current_user, "is_admin", False) and session.get("admin_locked"):
            return _staff_check_failed(url_for("staff.locked"),
                                       "The staff panel is locked — unlock it to continue.")
        # Refresh the grace window, on the same terms as the booking blueprint's
        # _member_or_kiosk_required. Without this the staff actions were the one
        # kind of work that did not count as work: a steward cancelling three
        # bookings in a row at the kiosk got no extension at all, and the 5-minute
        # grace ran from PIN entry however busy they were. The guard is the
        # sibling's, word for word — the elevation's owner only, no kiosk member
        # identified (K2) — and steward_elevation_remaining_ms still caps every
        # refresh at staff_pin_max_elevation_minutes from PIN entry.
        if (request.method == 'POST'
                and not session.get(SESSION_KIOSK_MEMBER_ID)
                and steward_elevation_remaining_ms() > 0):
            refresh_steward_elevation()
        return f(*args, **kwargs)
    return decorated


def _admin_required(f):
    """Decorator: allow only admin; redirect others to the staff panel index."""
    @wraps(f)
    @login_required
    def decorated(*args, **kwargs):
        if not current_user.is_admin:
            return redirect(url_for("staff.index"))
        if session.get("admin_locked"):
            return redirect(url_for("staff.locked"))
        return f(*args, **kwargs)
    return decorated


# Said by the guard at the top of each upload route and by _store_pending when
# the guard was passed but the race was lost. One string each, so the two paths
# can never drift into telling the admin two different stories about one state.
MEMBER_SYNC_PENDING_MESSAGE = ("A sync is already pending review — confirm or "
                               "cancel it before uploading a new file.")
BATCH_UPLOAD_PENDING_MESSAGE = ("A batch upload is already pending review — "
                                "confirm or cancel it first.")


def _get_pending(upload_type):
    """Return the PendingUpload row for the given type, or None."""
    return PendingUpload.query.filter_by(upload_type=upload_type).first()


def _store_pending(pending, taken_message, endpoint):
    """Commit a pending upload, or say so if one got there first.

    Both upload routes check _get_pending before doing the work, but that check
    cannot hold across the work itself. Parsing a full membership export takes
    around eleven seconds, three web workers serve requests in parallel, and an
    admin watching a page that shows no sign of life will press the button
    again. On 20 Aug 2026 one did: two POSTs to /staff/members/upload two
    seconds apart, both finding no pending row, the first committing at
    09:45:17 and the second landing on the UNIQUE constraint at 09:45:20 and
    returning a 500 to someone being trained on the system.

    So the guard stays as the fast path and the friendly message, and this is
    the backstop that makes the crash impossible whatever the timing. The same
    argument settled f70ba24: a repair must not depend on something we do not
    control, and the gap between two clicks is not ours to control.

    Deliberately NOT delete-then-insert. The row that is already there belongs
    to a review someone may be part-way through, and silently replacing it with
    whatever a stray second click happened to carry is worse than refusing.
    """
    db.session.add(pending)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        # Only ONE IntegrityError is expected here, and it is worth proving
        # rather than assuming: if a future column or payload change produced a
        # NOT NULL or foreign-key violation instead, this would tell the admin a
        # confident falsehood, lose their upload in silence, and send whoever
        # investigated to look at the wrong thing entirely.
        if _get_pending(pending.upload_type) is None:
            raise
        # Lost the race. Identical outcome to the guard, so the admin sees one
        # explanation rather than two, and logged because a collision means an
        # upload took long enough for someone to give up on it.
        current_app.logger.info(
            f"Pending upload collision: a {pending.upload_type} row already "
            f"existed by the time this one committed"
        )
        flash(taken_message, "warning")
    return redirect(url_for(endpoint))


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _snapshot_or_abort(label, endpoint):
    """Copy the database aside before a bulk change.

    Returns None to proceed, or a redirect response the caller must return —
    a failed snapshot ABORTS the upload. A member sync or batch upload rewrites
    many rows at once and a wrong file is not obvious until afterwards, so
    applying one while the undo does not exist is the situation worth refusing.
    Call after all the cheap validation, so a no-op upload writes no file.
    """
    from app.backup import snapshot_before_change

    try:
        path = snapshot_before_change(current_app._get_current_object(), label)
        current_app.logger.info(f"Pre-change snapshot written: {path}")
        return None
    except Exception as e:
        current_app.logger.error(f"Pre-change snapshot FAILED ({label}): {e}")
        flash(
            "Could not save a safety copy of the database, so nothing was changed. "
            "This usually means the server is out of disk space or the database "
            "file is unreadable. Tell the administrator before trying again — "
            f"the error was: {e}",
            "danger",
        )
        return redirect(url_for(endpoint))


def _actor_email():
    """Contact email for the current staff actor: steward's own address, or the
    system sender address for the admin user (ADMIN_EMAIL is a login identity,
    not a mailbox members should write to). At the kiosk nobody is signed in:
    the elevated steward's own address."""
    if getattr(current_user, "is_admin", False):
        return current_app.config["APP_CONFIG"].get("EMAIL_FROM")
    if not current_user.is_authenticated:
        st = Steward.query.get(session.get(SESSION_STEWARD_ID_ELEVATED)) \
            if session.get(SESSION_STEWARD_ID_ELEVATED) else None
        return st.email if st else None
    return current_user.email


def _acting_steward_id():
    """The steward row behind a staff action — the PIN elevation held in the
    session, signed in or at the kiosk — or None for the admin. (No one signs
    in AS a Steward, so a test of current_user's class never matched.)"""
    if getattr(current_user, "is_admin", False):
        return None
    if steward_elevation_remaining_ms() > 0:
        return session.get(SESSION_STEWARD_ID_ELEVATED)
    return None


# ---------------------------------------------------------------------------
# Daily sheet helpers
# ---------------------------------------------------------------------------

def _j_smith(name: str) -> str:
    """Format 'Firstname Surname' as 'F Surname'. Returns name unchanged if no space."""
    if not name:
        return ""
    parts = name.split(" ", 1)
    return f"{parts[0][0]} {parts[1]}" if len(parts) == 2 else name


def _partner_names(slot) -> list:
    """Active partner names for a slot, in the order they were added.

    Member partners are formatted 'F Surname'; visitors show their label.

    A roll-up's one-hour mark follows the name with no space — 'J Smith(h1)' —
    so the two stay on one line of the sheet. Ladder hours are not printed (see
    hours.suffix).
    """
    names = []
    for p in sorted(slot.partners, key=lambda x: x.id):
        if p.withdrawn_at is not None:
            continue
        if p.partner_type == "member" and p.member:
            names.append(_j_smith(p.member.name) + hours_mod.suffix(slot, p.hours))
        else:
            names.append((p.visitor_label or "Visitor") + hours_mod.suffix(slot, p.hours))
    return names


def _slot_player_names(slot) -> list:
    """All player names for a slot: booker first, then active partners."""
    booker = [_j_smith(slot.member.name) + hours_mod.suffix(slot, slot.booker_hours)] if slot.member else []
    return booker + _partner_names(slot)


def _opponent_names(slot) -> list:
    """Active opponents' names for a slot, 'F Surname', in the order they were added."""
    current = sorted((o for o in slot.opponents if o.removed_at is None and o.member),
                     key=lambda o: (o.added_at, o.id))
    return [_j_smith(o.member.name) for o in current]


def _daily_sheet_pool_info(slots, joining_pool_types: set, bt_cfg: dict) -> dict:
    """Map slot id -> {'names', 'count', 'rinks'} for every JOINABLE pool event slot.

    A pool event (Ladder, Mixed Drive, Friendly Match) is all the non-cancelled
    slots sharing (batch_id, booking_type_key, session_time), and every
    participant is held as a SlotPartner on the pool's anchor slot — so a pool
    rink's own slot record names nobody.

    The anchor is whatever pool_anchor() says it is (lowest-id NON-auto, falling
    back to lowest-id overall), never plain lowest-id. The two diverge after a
    batch reshape leaves an auto-allocated slot holding the lowest id: the
    participants stay on the pool_anchor() slot, so reading any other one returns
    an empty partner list and the steward's printed sheet shows NO NAMES for that
    event — silently, since an empty pool reads as "nobody has joined yet".

    The pool makes no per-rink assignment: it holds people, and rinks are only
    capacity. The sheet still has to put names somewhere, and each rink row on
    the sheet carries its own fee box, so the list is split across the pool's
    rinks in rink order, max_players to a cell. Every cell also carries the
    event totals, which say what the names really are.
    """
    from app.pool import pool_anchor

    groups: dict[tuple, list] = {}
    for s in slots:
        if s.booking_type_key in joining_pool_types and s.batch_id is not None:
            groups.setdefault((s.batch_id, s.booking_type_key, s.session_time), []).append(s)

    info: dict[int, dict] = {}
    for pslots in groups.values():
        anchor  = pool_anchor(pslots)
        names   = _partner_names(anchor)
        by_rink = sorted(pslots, key=lambda s: s.rink.number)
        # Per-rink cap. Auto-allocation keeps the pool within cap × rinks, but
        # if it ever isn't (a rink freed by staff, say) the last rink takes the
        # remainder rather than a name dropping off the sheet unseen.
        cap = max(1, bt_cfg.get(anchor.booking_type_key, {}).get("max_players") or 1)
        for i, s in enumerate(by_rink):
            last  = i == len(by_rink) - 1
            start = i * cap
            info[s.id] = {
                "names": names[start:] if last else names[start:start + cap],
                "count": len(names),
                "rinks": len(by_rink),
            }
    return info


def _daily_sheet_cell(slot, slots_by_id: dict, joining_pool_types: set, pool_info: dict,
                      mapped_closed: bool = False, for_continuation: bool = False) -> dict:
    """Return display data for one cell: {'lines': [(text, kind), ...]}.

    for_continuation is set when this cell's lines are being built to be repeated
    in the SECOND session of a multi-session booking, which then adds a
    CONTINUATION marker of its own. That cell is always the taller of the pair
    and is what decides whether the sheet still fits one A4 page, so it takes the
    booker's name where the primary takes the whole team: measured, a fours
    competition running two sessions needs 28.6mm of a 24mm row with the full
    list, and eight such rinks on one day push the sheet past A4's 273mm of
    content and onto a second sheet. Nothing is lost by it — the sheet is one row
    per rink, so the team is printed on the same row one column to the left.

    kind selects how the template styles the line:
      head          bold heading line (larger font)
      detail        normal line
      small         small centred line (pool totals)
      names         player list; text is the list of names, not a string
      names_compact player list in a smaller font, for the longer pool lists
      names_compact_cols  the same, always in two columns (competition)
      note          small bold centred flag
      continuation  italic marker for the second half of a double session
      spacer        blank line (vertical gap; text is ignored)
    """
    if slot is None:
        # An empty cell in a session the closed-week map shuts prints the same
        # single word a slot-backed closure does — the steward's sheet must not
        # say Free for a session the club is not open for, and must not read
        # differently depending on which mechanism shut it.
        return {"lines": [("CLOSED", "head")] if mapped_closed else []}

    # Closed is tested BEFORE the continuation branch, and the order is the whole
    # point: a multi-session closed upload otherwise printed CLOSED then
    # CONTINUATION on its second and later sessions, as though an event started
    # at 2pm and ran on. The club is simply shut for each of them. Every session
    # of a closed run prints the same single word, matching the grid.
    if slot.booking_type_key == "closed":
        return {"lines": [("CLOSED", "head")]}

    if slot.is_double_continuation and slot.primary_slot_id:
        primary = slots_by_id.get(slot.primary_slot_id)
        base = (_daily_sheet_cell(primary, slots_by_id, joining_pool_types, pool_info,
                                  for_continuation=True)
                if primary else {"lines": []})
        # Blank line between the booking detail above and the CONTINUATION marker.
        tail = ([("", "spacer")] if base["lines"] else []) + [("CONTINUATION", "continuation")]
        return {"lines": base["lines"] + tail}

    bt = slot.booking_type_key

    if bt in joining_pool_types and slot.batch_id is not None:
        # Type name, the event's totals, then this rink's share of the pool's
        # participants (see _daily_sheet_pool_info). The totals print on every
        # rink of the pool so no cell reads as a booking of its own.
        #
        # Only a pool members can JOIN prints this way: the totals and the names
        # ARE the booking. Mixed Drive and Friendly Match are pools for rink
        # allocation only — nobody joins them in the system — so they fall
        # through to the batch branch below and print their text lines like any
        # other fixture.
        lines = [(slot.booking_type_display_name, "head")]
        pool  = pool_info.get(slot.id)
        if pool:
            n, r = pool["count"], pool["rinks"]
            lines.append((
                f"{n} player{'' if n == 1 else 's'} / {r} rink{'' if r == 1 else 's'}",
                "small",
            ))
            if pool["names"]:
                lines.append((pool["names"], "names_compact"))
        return {"lines": lines}

    if slot.batch_id is not None:
        texts = [l for l in [slot.line1, slot.line2, slot.line3] if l]
        # Fixture text is typed in a workbook or a league file and can be any
        # length up to 100 characters. Each line prints on one line, cut short
        # with an ellipsis as on the grid, so a cell keeps its 24mm.
        if bt == "league":
            # Heading then each team on its own line, with a blank line between
            # lines for readability (e.g. Mixed Triples / Team A / Team B).
            lines = []
            for i, t in enumerate(texts):
                if i:
                    lines.append(("", "spacer"))
                lines.append((t, "fixture_head" if i == 0 else "fixture_detail"))
            return {"lines": lines}
        if bt == "match":
            # Lines 1 and 2 are both bold/centred headings, then a blank line
            # before line 3.
            lines = []
            for i, t in enumerate(texts):
                if i >= 2:
                    lines.append(("", "spacer"))
                    lines.append((t, "fixture_detail"))
                else:
                    lines.append((t, "fixture_head"))
            return {"lines": lines}
        return {"lines": [(t, "fixture_head" if i == 0 else "fixture_detail") for i, t in enumerate(texts)]}

    member_name = _j_smith(slot.member.name) if slot.member else ""

    if bt == "competition":
        # Category and format each on their own bold heading line (either can be
        # long), then the team.
        #
        # The team, not just the booker. Requirements 9.7 lists "Named playing
        # partners" among what the sheet shows per session, and roll-up and
        # reserved printed them while competition printed the booker's name
        # alone — so the steward taking fees at a Pairs or a Triples could see
        # one name for a rink with three people standing on it, and had to ask.
        # Same "names" line the other two use, so the layout is one thing to
        # maintain rather than three.
        #
        # The blank line that used to sit above the booker is gone. It cost
        # 2.5mm of a 24mm row that a fours team needs for its fourth name, and
        # roll-up and reserved never had one: they go heading straight into
        # names, and the 10pt bold headings separate themselves from the 9pt
        # list well enough without it.
        lines = []
        if slot.competition_category:
            lines.append((slot.competition_category, "head"))
        if slot.competition_format:
            lines.append((slot.competition_format, "head"))
        if for_continuation:
            # Booker only, and a blank line above it, exactly as this cell printed
            # before the team was added. See for_continuation in the docstring.
            if member_name:
                if lines:
                    lines.append(("", "spacer"))
                lines.append((member_name, "detail"))
            return {"lines": lines}
        # The opponents follow the team in the same list. The steward takes a
        # fee from every player on the rink, so all the names are wanted and
        # there is no need to tell one side from the other (decided 4 Oct 2026).
        names = _slot_player_names(slot) + _opponent_names(slot)
        if names:
            # Two headings above the list leave room for three names at the
            # normal size; a fours team needs the smaller one to keep its fourth
            # name inside the row rather than clipped away by the cell's
            # overflow:hidden, which would take it silently. From four names up
            # they go in two columns, so a fours tie with both sides named is
            # four lines of the smaller size, and a pairs tie is two — which
            # leaves a pairs room for a heading long enough to wrap.
            lines.append((names, "names_compact_cols" if len(names) > 3 else "names"))
        return {"lines": lines}

    if bt in ("rollup", "reserved"):
        # Both show the full player list. The names go in a single "names" line
        # whose text is the list itself; the template lays them out one-per-line
        # or in two columns depending on how many there are.
        lines = [(slot.booking_type_display_name, "head")]
        # A note (e.g. "1 hour only") can't be shown in full here — a roll-up or
        # reserved of up to 8 players already fills the rink row. Flag it instead,
        # right after the type name so it survives even when the name list below
        # is clipped; the steward reads the full text off the card on the kiosk.
        if slot.booking_note:
            lines.append(("See note", "note"))
        names = _slot_player_names(slot)
        if names:
            lines.append((names, "names"))
        return {"lines": lines}

    # other, catch-all member-booked types
    lines = [(slot.booking_type_display_name, "head")]
    if member_name:
        lines.append((member_name, "detail"))
    if slot.booking_note:
        lines.append((slot.booking_note, "detail"))
    return {"lines": lines}


# ---------------------------------------------------------------------------
# Panel navigation
# ---------------------------------------------------------------------------

@bp.route("/")
@_staff_required
def index():
    # Backup age is shown on the landing page so that a backup which has quietly
    # stopped is noticed by someone opening the panel, rather than only at the
    # moment it is needed. Admin only — a steward can do nothing about it.
    from app.backup import last_backup_info
    backup_info = None
    if current_user.is_admin:
        backup_info = last_backup_info(current_app._get_current_object())
    return render_template("staff/panel.html", active_section=None,
                           backup_info=backup_info)


@bp.route("/slots")
@_staff_required
def slots():
    cfg = current_app.config["APP_CONFIG"]
    pool_type_keys = {k for k, v in cfg["BOOKING_TYPES"].items() if v.get("pool_booking")}
    today = get_today()
    auto_cancel = cfg["SETTINGS"].get("provisional", {}).get("provisional_auto_cancel", True)
    window_days = cfg["SETTINGS"].get("provisional", {}).get("confirmation_window_days", 3)

    from_str    = request.args.get("from_date", "")
    to_str      = request.args.get("to_date", "")
    bt_filter   = request.args.get("booking_type", "")
    member_filter = request.args.get("member", "").strip()
    status_filter = request.args.get("status", "all")

    try:
        from_date = date_type.fromisoformat(from_str)
    except (ValueError, TypeError):
        from_date = today

    try:
        to_date = date_type.fromisoformat(to_str)
    except (ValueError, TypeError):
        # As far ahead as a member can book with the club default horizon.
        to_date = today + timedelta(days=resolve_booking_horizon({}))

    q = (
        Slot.query
        .options(
            joinedload(Slot.member),
            joinedload(Slot.rink),
            joinedload(Slot.partners).joinedload(SlotPartner.member),
            joinedload(Slot.slot_group),
        )
        .filter(
            Slot.is_double_continuation == False,
            Slot.cancelled_at.is_(None),
            Slot.date >= from_date,
            Slot.date <= to_date,
        )
    )

    if bt_filter:
        q = q.filter(Slot.booking_type_key == bt_filter)

    if status_filter == "provisional":
        q = q.filter(Slot.status == "provisional")

    if member_filter:
        like_expr = f"%{member_filter}%"
        partner_slot_ids = (
            db.session.query(SlotPartner.slot_id)
            .join(SlotPartner.member)
            .filter(SlotPartner.withdrawn_at.is_(None), Member.name.ilike(like_expr))
        )
        q = q.filter(
            or_(
                Slot.member.has(Member.name.ilike(like_expr)),
                Slot.id.in_(partner_slot_ids),
            )
        )

    raw_slots = q.order_by(Slot.date, Slot.session_time, Slot.rink_id).all()

    slots_data = []
    for slot in raw_slots:
        is_pool = slot.booking_type_key in pool_type_keys and slot.batch_id is not None

        if slot.booking_type_has_owner and slot.member:
            display_name = slot.member.name
        elif slot.line1:
            display_name = slot.line1
        else:
            display_name = slot.booking_type_display_name

        partner_names = []
        for sp in slot.partners:
            if sp.withdrawn_at is None:
                if sp.member:
                    partner_names.append(sp.member.name)
                elif sp.visitor_label:
                    partner_names.append("Visitor")

        expiry_warning = False
        expires_at = None
        # A hold is the group having no deadline, which is also how a staff
        # proxy booking is stored: both are passed over by the early-morning
        # run, so both show as held and both can be released.
        can_hold = (auto_cancel and slot.status == "provisional"
                    and slot.slot_group is not None and slot.slot_group.status == "open")
        held = can_hold and slot.slot_group.expires_at is None
        if slot.status == "provisional" and slot.slot_group:
            expires_at = slot.slot_group.expires_at
            if not auto_cancel:
                # No hold applies, so a group without a stored deadline is
                # shown against the one its reminders go by.
                expires_at = reminder_deadline(slot.slot_group, window_days)
            # expires_at is midnight UTC of the deadline DATE and is derived from
            # get_today(); compare against today (fake-aware) rather than the real
            # wall clock, so the amber state shows under fake_today testing too.
            if expires_at and expires_at.date() <= today:
                expiry_warning = True

        from app.booking.routes import _slot_partners_missing
        partners_missing = _slot_partners_missing(slot)

        from app.main.routes import _resolve_card_lines
        l1, l2, l3 = _resolve_card_lines(slot, {})
        if slot.booking_type_key == "competition":
            bubble_parts = [p for p in [l1, l2] if p]
        else:
            bubble_parts = [l1] if l1 else []
        bubble_text  = " ".join(bubble_parts) if bubble_parts else slot.booking_type_display_name
        if slot.is_double_session:
            bubble_text += f" ×{slot.num_sessions or 2}"
        if slot.booking_type_key == "competition":
            after_bubble = l3 or None
        else:
            after_bubble = ", ".join(p for p in [l2, l3] if p) or None

        slots_data.append({
            "slot":             slot,
            "display_name":     display_name,
            "partner_names":    partner_names,
            "is_pool":          is_pool,
            "expiry_warning":   expiry_warning,
            "expires_at":       expires_at,
            "can_hold":         can_hold,
            "held":             held,
            "bubble_text":      bubble_text,
            "after_bubble":     after_bubble,
            "partners_missing": partners_missing,
        })

    all_booking_types = sorted(cfg["BOOKING_TYPES"].values(), key=lambda bt: bt["display_name"])

    return_url_plain = url_for(
        "staff.slots",
        from_date=from_date.isoformat(),
        to_date=to_date.isoformat(),
        booking_type=bt_filter,
        status=status_filter,
        member=member_filter,
    )
    return_url_encoded = quote(return_url_plain, safe="")

    # Pick list for the Member filter. Without one the browser fills the box's dropdown
    # from its own form history, in an order of its choosing — which is why long-dead
    # searches kept surfacing ahead of recent ones. Real member names, alphabetical.
    member_names = [
        m.name for m in Member.query.filter_by(active=True).order_by(Member.name).all()
    ]

    return render_template(
        "staff/panel.html",
        active_section="slots",
        slots_data=slots_data,
        from_date=from_date,
        to_date=to_date,
        bt_filter=bt_filter,
        member_filter=member_filter,
        member_names=member_names,
        status_filter=status_filter,
        all_booking_types=all_booking_types,
        total_count=len(slots_data),
        today_year=today.year,
        return_url_encoded=return_url_encoded,
    )


def _pool_slots(slot_or_key, bt_key=None, slot_date=None, session_time=None):
    """All active slots of one pool event. Thin wrapper over the shared app.pool
    helper, which is the ONLY place that knows what a pool event is.

    Crucially it excludes double-session continuations. A continuation of an
    earlier event shares (batch_id, booking_type_key, date, session_time) with a
    later event's primary session, so a query that merely matches those four
    columns sweeps in half of somebody else's double. The three staff paths here
    each hand-rolled that query and each omitted the filter; routing them through
    the shared helper is what stops them drifting apart again.

    Accepts either a slot (the common case) or the four key parts.
    """
    from app.pool import pool_slots
    if bt_key is None:
        s = slot_or_key
        return pool_slots(s.batch_id, s.booking_type_key, s.date, s.session_time)
    return pool_slots(slot_or_key, bt_key, slot_date, session_time)


def _pool_member_count(all_pool):
    """Return (active participant count, anchor slot) for a pool. Thin wrapper over
    the shared app.pool helper — participants live on the anchor (lowest-id non-auto
    slot, falling back to lowest-id overall)."""
    from app.pool import pool_member_count
    return pool_member_count(all_pool)


def _pool_reassign_anchor(all_pool, sel_ids, anchor):
    """When some-but-not-all rinks of a pool are being cancelled and the anchor
    (which holds the participants) is among them, move the active participants to
    the surviving anchor so they are not orphaned. Does not commit. Thin wrapper
    over the shared app.pool helper."""
    from app.pool import pool_reassign_anchor
    pool_reassign_anchor(all_pool, sel_ids, anchor)


def _pool_single_cancel_guard(slot, cfg):
    """Guard cancelling one rink of a multi-rink pool. Returns (error, retained).

    error    — refusal message: the survivors can't hold the pool's participants,
               so the cancel must not proceed.
    retained — participants were moved onto a surviving rink (does not commit);
               they stay in the event and must NOT be told it was cancelled.

    (None, False) means no pool concern: not a pool slot, or the pool's last
    rink — cancelling that ends the event, and the participants (all held on
    this slot) should be notified like any other cancellation.
    """
    pool_type_keys = {k for k, v in cfg["BOOKING_TYPES"].items() if v.get("pool_booking")}
    if slot.booking_type_key not in pool_type_keys or slot.batch_id is None:
        return None, False
    all_pool = _pool_slots(slot)
    if len(all_pool) <= 1:
        return None, False
    max_per_rink = cfg["BOOKING_TYPES"][slot.booking_type_key].get("max_players", 0)
    member_count, anchor = _pool_member_count(all_pool)
    remaining_capacity = (len(all_pool) - 1) * max_per_rink if max_per_rink else 0
    if max_per_rink and remaining_capacity < member_count:
        return (
            f"Cancelling this rink would leave insufficient capacity for "
            f"{member_count} pool member(s). Remove some members first, or cancel "
            f"the whole event.",
            False,
        )
    _pool_reassign_anchor(all_pool, {slot.id}, anchor)
    return None, True


@bp.route("/slots/bulk-cancel", methods=["POST"])
@_staff_required
def slots_bulk_cancel():
    from app.email import send_staff_cancellation, send_slot_cancelled_to_participant

    slot_ids = request.form.getlist("slot_id", type=int)
    if not slot_ids:
        flash("No slots selected.", "warning")
        return redirect(url_for("staff.slots", **_slot_filter_args()))

    cfg           = current_app.config["APP_CONFIG"]
    pool_type_keys = {k for k, v in cfg["BOOKING_TYPES"].items() if v.get("pool_booking")}
    role          = "Admin" if current_user.is_admin else "Steward"
    staff_email   = None if current_user.is_admin else current_user.email
    now           = _now()

    selected = (Slot.query
                .options(
                    joinedload(Slot.member),
                    joinedload(Slot.rink),
                    joinedload(Slot.partners).joinedload(SlotPartner.member),
                )
                .filter(
                    Slot.id.in_(slot_ids),
                    Slot.cancelled_at.is_(None),
                    Slot.is_double_continuation == False,
                )
                .all())

    # A day that has passed is the paper's record, not the grid's to change:
    # the grid's cancel refuses it, and so does this.
    today = get_today()
    passed = [s for s in selected if s.date < today]
    selected = [s for s in selected if s.date >= today]
    if passed:
        flash("1 booking on a day that has passed was left as it was." if len(passed) == 1
              else f"{len(passed)} bookings on days that have passed were left as they were.",
              "warning")

    if not selected:
        flash("No valid slots found to cancel.", "warning")
        return redirect(url_for("staff.slots", **_slot_filter_args()))

    errors        = []
    to_cancel_ids = set()
    # (member, slot, is_booker) — collected before commit, emailed after
    notifications = []

    # ── Pool slots ────────────────────────────────────────────────────────────
    pool_sel  = [s for s in selected if s.booking_type_key in pool_type_keys and s.batch_id]
    non_pool  = [s for s in selected if not (s.booking_type_key in pool_type_keys and s.batch_id)]

    pool_groups = {}
    for s in pool_sel:
        key = (s.batch_id, s.booking_type_key, s.date, s.session_time)
        pool_groups.setdefault(key, []).append(s)

    for (batch_id, bt_key, ev_date, ev_session), grp in pool_groups.items():
        all_pool = _pool_slots(batch_id, bt_key, ev_date, ev_session)

        all_ids = {s.id for s in all_pool}
        sel_ids = {s.id for s in grp}

        if sel_ids >= all_ids:
            # Full pool cancel — notify all participants
            from app.pool import pool_anchor
            anchor = pool_anchor(all_pool)
            if anchor:
                notified = set()
                if anchor.member:
                    notifications.append((anchor.member, grp[0], True))
                    notified.add(anchor.member.id)
                for sp in SlotPartner.query.filter(
                    SlotPartner.slot_id == anchor.id,
                    SlotPartner.withdrawn_at.is_(None),
                ).options(joinedload(SlotPartner.member)).all():
                    if sp.member and sp.member.id not in notified:
                        notifications.append((sp.member, grp[0], False))
                        notified.add(sp.member.id)
            to_cancel_ids.update(all_ids)
        else:
            # Partial pool cancel — check remaining capacity, then keep members
            max_per_rink = cfg["BOOKING_TYPES"][bt_key].get("max_players", 0)
            member_count, anchor = _pool_member_count(all_pool)
            remaining_rinks    = len(all_pool) - len(grp)
            remaining_capacity = remaining_rinks * max_per_rink if max_per_rink else 0

            if max_per_rink and remaining_capacity < member_count:
                errors.append(
                    f"{grp[0].booking_type_display_name} on {ev_date.strftime('%-d %b')}: "
                    f"cancelling {len(grp)} rink(s) would leave insufficient capacity for "
                    f"{member_count} pool member(s). Remove some members first, or select all "
                    f"rinks in this pool to cancel the whole event."
                )
            else:
                # Move participants off any cancelled anchor so they aren't orphaned.
                _pool_reassign_anchor(all_pool, sel_ids, anchor)
                to_cancel_ids.update(sel_ids)

    # ── Non-pool slots ────────────────────────────────────────────────────────
    from app.booking.routes import _active_opponent_members
    for slot in non_pool:
        to_cancel_ids.add(slot.id)
        seen = set()
        if slot.member:
            notifications.append((slot.member, slot, True))
            seen.add(slot.member.id)
        for sp in slot.partners:
            if sp.withdrawn_at is None and sp.member and sp.member.id not in seen:
                notifications.append((sp.member, slot, False))
                seen.add(sp.member.id)
        for om in _active_opponent_members(slot.id):
            if om.id not in seen:
                notifications.append((om, slot, False))
                seen.add(om.id)

    # ── Cancel ────────────────────────────────────────────────────────────────
    cancelled_count = 0
    if to_cancel_ids:
        am_id, a_role = _staff_audit_actor()
        for s in Slot.query.filter(Slot.id.in_(to_cancel_ids)).all():
            s.cancelled_at = now
            s.status       = "cancelled"
            cancelled_count += 1
            write_audit("cancel", s.id, am_id, a_role, subject_member_id=s.member_id)
        for cont in Slot.query.filter(
            Slot.primary_slot_id.in_(to_cancel_ids),
            Slot.cancelled_at.is_(None),
        ).all():
            cont.cancelled_at = now
            cont.status       = "cancelled"
        # After the whole batch is marked, not inside the loop above: a group
        # losing two of its dates in one go must dissolve, and reading it slot by
        # slot would see the not-yet-cancelled sibling as a survivor.
        for s in Slot.query.filter(Slot.id.in_(to_cancel_ids)).all():
            group_after_slot_departure(s)
        db.session.commit()

    # ── Notify ────────────────────────────────────────────────────────────────
    for member, slot, is_booker in notifications:
        if is_booker:
            send_staff_cancellation(member, slot, current_user.name, role, staff_email)
        else:
            send_slot_cancelled_to_participant(member, slot, current_user.name, role, staff_email)

    for err in errors:
        flash(err, "warning")
    if cancelled_count:
        flash(
            f"{cancelled_count} booking{'s' if cancelled_count != 1 else ''} cancelled.",
            "success",
        )
    return redirect(url_for("staff.slots", **_slot_filter_args()))


@bp.route("/slots/grid-move", methods=["POST"])
@_staff_required
def slots_grid_move():
    """Move a slot to a different date/session/rink via the grid (JSON endpoint)."""
    from app.main.routes import _get_session_times
    from app.models import SessionConfig

    data           = request.get_json() or {}
    slot_id        = data.get("slot_id")
    target_rink_id = data.get("rink_id")
    target_session  = data.get("session_time")
    target_date_str = data.get("date", "")

    try:
        target_date = date_type.fromisoformat(target_date_str)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Invalid date."})

    # Checked before the destination rule below, which does arithmetic on it.
    if not isinstance(target_session, int):
        return jsonify({"ok": False, "error": "Invalid parameters."})
    if target_session not in _get_session_times(target_date):
        return jsonify({"ok": False, "error": "That is not a session on that date."})

    slot = Slot.query.options(joinedload(Slot.rink)).get(slot_id)
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})

    if slot.is_double_continuation:
        return jsonify({"ok": False, "error": "Move the primary booking to move the whole double session."})

    # A move carries one continuation, checked in one following session. A booking
    # of three or more sessions (an uploaded row) is refused, as the swap refuses it.
    live_conts = (
        Slot.query.filter_by(primary_slot_id=slot.id)
        .filter(Slot.cancelled_at.is_(None))
        .count()
    )
    if live_conts > 1:
        msg = "A booking of more than two sessions cannot be moved."
        if slot.batch_id is not None:
            msg += " Change its rink in the batch workbook."
        return jsonify({"ok": False, "error": msg})

    cfg = current_app.config["APP_CONFIG"]
    pool_type_keys = {k for k, v in cfg["BOOKING_TYPES"].items() if v.get("pool_booking")}
    # An uploaded pool rink (Ladder, Mixed Drive, Friendly Match) moves only to a
    # free rink in the same session. The event is its batch, type, date and
    # session, and the players hang off the anchor slot's id, so a change of rink
    # changes nothing about the event; a change of date or session would split
    # it. The workbook is downloaded from the grid, so a re-upload sees the rink
    # at its new number. Pushing another booking aside is left to reallocation.
    is_batch_pool = slot.booking_type_key in pool_type_keys and slot.batch_id is not None
    if is_batch_pool and (target_date != slot.date or target_session != slot.session_time):
        return jsonify({"ok": False, "error": (
            f"A {slot.booking_type_display_name} rink can only be moved to a free rink "
            f"in the same session."
        )})

    target_rink = db.session.get(Rink, target_rink_id)
    if not target_rink or not target_rink.active:
        return jsonify({"ok": False, "error": "Target rink not found."})

    # The destination may be any session today, started or played, or any later
    # date: a game moves to a rink that came free on the day, and its second
    # session is then no longer shown free. Only an earlier day is refused. The
    # slot being moved may be anywhere: a game that could not be played is
    # carried forward. Held here because the grid is not the only way in.
    from app.booking.routes import _is_closed_to_actor
    if _is_closed_to_actor(target_date, target_session):
        return jsonify({"ok": False, "error": "That day has passed. Choose today or a later date."})

    if target_rink_id == slot.rink_id and target_session == slot.session_time and target_date == slot.date:
        return jsonify({"ok": False, "error": "Slot is already in that position."})

    from app.booking.routes import _do_reallocation, _reallocation_freeze_days, _session_clash, _active_opponent_members

    # Clash check: booker, partners, and opponents must not already have a slot
    # at the target session (or backward-double overlap from the previous session).
    # Same-competition provisional siblings remain exempt.
    comp_exc = (
        (slot.competition_category, slot.competition_format)
        if slot.status == "provisional" else None
    )
    moving_ids = set()
    if slot.member_id:
        moving_ids.add(slot.member_id)
    for sp in slot.partners:
        if sp.withdrawn_at is None and sp.member_id:
            moving_ids.add(sp.member_id)
    for om in _active_opponent_members(slot.id):
        moving_ids.add(om.id)
    moving_member_names = {}
    if moving_ids:
        for m in Member.query.filter(Member.id.in_(moving_ids)).all():
            moving_member_names[m.id] = m.name
    # A late finish is a double-session intent: moved to a session with one
    # following it, it gains a continuation, so its players must be free there too.
    target_is_double = bool(slot.is_double_session) or slot.late_finish_approval is not None
    target_next_session = None
    if target_is_double:
        from app.main.routes import _get_session_times
        sts = _get_session_times(target_date)
        if target_session in sts:
            i = sts.index(target_session)
            if i + 1 < len(sts):
                target_next_session = sts[i + 1]
    continuation_id = None
    cont_lookup = (
        Slot.query.filter_by(primary_slot_id=slot.id)
        .filter(Slot.cancelled_at.is_(None))
        .first()
    )
    if cont_lookup:
        continuation_id = cont_lookup.id
    for mid in moving_ids:
        # The booking's own second half is not a clash: a double moved one
        # session later lands on it (as the second-half check below knows).
        if _session_clash(mid, target_date, target_session,
                          exclude_slot_id={slot.id, continuation_id},
                          allow_same_competition=comp_exc):
            return jsonify({"ok": False, "error": (
                f"{moving_member_names.get(mid, 'A player')} already has a booking in the target session."
            )})
        if target_next_session is not None and _session_clash(
                mid, target_date, target_next_session,
                exclude_slot_id={slot.id, continuation_id},
                allow_same_competition=comp_exc, new_start=target_session):
            return jsonify({"ok": False, "error": (
                f"{moving_member_names.get(mid, 'A player')} already has a booking in the following session."
            )})
    # The booking itself is not in the way: a double moved one session later
    # on its own rink lands on its own second half, which moves on with it.
    own_ids = {i for i in (slot.id, continuation_id) if i is not None}
    conflict = Slot.query.filter(
        Slot.date == target_date,
        Slot.session_time == target_session,
        Slot.rink_id == target_rink_id,
        Slot.cancelled_at.is_(None),
        Slot.id.notin_(own_ids),
    ).first()
    reallocation_occurred = False
    cont_parked = None
    slot_lifted = False  # whether the moving slot was temp-cancelled for reallocation
    if conflict and is_batch_pool:
        return jsonify({"ok": False, "error": (
            f"Rink {target_rink.number} is not free. A {slot.booking_type_display_name} "
            f"rink can only be moved to a free rink in the same session."
        )})
    if conflict:
        if not conflict.booking_type_reallocation_allowed:
            return jsonify({"ok": False, "error": f"Rink {target_rink.number} is not free for that session."})
        freeze_days = _reallocation_freeze_days()
        if (target_date - get_today()).days < freeze_days:
            return jsonify({"ok": False, "error": (
                f"Rink reallocation is frozen for sessions within the next {freeze_days} days. "
                f"Select a free rink."
            )})
        # Lift the moving slot out of the active-slot index so it is neither counted
        # as occupying its current rink (a same-session move frees it) nor itself
        # shuffled by the reallocation. It is repositioned and un-cancelled below.
        slot.cancelled_at = _now()
        db.session.flush()
        slot_lifted = True
        ok, err = _do_reallocation(target_date, target_session, target_rink_id)
        if not ok:
            slot.cancelled_at = None
            return jsonify({"ok": False, "error": err})
        reallocation_occurred = True

    continuation = (
        Slot.query.filter_by(primary_slot_id=slot.id)
        .filter(Slot.cancelled_at.is_(None))
        .first()
    )

    # A double session moved onto a last session becomes a late finish. The chief
    # steward's notice is decided at the commit (app/booking/late_finish.py).
    def _make_late_finish():
        from app.booking.late_finish import LATE_FINISH
        slot.late_finish_approval = LATE_FINISH

    # Handle double-session moves (real continuation, or a late finish)
    if continuation or slot.late_finish_approval is not None:
        from app.booking.routes import _snapshot_bt
        session_times = _get_session_times(target_date)
        idx = session_times.index(target_session) if target_session in session_times else -1
        target_is_last = (idx < 0 or idx + 1 >= len(session_times))
        lf_allowed = (
            current_app.config["APP_CONFIG"]["SETTINGS"]
            .get("late_finish", {})
            .get("late_finish_allowed", True)
        )

        if continuation:
            # Real continuation exists — move it, or convert to late-finish
            if target_is_last:
                if not lf_allowed:
                    return jsonify({"ok": False, "error": "No second session available on target date for double session."})
                # Convert: cancel the continuation, make the primary a late finish
                _make_late_finish()
                now = _now()
                continuation.cancelled_at = now
                continuation.status = "cancelled"
                slot.is_double_session = False
                # Written now: on its own rink the primary may move onto the
                # place this half held.
                db.session.flush()
            else:
                next_session = session_times[idx + 1]
                cont_conflict = Slot.query.filter(
                    Slot.date == target_date,
                    Slot.session_time == next_session,
                    Slot.rink_id == target_rink_id,
                    Slot.cancelled_at.is_(None),
                    Slot.id.notin_(own_ids),
                ).first()
                if cont_conflict and is_batch_pool:
                    return jsonify({"ok": False, "error": f"Rink {target_rink.number} is not free for the second session."})
                if cont_conflict:
                    if not cont_conflict.booking_type_reallocation_allowed:
                        return jsonify({"ok": False, "error": f"Rink {target_rink.number} is not free for the second session."})
                    freeze_days = _reallocation_freeze_days()
                    if (target_date - get_today()).days < freeze_days:
                        return jsonify({"ok": False, "error": (
                            f"Rink reallocation is frozen for sessions within the next {freeze_days} days. "
                            f"Select a free rink."
                        )})
                    # Lift the continuation out of the active-slot index first, so the
                    # rink it currently occupies counts as free for the reallocation
                    # (it is about to move to target_rink_id) and the displaced booking
                    # can be parked there. Without this a same-session move on a full
                    # grid fails even though the moving booking frees its own rink.
                    _cont_orig_cancelled = continuation.cancelled_at
                    continuation.cancelled_at = _now()
                    db.session.flush()
                    ok, err = _do_reallocation(target_date, next_session, target_rink_id)
                    if not ok:
                        continuation.cancelled_at = _cont_orig_cancelled
                        return jsonify({"ok": False, "error": err})
                    reallocation_occurred = True
                    # Reposition then un-cancel: the target rink is now free (the
                    # displaced booking has taken the continuation's old rink).
                    continuation.date = target_date
                    continuation.session_time = next_session
                    continuation.rink_id = target_rink_id
                    continuation.cancelled_at = _cont_orig_cancelled
                    db.session.flush()
                else:
                    continuation.date = target_date
                    continuation.session_time = next_session
                    continuation.rink_id = target_rink_id
                    # Parked out of the active-slot index until the primary is
                    # in place: on its own rink a move one session later puts
                    # the primary where this half was, one earlier puts this
                    # half where the primary was.
                    continuation.cancelled_at = _now()
                    db.session.flush()
                    cont_parked = continuation

        else:
            # No real continuation — the slot is a late finish
            if not target_is_last:
                # Target has a next session: create a real continuation and clear late-finish
                next_session = session_times[idx + 1]
                cont_conflict = Slot.query.filter(
                    Slot.date == target_date,
                    Slot.session_time == next_session,
                    Slot.rink_id == target_rink_id,
                    Slot.cancelled_at.is_(None),
                    Slot.id.notin_(own_ids),
                ).first()
                if cont_conflict and is_batch_pool:
                    return jsonify({"ok": False, "error": f"Rink {target_rink.number} is not free for the second session."})
                if cont_conflict:
                    if not cont_conflict.booking_type_reallocation_allowed:
                        return jsonify({"ok": False, "error": f"Rink {target_rink.number} is not free for the second session."})
                    freeze_days = _reallocation_freeze_days()
                    if (target_date - get_today()).days < freeze_days:
                        return jsonify({"ok": False, "error": (
                            f"Rink reallocation is frozen for sessions within the next {freeze_days} days. "
                            f"Select a free rink."
                        )})
                    ok, err = _do_reallocation(target_date, next_session, target_rink_id)
                    if not ok:
                        return jsonify({"ok": False, "error": err})
                    reallocation_occurred = True
                bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
                db.session.add(Slot(
                    rink_id=target_rink_id,
                    session_time=next_session,
                    date=target_date,
                    member_id=slot.member_id,
                    created_by_role=slot.created_by_role,
                    created_at=_now(),
                    status=slot.status,
                    is_double_continuation=True,
                    primary_slot_id=slot.id,
                    batch_id=slot.batch_id,
                    **_snapshot_bt(bt_cfg),
                ))
                slot.late_finish_approval = None
                slot.is_double_session = True
            elif (target_date, target_session) != (slot.date, slot.session_time):
                # Another evening's last session. (Another rink in the same session
                # changes nothing the chief steward was told.)
                _make_late_finish()

    # Capture old position for participant notifications
    old_rink_number  = slot.rink.number if slot.rink else "?"
    old_session_time = slot.session_time
    old_date         = slot.date

    # The same three values the notifications use, in the booking record's words.
    moved_from = format_slot_position(old_date, old_session_time, old_rink_number)

    slot.date = target_date
    slot.session_time = target_session
    slot.rink_id = target_rink_id
    if slot_lifted:
        # Restore the slot now that it sits on the (now-free) target rink.
        slot.cancelled_at = None
    if cont_parked is not None:
        db.session.flush()
        cont_parked.cancelled_at = None
    if slot.batch_id is not None:
        slot.modified_at = _now()
        slot.modified_by = _acting_steward_id()
    am_id, a_role = _staff_audit_actor()
    # Recorded before the row is written, because write_audit records where the
    # slot sits NOW and the move has already been applied above.
    write_audit("move", slot.id, am_id, a_role, subject_member_id=slot.member_id,
                detail="Moved from " + moved_from)
    db.session.commit()

    # No email for a pool rink: its players keep their date and session and are
    # not placed on a rink. On the anchor slot the partners are every player of
    # the event, and moving any other rink of it would email nobody.
    if is_batch_pool:
        return jsonify({"ok": True, "target_date": target_date_str,
                        "steward_elevation_ms": steward_elevation_remaining_ms()})

    _send_moved_emails(slot, old_rink_number, old_session_time, old_date)

    # No grid payload on this one, so the elevation clock travels on its own.
    resp = {"ok": True, "target_date": target_date_str,
            "steward_elevation_ms": steward_elevation_remaining_ms()}
    if reallocation_occurred:
        resp["warning"] = "Rinks were reallocated to accommodate the move."
    return jsonify(resp)


def _send_moved_emails(slot, old_rink_number, old_session_time, old_date):
    """Tell the booker, partners and opponents that staff moved the booking.
    Called after the commit, by the grid move and the rink swap."""
    from app.email import send_slot_moved_notification
    from app.booking.routes import _active_opponent_members
    if current_user.is_admin:
        moved_by_role, moved_by_name = "Admin", current_user.name
    elif current_user.is_authenticated:
        moved_by_role, moved_by_name = "Steward", current_user.name
    else:
        from app.utils import SESSION_STEWARD_ID_ELEVATED
        _ks = Steward.query.get(session.get(SESSION_STEWARD_ID_ELEVATED))
        moved_by_role, moved_by_name = "Steward", (_ks.name if _ks else "Steward")
    notified_ids = set()
    if slot.member:
        send_slot_moved_notification(slot.member, slot, old_rink_number, old_session_time, old_date,
                                     moved_by_name, moved_by_role, "your booking")
        notified_ids.add(slot.member.id)
    active_partners = (SlotPartner.query
                       .options(joinedload(SlotPartner.member))
                       .filter_by(slot_id=slot.id)
                       .filter(SlotPartner.withdrawn_at.is_(None))
                       .all())
    for sp in active_partners:
        if sp.member and sp.member.id not in notified_ids:
            send_slot_moved_notification(sp.member, slot, old_rink_number, old_session_time, old_date,
                                         moved_by_name, moved_by_role, "a booking you are a partner in")
            notified_ids.add(sp.member.id)
    for om in _active_opponent_members(slot.id):
        if om.id not in notified_ids:
            send_slot_moved_notification(om, slot, old_rink_number, old_session_time, old_date,
                                         moved_by_name, moved_by_role, "a competition booking that named you as an opponent")
            notified_ids.add(om.id)


class _SwapRefused(Exception):
    """A swap the rules do not allow; the message is shown to the steward."""


def _swap_plan(slot, other_rink_id):
    """Work out a rink swap, or raise _SwapRefused.

    A swap exchanges two single bookings in one session, or a double and whatever
    is on the other rink for both its sessions: a double starting in the same
    session, or any mix of singles and free rinks. Nothing else is touched: a
    double or longer booking anywhere else in those sessions refuses the swap.
    Nobody changes date or session, so no player can be double-booked.

    Returns (moves, primaries): moves is [(slot, to_rink_id)] for every row that
    changes rink, continuations included; primaries is [(slot, from_rink, to_rink,
    session_times)] for each booking moved, in the order shown to the steward.
    """
    from app.main.routes import _get_session_times

    cfg = current_app.config["APP_CONFIG"]
    pool_type_keys = {k for k, v in cfg["BOOKING_TYPES"].items() if v.get("pool_booking")}
    d, st = slot.date, slot.session_time
    rink_a = slot.rink_id
    if other_rink_id == rink_a:
        raise _SwapRefused("Choose a booking on another rink.")
    rink_b = db.session.get(Rink, other_rink_id)
    if not rink_b or not rink_b.active:
        raise _SwapRefused("Rink not found.")
    rink_a_num = slot.rink.number if slot.rink else "?"
    rink_num = {rink_a: rink_a_num, rink_b.id: rink_b.number}

    def at(session_time, rink_id):
        return Slot.query.filter(
            Slot.date == d, Slot.session_time == session_time,
            Slot.rink_id == rink_id, Slot.cancelled_at.is_(None),
        ).first()

    def continuations(s):
        return (Slot.query.filter_by(primary_slot_id=s.id)
                .filter(Slot.cancelled_at.is_(None)).all())

    def check_movable(s):
        if s.booking_type_key == "closed":
            raise _SwapRefused(
                f"Rink {rink_num[s.rink_id]} is closed at that time. A closed rink cannot be swapped.")

    sts = _get_session_times(d)
    idx = sts.index(st) if st in sts else -1
    next_st = sts[idx + 1] if 0 <= idx < len(sts) - 1 else None

    other = at(st, rink_b.id)
    if other is not None and other.is_double_continuation:
        raise _SwapRefused(
            f"Rink {rink_b.number} holds the second half of a double in this session. "
            f"Swap the double from its first session.")

    # Length of each booking tapped: 1 (single) or 2 (double, both halves on its rink
    # in the next session). Longer, or a split double, is refused.
    def length(s):
        conts = continuations(s)
        if not conts:
            return 1
        if len(conts) > 1:
            raise _SwapRefused("A booking of more than two sessions cannot be swapped.")
        c = conts[0]
        if c.rink_id != s.rink_id or c.session_time != next_st or c.date != s.date:
            raise _SwapRefused(
                "The two halves of this double are on different rinks. Move them back "
                "together before swapping.")
        return 2

    tapped = [slot] + ([other] if other is not None else [])
    for s in tapped:
        check_movable(s)
    len_a = length(slot)
    len_b = length(other) if other is not None else 1

    if other is not None and slot.booking_type_key in pool_type_keys \
            and other.booking_type_key == slot.booking_type_key \
            and other.batch_id == slot.batch_id:
        raise _SwapRefused(
            f"Both rinks belong to the same {slot.booking_type_display_name}. "
            f"Swapping them changes nothing.")

    span = max(len_a, len_b)
    if span == 1 and other is None:
        raise _SwapRefused("Rink {} is free. Use Move to take a single booking to a free rink.".format(rink_b.number))

    moves = []
    primaries = []
    for s in tapped:
        to = rink_b.id if s.rink_id == rink_a else rink_a
        moves.append((s, to))
    conts_moving = {}
    for s in tapped:
        for c in continuations(s):
            conts_moving[c.id] = s
            moves.append((c, rink_b.id if c.rink_id == rink_a else rink_a))

    second = []
    if span == 2:
        for rink_id in (rink_a, rink_b.id):
            s2 = at(next_st, rink_id)
            if s2 is None or s2.id in conts_moving:
                continue
            if s2.is_double_continuation or continuations(s2):
                raise _SwapRefused(
                    f"Rink {rink_num[rink_id]} has another double session in the second "
                    f"session. Only one double can be swapped at a time.")
            check_movable(s2)
            to = rink_b.id if rink_id == rink_a else rink_a
            moves.append((s2, to))
            second.append((s2, rink_id, to))

    for s in tapped:
        n = 2 if any(v is s for v in conts_moving.values()) else 1
        session_times = sts[idx:idx + n] if idx >= 0 else [s.session_time]
        primaries.append((s, s.rink_id, rink_b.id if s.rink_id == rink_a else rink_a, session_times))
    for s2, frm, to in second:
        primaries.append((s2, frm, to, [next_st]))
    return moves, primaries


def _swap_label(s):
    """A booking as the swap confirmation names it: "Roll-up (J Smith)"."""
    name = s.member.name if s.member else (s.line1 or "")
    kind = s.booking_type_display_name
    return f"{kind} ({name})" if name and name != kind else kind


@bp.route("/slots/grid-swap", methods=["POST"])
@_staff_required
def slots_grid_swap():
    """Swap the rinks of two bookings in the same session (JSON endpoint).

    Called twice: without "confirm" it returns what would move, for the steward
    to read; with "confirm" and the slot ids it was shown, it makes the swap, or
    refuses if the grid has changed since. No reallocation, no freeze: a steward
    swap is a deliberate choice with both bookings in view, mostly on the day.
    """
    from app.main.routes import _format_session_time
    from app.booking.routes import _is_closed_to_actor

    data          = request.get_json() or {}
    slot_id       = data.get("slot_id")
    other_rink_id = data.get("rink_id")
    session_time  = data.get("session_time")
    date_str      = data.get("date", "")
    confirm       = bool(data.get("confirm"))

    try:
        target_date = date_type.fromisoformat(date_str)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Invalid date."})
    if not isinstance(session_time, int) or not isinstance(other_rink_id, int):
        return jsonify({"ok": False, "error": "Invalid parameters."})

    slot = Slot.query.options(joinedload(Slot.rink)).get(slot_id)
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Booking not found."})
    if slot.is_double_continuation:
        return jsonify({"ok": False, "error": "Swap the double from its first session."})
    if slot.date != target_date or slot.session_time != session_time:
        return jsonify({"ok": False, "error": "A swap is between two rinks in the same session."})
    if _is_closed_to_actor(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "That day has passed."})

    try:
        moves, primaries = _swap_plan(slot, other_rink_id)
    except _SwapRefused as e:
        return jsonify({"ok": False, "error": str(e)})

    plan_ids = sorted(s.id for s, _ in moves)
    rink_numbers = {r.id: r.number for r in Rink.query.all()}

    if not confirm:
        lines = []
        for s, frm, to, times in primaries:
            when = " and ".join(_format_session_time(t) for t in times)
            lines.append(f"{_swap_label(s)}, {when}: Rink {rink_numbers.get(frm, '?')} to Rink {rink_numbers.get(to, '?')}")
        return jsonify({"ok": True, "moves": lines, "plan": plan_ids,
                        "steward_elevation_ms": steward_elevation_remaining_ms()})

    if sorted(data.get("plan") or []) != plan_ids:
        return jsonify({"ok": False, "error": "The grid has changed. Cancel and try again."})

    # One active booking per rink per session (uq_active_slot): lift every row
    # out of the index, re-rink them, and put them back, as slots_grid_move does.
    now = _now()
    for s, _ in moves:
        s.cancelled_at = now
    db.session.flush()
    for s, to in moves:
        s.rink_id = to
    db.session.flush()
    for s, _ in moves:
        s.cancelled_at = None
    db.session.flush()

    am_id, a_role = _staff_audit_actor()
    steward_id = _acting_steward_id()
    emails = []
    for s, frm, to, times in primaries:
        if s.batch_id is not None:
            s.modified_at = now
            s.modified_by = steward_id
        old_rink_number = rink_numbers.get(frm, "?")
        write_audit("move", s.id, am_id, a_role, subject_member_id=s.member_id,
                    detail="Rink swap. Moved from " + format_slot_position(s.date, s.session_time, old_rink_number))
        emails.append((s, old_rink_number))
    db.session.commit()

    # No email for a pool rink, as for a move: its players are not placed on a rink.
    cfg = current_app.config["APP_CONFIG"]
    pool_type_keys = {k for k, v in cfg["BOOKING_TYPES"].items() if v.get("pool_booking")}
    for s, old_rink_number in emails:
        if s.booking_type_key in pool_type_keys:
            continue
        _send_moved_emails(s, old_rink_number, s.session_time, s.date)

    return jsonify({"ok": True, "target_date": date_str,
                    "steward_elevation_ms": steward_elevation_remaining_ms()})


@bp.route("/close-rink", methods=["POST"])
@_staff_required
def close_rink():
    """Create a Closed slot to block a free rink (staff only)."""
    from app.booking.routes import _fresh_grid, _snapshot_bt

    data         = request.get_json() or {}
    date_str     = data.get("date", "")
    session_time = data.get("session_time")
    rink_id      = data.get("rink_id")

    try:
        target_date = date_type.fromisoformat(date_str)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Invalid date."})

    if not isinstance(session_time, int) or not rink_id:
        return jsonify({"ok": False, "error": "Invalid parameters."})
    bad = _slot_session_error(target_date, session_time)
    if bad:
        return jsonify({"ok": False, "error": bad})

    rink = db.session.get(Rink, rink_id)
    if not rink or not rink.active:
        return jsonify({"ok": False, "error": "Rink not found."})

    conflict = Slot.query.filter(
        Slot.date == target_date,
        Slot.session_time == session_time,
        Slot.rink_id == rink_id,
        Slot.cancelled_at.is_(None),
    ).first()
    if conflict:
        return jsonify({"ok": False, "error": f"Rink {rink.number} is not free for that session."})

    cfg    = current_app.config["APP_CONFIG"]
    bt_cfg = cfg["BOOKING_TYPES"].get("closed")
    if not bt_cfg:
        return jsonify({"ok": False, "error": "Closed booking type not configured."})

    from app.models import Steward
    u          = current_user._get_current_object()
    steward_id = _acting_steward_id()

    now  = _now()
    slot = Slot(
        date=target_date,
        session_time=session_time,
        rink_id=rink_id,
        **_snapshot_bt(bt_cfg),
        member_id=None,
        created_by_role="staff",
        created_by_steward_id=steward_id,
        created_at=now,
        status="confirmed",
    )
    db.session.add(slot)
    db.session.flush()
    am_id, a_role = _staff_audit_actor()
    write_audit("book", slot.id, am_id, a_role)
    db.session.commit()

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


_MAX_OTHER_LINE_LEN = 100


def _clean_other_lines(data):
    """Validate/normalise the three free-text lines for an Other slot.

    Returns (line1, line2, line3, error). line1 is required; lines 2-3 are
    optional and become None when blank. Each line is capped at
    _MAX_OTHER_LINE_LEN characters.
    """
    def _clean(v):
        return (v or "").strip()

    l1, l2, l3 = _clean(data.get("line1")), _clean(data.get("line2")), _clean(data.get("line3"))
    if not l1:
        return None, None, None, "Please enter at least the first line."
    for v in (l1, l2, l3):
        if len(v) > _MAX_OTHER_LINE_LEN:
            return None, None, None, f"Each line must be {_MAX_OTHER_LINE_LEN} characters or fewer."
    return l1, (l2 or None), (l3 or None), None


def _clean_calendar(data):
    """The club calendar tick and start time of an Other booking, from the
    staff form. Returns (on_calendar, calendar_time, error)."""
    from app.calendar import parse_time
    t, err = parse_time(data.get("calendar_time"))
    if err:
        return False, None, "The start time is not a time. Type it as 10:00, 1000 or 6:15pm, or leave it empty."
    return bool(data.get("on_calendar")), t, None


@bp.route("/book-other", methods=["POST"])
@_staff_required
def book_other():
    """Create a member-less Other slot on a free rink, with staff-entered text (staff only)."""
    from app.booking.routes import _fresh_grid, _snapshot_bt

    data         = request.get_json() or {}
    date_str     = data.get("date", "")
    session_time = data.get("session_time")
    rink_id      = data.get("rink_id")

    try:
        target_date = date_type.fromisoformat(date_str)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Invalid date."})

    if not isinstance(session_time, int) or not rink_id:
        return jsonify({"ok": False, "error": "Invalid parameters."})
    bad = _slot_session_error(target_date, session_time)
    if bad:
        return jsonify({"ok": False, "error": bad})

    line1, line2, line3, err = _clean_other_lines(data)
    if err:
        return jsonify({"ok": False, "error": err})
    on_calendar, calendar_time, err = _clean_calendar(data)
    if err:
        return jsonify({"ok": False, "error": err})

    rink = db.session.get(Rink, rink_id)
    if not rink or not rink.active:
        return jsonify({"ok": False, "error": "Rink not found."})

    conflict = Slot.query.filter(
        Slot.date == target_date,
        Slot.session_time == session_time,
        Slot.rink_id == rink_id,
        Slot.cancelled_at.is_(None),
    ).first()
    if conflict:
        return jsonify({"ok": False, "error": f"Rink {rink.number} is not free for that session."})

    cfg    = current_app.config["APP_CONFIG"]
    bt_cfg = cfg["BOOKING_TYPES"].get("other")
    if not bt_cfg:
        return jsonify({"ok": False, "error": "Other booking type not configured."})

    from app.models import Steward
    u          = current_user._get_current_object()
    steward_id = _acting_steward_id()

    now  = _now()
    slot = Slot(
        date=target_date,
        session_time=session_time,
        rink_id=rink_id,
        **_snapshot_bt(bt_cfg),
        member_id=None,
        line1=line1,
        line2=line2,
        line3=line3,
        on_calendar=on_calendar,
        calendar_time=calendar_time,
        created_by_role="staff",
        created_by_steward_id=steward_id,
        created_at=now,
        status="confirmed",
    )
    db.session.add(slot)
    db.session.flush()
    am_id, a_role = _staff_audit_actor()
    write_audit("book", slot.id, am_id, a_role)
    db.session.commit()

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


@bp.route("/edit-other-text", methods=["POST"])
@_staff_required
def edit_other_text():
    """Edit the three free-text lines of an existing Other slot in place, and
    its club calendar tick and start time (staff only)."""
    from app.booking.routes import _fresh_grid

    data    = request.get_json() or {}
    slot_id = data.get("slot_id")

    slot = db.session.get(Slot, slot_id) if slot_id else None
    if not slot or slot.cancelled_at is not None:
        return jsonify({"ok": False, "error": "Slot not found."})
    if slot.booking_type_key != "other":
        return jsonify({"ok": False, "error": "Only Other bookings have editable text."})

    line1, line2, line3, err = _clean_other_lines(data)
    if err:
        return jsonify({"ok": False, "error": err})
    on_calendar, calendar_time, err = _clean_calendar(data)
    if err:
        return jsonify({"ok": False, "error": err})

    slot.line1 = line1
    slot.line2 = line2
    slot.line3 = line3
    slot.on_calendar   = on_calendar
    slot.calendar_time = calendar_time
    # Mark as manually changed so a batch-loaded Other shows "Modified since
    # upload" and is flagged if its batch is re-uploaded (mirrors grid-move).
    slot.modified_at = _now()
    am_id, a_role = _staff_audit_actor()
    write_audit("edit", slot.id, am_id, a_role)
    db.session.commit()

    return jsonify({"ok": True, "grid_data": _fresh_grid(slot.date.isoformat())})


@bp.route("/cancel-slot", methods=["POST"])
@_staff_required
def cancel_slot():
    """Cancel any single slot from the grid panel (staff only)."""
    from app.booking.routes import _fresh_grid, _is_closed_to_actor
    from app.email import send_staff_cancellation, send_slot_cancelled_to_participant

    data     = request.get_json() or {}
    slot_id  = data.get("slot_id")
    date_str = data.get("date", "")
    reason   = (data.get("reason") or "").strip() or None

    slot = Slot.query.options(
        joinedload(Slot.rink),
        joinedload(Slot.member),
    ).filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})
    # Any of today's bookings, played or not: a no-show is cancelled on the day.
    if _is_closed_to_actor(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "That day has passed."})

    # Same pool guard as slot management's cancel: refuse if the surviving rinks
    # can't hold the pool's participants; otherwise keep the participants (moved
    # onto a surviving rink) and cancel just the rink.
    cfg = current_app.config["APP_CONFIG"]
    pool_error, pool_retained = _pool_single_cancel_guard(slot, cfg)
    if pool_error:
        return jsonify({"ok": False, "error": pool_error})

    if current_user.is_admin:
        role, staff_name, staff_email = "Admin", current_user.name, None
    elif current_user.is_authenticated:
        role, staff_name, staff_email = "Steward", current_user.name, current_user.email
    else:
        # Kiosk: steward identified by PIN elevation, no browser login
        _kiosk_steward = Steward.query.get(session.get(SESSION_STEWARD_ID_ELEVATED))
        role       = "Steward"
        staff_name = _kiosk_steward.name  if _kiosk_steward else "Steward"
        staff_email = _kiosk_steward.email if _kiosk_steward else None

    from app.booking.routes import _active_opponent_members
    active_partners = (
        SlotPartner.query
        .options(joinedload(SlotPartner.member))
        .filter_by(slot_id=slot.id)
        .filter(SlotPartner.withdrawn_at.is_(None))
        .all()
    )
    opponent_members = _active_opponent_members(slot.id)

    now = _now()
    slot.cancelled_at = now
    slot.status = "cancelled"
    for cont in Slot.query.filter_by(primary_slot_id=slot.id).filter(Slot.cancelled_at.is_(None)).all():
        cont.cancelled_at = now
        cont.status = "cancelled"
    # Cancelling a continuation directly leaves the primary a "double" with no
    # second half: the member's card still reads x2 while the second session is
    # free for someone else to book, so they arrive for their second hour and
    # find another booking on the rink. The member cancel path already resets
    # this (booking/routes.py); the staff paths did not, and it is reachable —
    # the mobile card layout opens continuation cards even though the desktop
    # grid does not, and the stewards were trained on tablets.
    if slot.is_double_continuation and slot.primary_slot_id:
        primary = Slot.query.filter_by(id=slot.primary_slot_id).first()
        if primary and not primary.cancelled_at:
            primary.is_double_session = False
    group_after_slot_departure(slot)
    am_id, a_role = _staff_audit_actor()
    write_audit("cancel", slot.id, am_id, a_role, subject_member_id=slot.member_id)
    db.session.commit()

    if slot.member:
        send_staff_cancellation(slot.member, slot, staff_name, role, staff_email, reason=reason)
    bt_cfg = cfg["BOOKING_TYPES"].get(slot.booking_type_key, {})
    # Pool types set notify_participant_on_cancel = false because rink-count
    # changes don't concern the participants — but cancelling a pool's LAST rink
    # ends the event, and everyone signed up must hear about it (as they do when
    # slot management cancels a pool). A retained partial cancel has no partners
    # left on this slot, so the pool term never mis-fires.
    if bt_cfg.get("notify_participant_on_cancel") or (
        bt_cfg.get("pool_booking") and slot.batch_id is not None and not pool_retained
    ):
        notified = {slot.member_id} if slot.member_id else set()
        for sp in active_partners:
            if sp.member and sp.member.id not in notified:
                send_slot_cancelled_to_participant(sp.member, slot, staff_name, role, staff_email, reason=reason)
                notified.add(sp.member.id)
        for om in opponent_members:
            if om.id not in notified:
                send_slot_cancelled_to_participant(om, slot, staff_name, role, staff_email, reason=reason)
                notified.add(om.id)

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


@bp.route("/slots/provisional-hold", methods=["POST"])
@_staff_required
def slots_provisional_hold():
    """Put a hold on a member's provisional dates for one competition, or take it off.

    The hold belongs to the provisional group, so it covers every date the member
    has pencilled in for that competition. It is stored as the group having no
    confirmation deadline (expires_at NULL) — the state a staff proxy booking is
    created in — which the early-morning run passes over for the auto-cancel and
    for both reminder emails.
    """
    from app.booking.routes import _group_deadline_at, provisional_auto_cancel_enabled

    back = redirect(url_for("staff.slots", **_slot_filter_args()))
    if not provisional_auto_cancel_enabled():
        flash("Provisional bookings are not cancelled automatically, so there is nothing to hold.", "warning")
        return back

    slot  = Slot.query.get(request.form.get("slot_id", type=int) or 0)
    group = slot.slot_group if slot else None
    if (slot is None or slot.cancelled_at is not None or slot.status != "provisional"
            or group is None or group.status != "open"):
        flash("That booking is no longer provisional.", "warning")
        return back

    today  = get_today()
    active = [s for s in group.slots
              if s.cancelled_at is None and not s.is_double_continuation and s.date >= today]
    comp   = " — ".join(p for p in (slot.competition_category, slot.competition_format) if p)
    who    = slot.member.name if slot.member else "the member"
    dates  = "1 date" if len(active) == 1 else f"{len(active)} dates"
    actor_id, actor_role = _staff_audit_actor()

    if request.form.get("hold") == "1":
        if group.expires_at is None:
            flash("That booking is already on hold.", "info")
            return back
        group.expires_at = None
        detail  = "Provisional hold put on — not cancelled automatically, no reminders"
        message = (f"On hold: {who}'s provisional booking for {comp} ({dates}). "
                   "It will not be cancelled automatically and no reminders are sent.")
    else:
        if group.expires_at is not None:
            flash("That booking is not on hold.", "info")
            return back
        # The run cancels a date less than two days away and warns once, between
        # four and two days away. Inside three days the warning has no morning
        # left to go on, so the release is refused.
        if not active or min(s.date for s in active) < today + timedelta(days=3):
            flash("The hold cannot be taken off within three days of the first date. "
                  "Confirm the booking or cancel it.", "warning")
            return back
        group.expires_at    = _group_deadline_at([s.date for s in active], today)
        group.warnings_sent = None
        detail  = "Provisional hold taken off — confirmation deadline and auto-cancel apply again"
        message = (f"Hold taken off: {who}'s provisional booking for {comp} ({dates}). "
                   f"To be confirmed by {group.expires_at.strftime('%-d %b')}.")

    for s in active:
        write_audit("edit", s.id, actor_id, actor_role,
                    subject_member_id=s.member_id, detail=detail)
    db.session.commit()
    flash(message, "success")
    return back


def _slot_filter_args():
    """Carry current slot filter params through redirects."""
    args = {}
    for key in ("from_date", "to_date", "booking_type", "member", "status"):
        val = request.form.get(key) or request.args.get(key)
        if val:
            args[key] = val
    return args


# ---------------------------------------------------------------------------
# Admin lock / unlock
# ---------------------------------------------------------------------------

@bp.route("/lock")
@login_required
def lock():
    if not current_user.is_admin:
        return redirect(url_for("staff.index"))
    # Deliberately does NOT clear pending_uploads any more. It used to, to stop
    # an abandoned review blocking the next upload — but locking the screen is
    # not evidence that a review has been abandoned, and this is a screen lock,
    # not a logout: the admin types the PIN and carries straight on. On 20 Aug
    # 2026 the twenty-minute timer fired while a member-sync review was waiting
    # and deleted it with no message and no record, which to someone being
    # trained on the system reads as having done something wrong. Abandonment is
    # now decided by age, in the daily task's _prune_pending_uploads.
    session["admin_locked"] = True
    # Back to where the lock was pressed, but only on this site: a link from
    # another site to /staff/lock must not send the unlocked admin there.
    from urllib.parse import urlsplit
    ref = request.referrer or ""
    parts = urlsplit(ref)
    same_site = parts.scheme in ("http", "https") and parts.netloc.lower() == request.host.lower()
    session["admin_lock_return_url"] = ref if same_site else url_for("staff.index")
    return redirect(url_for("staff.locked"))


@bp.route("/locked")
@login_required
def locked():
    if not current_user.is_admin:
        return redirect(url_for("staff.index"))
    if not session.get("admin_locked"):
        return redirect(url_for("staff.index"))
    return render_template("staff/locked.html")


@bp.route("/unlock", methods=["POST"])
@login_required
def unlock():
    if not current_user.is_admin:
        return redirect(url_for("staff.index"))
    from flask_login import logout_user
    from app.auth.routes import record_login_attempt, login_failures_since
    from app.models import LoginAttempt
    from app.utils import get_client_ip, get_login_cooldown_minutes, get_admin_unlock_max_failures
    cfg = current_app.config["APP_CONFIG"]
    ip  = get_client_ip()
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=get_login_cooldown_minutes())
    limit  = get_admin_unlock_max_failures()

    def _back_to_password():
        # The ADMIN_PIN is the whole credential here, so its guesses are
        # counted in the database, where a copied session cookie cannot reset
        # them. At the limit the admin is logged out; the password login clears
        # the count.
        current_app.logger.warning(f"Admin unlock throttle: logged out, IP {ip}")
        session.pop("admin_locked", None)
        session.pop("admin_lock_return_url", None)
        logout_user()
        flash("Too many incorrect PINs. Log in again with the admin password.", "danger")
        return redirect(url_for("auth.login"))

    if login_failures_since(cutoff, "unlock", admin=True) >= limit:
        return _back_to_password()

    entered = request.form.get("pin", "").strip()
    if entered == cfg["ADMIN_PIN"]:
        LoginAttempt.query.filter(LoginAttempt.kind == "unlock",
                                  LoginAttempt.success.is_(False)).delete(synchronize_session=False)
        record_login_attempt("unlock", None, True, ip, success=True)
        return_url = session.pop("admin_lock_return_url", url_for("staff.index"))
        session.pop("admin_locked", None)
        return redirect(return_url)
    record_login_attempt("unlock", None, True, ip, success=False)
    if login_failures_since(cutoff, "unlock", admin=True) >= limit:
        return _back_to_password()
    return render_template("staff/locked.html", unlock_error="Incorrect PIN — try again.")


@bp.route("/batches")
@_admin_required
def batches():
    from flask import current_app
    cfg = current_app.config["APP_CONFIG"]

    from app.staff.workbook import WORKBOOK_TYPES
    booking_types = cfg["BOOKING_TYPES"]
    workbook_types = [(k, t) for k, t in WORKBOOK_TYPES if k in booking_types]

    active_batches = Batch.query.filter_by(removed_at=None).order_by(Batch.uploaded_at.desc()).all()
    batches_data = []
    for batch in active_batches:
        active_slots = [s for s in batch.slots if s.cancelled_at is None]
        bt_display = active_slots[0].booking_type_display_name if active_slots else None
        batches_data.append({
            "id":          batch.id,
            "batch_id":    batch.batch_id,
            "uploaded_at": batch.uploaded_at,
            "slot_count":  len(active_slots),
            "booking_type": bt_display,
        })

    pending = _get_pending("batch_upload")
    if pending:
        payload = json.loads(pending.payload)
        if payload.get("kind") == "workbook":
            return render_template(
                "staff/panel.html",
                active_section="batches",
                workbook_types=workbook_types,
                batches_data=batches_data,
                workbook_review=payload,
                pending_since=pending.created_at,
                show_diff=True,
            )
        return render_template(
            "staff/panel.html",
            active_section="batches",
            workbook_types=workbook_types,
            batches_data=batches_data,
            diff=payload["diff"],
            anomalies=payload.get("anomalies", []),
            late_finish_notes=payload.get("late_finish_notes", []),
            batch_id_str=payload["batch_id_str"],
            booking_type_display=booking_types.get(payload["booking_type_key"], {}).get("display_name", ""),
            is_new_batch=payload["is_new_batch"],
            is_league=payload.get("is_league", False),
            is_ladder=payload.get("is_ladder", False),
            pool_events=payload.get("pool_events", []),
            pending_since=pending.created_at,
            show_diff=True,
        )

    return render_template(
        "staff/panel.html",
        active_section="batches",
        workbook_types=workbook_types,
        batches_data=batches_data,
        league_card=booking_types.get("league"),
    )


@bp.route("/stewards")
@_admin_required
def stewards():
    # By surname, matching the kiosk steward picker. The name is one string, so
    # ordering it in SQL orders by forename. Sort on the same name the page
    # PRINTS — the linked member's current one, falling back to the copy taken
    # when the steward record was made — or a member renamed by a sync sorts
    # under the name they no longer show.
    all_stewards = sorted(
        Steward.query.options(joinedload(Steward.member)).all(),
        key=lambda s: surname_sort_key(s.member.name if s.member else s.name),
    )
    active_stewards   = [s for s in all_stewards if s.active]
    inactive_stewards = [s for s in all_stewards if not s.active]
    linked_ids = {s.member_id for s in active_stewards if s.member_id}
    # By surname, as the steward lists above. This feeds the Add steward search
    # box, which shows the first 25 matches — so the order decides which 25.
    available_members = sorted(
        Member.query
        .filter(Member.active == True)
        .filter(~Member.id.in_(linked_ids) if linked_ids else True)
        .all(),
        key=lambda m: surname_sort_key(m.name),
    )
    available_members_json = [
        {"id": m.id, "name": m.name, "email": m.email or ""}
        for m in available_members
    ]
    return render_template(
        "staff/panel.html",
        active_section="stewards",
        active_stewards=active_stewards,
        inactive_stewards=inactive_stewards,
        available_members=available_members,
        available_members_json=available_members_json,
    )


@bp.route("/stewards/add", methods=["POST"])
@_admin_required
def steward_add():
    member_id = request.form.get("member_id", type=int)
    pin       = request.form.get("pin", "").strip()

    if not member_id:
        flash("Please select a member.", "danger")
        return redirect(url_for("staff.stewards"))
    member = Member.query.get(member_id)
    if not member or not member.active:
        flash("Member not found or inactive.", "danger")
        return redirect(url_for("staff.stewards"))
    if Steward.query.filter_by(member_id=member_id, active=True).first():
        flash(f"{member.name} is already an active steward.", "danger")
        return redirect(url_for("staff.stewards"))
    pin_error = _validate_steward_pin(pin)
    if pin_error:
        flash(pin_error, "danger")
        return redirect(url_for("staff.stewards"))

    s = Steward(
        member_id=member_id,
        name=member.name,
        email=member.email,
        active=True,
        created_at=datetime.now(timezone.utc),
    )
    s.set_pin(pin)
    db.session.add(s)
    db.session.commit()
    flash(f"Steward {member.name!r} added.", "success")
    return redirect(url_for("staff.stewards"))


@bp.route("/stewards/<int:steward_id>/deactivate", methods=["POST"])
@_admin_required
def steward_deactivate(steward_id):
    s = Steward.query.get_or_404(steward_id)
    s.active = False
    db.session.commit()
    flash(f"{s.name} has been deactivated.", "success")
    return redirect(url_for("staff.stewards"))


@bp.route("/stewards/<int:steward_id>/reactivate", methods=["POST"])
@_admin_required
def steward_reactivate(steward_id):
    s = Steward.query.get_or_404(steward_id)
    # The same tests as steward_add: an active member, and no other active
    # steward row (a second row would be a second PIN).
    member = db.session.get(Member, s.member_id) if s.member_id else None
    if member is None or not member.active:
        flash(f"{s.name} is no longer an active member, so cannot be a steward.", "danger")
        return redirect(url_for("staff.stewards"))
    if Steward.query.filter(Steward.member_id == s.member_id, Steward.active.is_(True),
                            Steward.id != s.id).first():
        flash(f"{s.name} is already an active steward.", "danger")
        return redirect(url_for("staff.stewards"))
    s.active = True
    db.session.commit()
    flash(f"{s.name} has been reactivated.", "success")
    return redirect(url_for("staff.stewards"))


@bp.route("/stewards/<int:steward_id>/set-pin", methods=["POST"])
@_admin_required
def steward_set_pin(steward_id):
    s   = Steward.query.get_or_404(steward_id)
    pin = request.form.get("pin", "").strip()
    pin_error = _validate_steward_pin(pin)
    if pin_error:
        flash(pin_error, "danger")
    else:
        s.set_pin(pin)
        db.session.commit()
        flash(f"PIN updated for {s.name}.", "success")
    return redirect(url_for("staff.stewards"))


# ---------------------------------------------------------------------------
# Competition types (admin only)
#
# Slots snapshot the competition category and format as strings, so a type can be
# renamed without corrupting history — but the *lookup* by (category, format) is how
# the booking code finds how many partners a slot needs and how many sessions it must
# run for. A rename orphans that lookup for any live booking, and it fails silently:
# CompetitionType.query.filter_by(...).first() returns None and the caller concludes
# "no partners required". So renames are blocked while live bookings reference the
# type. Changing team_size or sessions_required is allowed — the lookup still
# resolves, only the answer changes — but the admin is told how many live bookings
# are affected before they do it.
# ---------------------------------------------------------------------------

_SESSIONS_CHOICES = {0: "Member chooses", 1: "1 session", 2: "2 sessions"}
_NOTE_MAX_LEN = 200


def _live_competition_counts():
    """Return {(category, format): count} of live bookings per competition type.

    Live = not cancelled, and today or later. Past bookings are excluded: nothing
    reads the competition type of a played game, so they cannot be broken by an edit.
    """
    rows = (
        db.session.query(
            Slot.competition_category, Slot.competition_format, db.func.count(Slot.id)
        )
        .filter(
            Slot.booking_type_key == "competition",
            Slot.cancelled_at.is_(None),
            Slot.date >= get_today(),
        )
        .group_by(Slot.competition_category, Slot.competition_format)
        .all()
    )
    return {(cat, fmt): n for cat, fmt, n in rows if cat and fmt}


def _validate_competition_fields(category, format_, team_size, sessions_required, note,
                                 exclude_id=None):
    """Return an error message, or None if the values are usable."""
    if not category or not format_:
        return "Category and format are both required."
    if len(category) > 60 or len(format_) > 60:
        return "Category and format must be 60 characters or fewer."

    # Duplicates must be rejected against INACTIVE rows too: the booking code looks a
    # type up by (category, format) with .first(), so a second row with the same key
    # would be shadowed and its settings silently ignored.
    clash = CompetitionType.query.filter_by(category=category, format=format_)
    if exclude_id is not None:
        clash = clash.filter(CompetitionType.id != exclude_id)
    if clash.first():
        return f"{category} / {format_} already exists."

    if team_size not in (1, 2, 3, 4):
        return "Team size must be 1 (Singles), 2 (Pairs), 3 (Triples) or 4 (Fours)."
    if sessions_required not in (0, 1, 2):
        return "Sessions must be 1, 2, or 'member chooses'."
    if note and len(note) > _NOTE_MAX_LEN:
        return f"The note must be {_NOTE_MAX_LEN} characters or fewer."
    return None


@bp.route("/competition-types")
@_admin_required
def competition_types():
    all_types = CompetitionType.query.order_by(
        CompetitionType.category, CompetitionType.format
    ).all()
    live_counts = _live_competition_counts()

    by_category = {}
    for ct in all_types:
        by_category.setdefault(ct.category, []).append({
            "id":                ct.id,
            "category":          ct.category,
            "format":            ct.format,
            "team_size":         ct.team_size,
            "sessions_required": ct.sessions_required,
            "note":              ct.note or "",
            "active":            ct.active,
            "live_bookings":     live_counts.get((ct.category, ct.format), 0),
        })

    # Types the committee has not yet ruled on. Surfaced at the top of the page rather
    # than left to be spotted in a 61-row table — "member chooses" is a legitimate
    # answer, so nothing else would ever draw attention to the ones that are merely
    # undecided.
    undecided = [
        t for rows in by_category.values() for t in rows
        if t["active"] and t["sessions_required"] == 0
    ]

    return render_template(
        "staff/panel.html",
        active_section="competition_types",
        competition_by_category=dict(sorted(by_category.items())),
        competition_undecided=sorted(undecided, key=lambda t: (t["category"], t["format"])),
        competition_active_count=sum(1 for t in all_types if t.active),
        sessions_choices=_SESSIONS_CHOICES,
        note_max_len=_NOTE_MAX_LEN,
    )


@bp.route("/competition-types/download")
@_admin_required
def competition_types_download():
    """The active competition types as a CSV in config/competition_types.csv's
    format, so the seed file can be refreshed from the database by hand: download,
    remove the date from the name, drop it into config/ and commit. The database is
    authoritative once live and nothing writes back to config/, so this is the only
    route by which admin edits reach the seed.

    Inactive types are left out: a seed row is loaded as active, so including one
    would bring a retired competition back on a fresh database. Rows are in id
    order, which is the seed file's own order for everything it created.
    """
    import csv
    import io
    from flask import make_response
    from app.competition_types import HEADER

    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(HEADER)
    for ct in CompetitionType.query.filter_by(active=True).order_by(CompetitionType.id).all():
        writer.writerow([ct.category, ct.format, ct.team_size, ct.sessions_required, ct.note or ""])

    filename = f"competition_types_{get_today().isoformat()}.csv"
    response = make_response(output.getvalue())
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    return response


@bp.route("/competition-types/add", methods=["POST"])
@_admin_required
def competition_type_add():
    category = request.form.get("category", "").strip()
    format_  = request.form.get("format", "").strip()
    note     = request.form.get("note", "").strip()
    team_size         = request.form.get("team_size", type=int)
    sessions_required = request.form.get("sessions_required", type=int)

    error = _validate_competition_fields(category, format_, team_size, sessions_required, note)
    if error:
        flash(error, "danger")
        return redirect(url_for("staff.competition_types"))

    db.session.add(CompetitionType(
        category=category, format=format_, team_size=team_size,
        sessions_required=sessions_required, note=note,
        created_at=datetime.now(timezone.utc), active=True,
    ))
    db.session.commit()
    flash(f"Competition type {category} / {format_} added.", "success")
    return redirect(url_for("staff.competition_types"))


@bp.route("/competition-types/<int:type_id>/edit", methods=["POST"])
@_admin_required
def competition_type_edit(type_id):
    ct = CompetitionType.query.get_or_404(type_id)

    category = request.form.get("category", "").strip()
    format_  = request.form.get("format", "").strip()
    note     = request.form.get("note", "").strip()
    team_size         = request.form.get("team_size", type=int)
    sessions_required = request.form.get("sessions_required", type=int)

    error = _validate_competition_fields(category, format_, team_size, sessions_required,
                                         note, exclude_id=ct.id)
    if error:
        flash(error, "danger")
        return redirect(url_for("staff.competition_types"))

    renamed = (category != ct.category or format_ != ct.format)
    if renamed:
        live = _live_competition_counts().get((ct.category, ct.format), 0)
        if live:
            flash(
                f"{ct.category} / {ct.format} cannot be renamed — {live} live "
                f"booking{'s' if live != 1 else ''} still refer to it, and renaming it "
                "would detach them from their competition rules. Its other settings can "
                "still be changed. To retire it, deactivate it instead and add the new "
                "name separately.",
                "danger",
            )
            return redirect(url_for("staff.competition_types"))

    ct.category          = category
    ct.format            = format_
    ct.team_size         = team_size
    ct.sessions_required = sessions_required
    ct.note              = note
    db.session.commit()
    flash(f"Competition type {category} / {format_} updated.", "success")
    return redirect(url_for("staff.competition_types"))


@bp.route("/competition-types/<int:type_id>/deactivate", methods=["POST"])
@_admin_required
def competition_type_deactivate(type_id):
    ct = CompetitionType.query.get_or_404(type_id)
    # Deactivation removes the type from the booking panel but leaves existing bookings
    # alone — including their partner and session rules, which are still resolved by
    # (category, format) regardless of the active flag. That is why this is a soft flag
    # and there is no delete: a deleted type would silently strip the rules from every
    # booking still referring to it.
    ct.active = False
    db.session.commit()
    live = _live_competition_counts().get((ct.category, ct.format), 0)
    msg = f"{ct.category} / {ct.format} deactivated — members can no longer select it."
    if live:
        msg += (f" {live} existing booking{'s' if live != 1 else ''} "
                f"{'are' if live != 1 else 'is'} unaffected.")
    flash(msg, "success")
    return redirect(url_for("staff.competition_types"))


@bp.route("/competition-types/<int:type_id>/reactivate", methods=["POST"])
@_admin_required
def competition_type_reactivate(type_id):
    ct = CompetitionType.query.get_or_404(type_id)
    ct.active = True
    db.session.commit()
    flash(f"{ct.category} / {ct.format} reactivated.", "success")
    return redirect(url_for("staff.competition_types"))


def build_daily_sheet_context(sheet_date):
    """Build the template context for the steward daily sheet for one date.

    Shared by the /daily-sheet route and the off-site PDF snapshot
    (app/snapshot.py) so both render identical sheets from one source. Requires
    an app context. ``session_times_list`` is included so the snapshot can skip
    days with no session config (a blank sheet is not worth a page).
    """
    from app.main.routes import _get_session_times, _format_session_time

    session_times_list = _get_session_times(sheet_date)
    rinks = Rink.query.filter_by(active=True).order_by(Rink.number).all()

    slots = (
        Slot.query
        .filter_by(date=sheet_date)
        .filter(Slot.cancelled_at.is_(None))
        .options(
            joinedload(Slot.member),
            joinedload(Slot.rink),
            joinedload(Slot.partners).joinedload(SlotPartner.member),
            joinedload(Slot.opponents).joinedload(SlotOpponent.member),
        )
        .all()
    )

    slot_map    = {(s.session_time, s.rink_id): s for s in slots}
    slots_by_id = {s.id: s for s in slots}

    bt_cfg     = current_app.config["APP_CONFIG"]["BOOKING_TYPES"]
    # Pools members can JOIN. Mixed Drive and Friendly Match are pool_booking too,
    # but nobody joins them, so their count is always nought: the sheet printed
    # "0 players / 6 rinks" on every rink of a friendly and, worse, printed it
    # INSTEAD of the batch's own text — the format and the opposing club, which is
    # what the steward needs at the desk. Keyed on the flag rather than on the type
    # names, so it comes back by itself if members are ever allowed to join them.
    joining_pool_types = {k for k, v in bt_cfg.items()
                          if v.get("pool_booking") and v.get("pool_member_joining")}
    pool_info  = _daily_sheet_pool_info(slots, joining_pool_types, bt_cfg)

    # Sessions the closed-week map shuts on this date. Resolved through the one
    # resolver (app/closed_week.py) rather than re-derived here, or the sheet
    # could print CLOSED for a Sunday afternoon the grid is taking bookings for.
    mapped_closed_sessions = closed_sessions_for_date(sheet_date)

    cells = {
        (st, rink.id): _daily_sheet_cell(
            slot_map.get((st, rink.id)), slots_by_id, joining_pool_types, pool_info,
            mapped_closed=st in mapped_closed_sessions,
        )
        for st in session_times_list
        for rink in rinks
    }

    # The sheet is laid out SESSIONS_PER_PAGE sessions to an A4 page. Each page
    # is padded to that width with None placeholders so every page has identical
    # column widths — a page with fewer real sessions (e.g. page 2 with only
    # sessions 4 and 5) shows blank space where a further session would be,
    # rather than stretching its columns wider than page 1.
    SESSIONS_PER_PAGE = 3

    def _padded(sessions):
        sessions = list(sessions)
        return sessions + [None] * (SESSIONS_PER_PAGE - len(sessions))

    page1 = session_times_list[:SESSIONS_PER_PAGE]
    page2 = session_times_list[SESSIONS_PER_PAGE:SESSIONS_PER_PAGE * 2]

    # Only print page 2 if those later sessions hold a real booking. Closed
    # slots don't count: in summer whole afternoon sessions are closed, and a
    # sheet full of nothing but CLOSED is just wasted paper. (The grid still
    # shows every closed slot — this only governs whether page 2 prints.)
    page2_session_set = set(page2)
    page2_has_bookings = any(
        s.session_time in page2_session_set and s.booking_type_key != "closed"
        for s in slots
    )

    render_pages = [_padded(page1)]
    if page2 and page2_has_bookings:
        render_pages.append(_padded(page2))

    # "LATE FINISH" beside each rink whose booking runs on past the last session,
    # printed in the blank placeholder column that follows it (session 6 on a
    # five-session day), so the layout does not change. The placeholder is
    # marked "late" so the template can tell it from an ordinary blank one.
    from app.booking.late_finish import is_late_finish
    late_finish_rinks = {}
    if session_times_list:
        last = session_times_list[-1]
        for s in slots:
            if s.session_time == last and is_late_finish(s.late_finish_approval):
                late_finish_rinks[s.rink_id] = "LATE FINISH"
    if late_finish_rinks:
        for page in render_pages:
            if session_times_list[-1] in page and None in page:
                page[page.index(None)] = "late"

    return {
        "sheet_date": sheet_date,
        "date_display": sheet_date.strftime("%A %-d %B %Y"),
        "rinks": rinks,
        "render_pages": render_pages,
        "session_labels": {t: _format_session_time(t) for t in session_times_list},
        "cells": cells,
        "late_finish_rinks": late_finish_rinks,
        "session_times_list": session_times_list,
    }


@bp.route("/daily-sheet")
@_staff_required
def daily_sheet():
    date_str = request.args.get("date", "")
    try:
        sheet_date = date_type.fromisoformat(date_str)
    except ValueError:
        sheet_date = get_today()

    ctx = build_daily_sheet_context(sheet_date)
    return render_template("staff/daily_sheet.html", **ctx)


# ── Closed session maps (the closed-week map) ────────────────────────────────
#
# Admin edits the map here rather than in a config file or a flask command
# (decided 7 Aug 2026: "it needs a programmer, not a club official") — the whole point
# is to take work off admin, and routing every seasonal change through the
# PythonAnywhere console puts it straight back on the developer.
#
# Day NAMES throughout. The 0-6 weekday numbering is internal and admin never
# meets it.

_CW_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday",
            "Friday", "Saturday", "Sunday"]

# Short form for the timeline list, where the day is followed by its times and
# full names of different lengths pushed those times out of line.
_CW_DAYS_SHORT = [d[:3] for d in _CW_DAYS]

_CW_CLASH_SESSION_KEY = "closed_week_clashes"
_CW_NOTE_MAX_LEN = 60


def _cw_session_grid(for_date):
    """The session times to offer as columns for a map starting on for_date.

    Session times are themselves dated, so the columns follow the date — changing
    the starting date can change them.
    """
    from app.main.routes import _get_session_times, _format_session_time
    return [{"t": t, "label": _format_session_time(t)} for t in _get_session_times(for_date)]


def _cw_shape_rows(cells, session_grid):
    """Day-by-day view of a set of (weekday, session_time) cells, in day order."""
    from app.main.routes import _format_session_time
    by_day = {}
    for wd, st in cells:
        by_day.setdefault(wd, []).append(st)
    known = {c["t"] for c in session_grid}
    rows = []
    for wd in range(7):
        times = sorted(by_day.get(wd, []))
        if times:
            rows.append({
                "day":   _CW_DAYS_SHORT[wd],
                "times": [{"label": _format_session_time(t), "unknown": t not in known}
                          for t in times],
            })
    return rows


def _cw_map_view(m, today, next_from):
    """Template view of one map. next_from is the following map's start date, or None."""
    cells = {(c.weekday, c.session_time) for c in m.cells}
    grid  = _cw_session_grid(m.effective_from_date)
    if m.effective_from_date > today:
        status = "staged"
    elif next_from is not None and next_from <= today:
        status = "past"
    else:
        status = "in_force"
    return {
        "id":              m.id,
        "effective_from":  m.effective_from_date,
        "iso":             m.effective_from_date.isoformat(),
        "display":         m.effective_from_date.strftime("%a %-d %b %Y"),
        "note":            m.note or "",
        "status":          status,
        # Only a map that has not started may be changed: the past must keep
        # rendering as it actually was, so "change the week from here on" is an
        # Add dated today or later, which is one mechanism instead of two.
        "editable":        m.effective_from_date > today,
        "cell_keys":       {f"{wd}:{st}" for wd, st in cells},
        "shape_rows":      _cw_shape_rows(cells, grid),
        "session_grid":    grid,
        "cell_count":      len(cells),
        "until":           (next_from - timedelta(days=1)) if next_from else None,
    }


def _cw_ticked_from_args(session_grid):
    """Ticks carried in the query string, as "weekday:session" keys.

    Only the ones that are still a session time on the new date survive; the rest
    are dropped silently, which is what the columns disappearing already tells the
    eye. Shared by the page and the grid fragment so the two cannot drift.
    """
    valid = {f"{wd}:{c['t']}" for wd in range(7) for c in session_grid}
    return {k for k in request.args.getlist("cells") if k in valid}


def _cw_parse_form(session_grid):
    """Read the starting date, map name and ticked cells off a submitted form.

    Returns (applies_from, note, cells, error). Cells arrive as "weekday:session"
    checkbox values and are validated against the session times in force on the
    date, so a stale form cannot write a session that does not exist that day.
    """
    raw_date = request.form.get("applies_from", "").strip()
    try:
        applies_from = date_type.fromisoformat(raw_date)
    except ValueError:
        return None, "", [], "Enter a valid starting date."

    note = request.form.get("note", "").strip()[:_CW_NOTE_MAX_LEN]

    valid_times = {c["t"] for c in session_grid}
    cells = []
    for raw in request.form.getlist("cells"):
        wd_str, _, st_str = raw.partition(":")
        try:
            wd, st = int(wd_str), int(st_str)
        except ValueError:
            return None, "", [], "That form could not be read — please try again."
        if not (0 <= wd <= 6) or st not in valid_times:
            return None, "", [], (
                "Those sessions do not match the session times in force on that date — "
                "set the starting date first, then tick the sessions."
            )
        cells.append((wd, st))
    return applies_from, note, sorted(set(cells)), None


def _cw_map_cells(for_date):
    """Sessions the map in force shuts on a date, BEFORE exceptions are applied.

    Only the panel's "is this exception still doing anything?" flag needs the
    question this way round; every behavioural read goes through the resolver.
    """
    from app.closed_week import map_in_force
    m = map_in_force(for_date)
    if m is None:
        return set()
    return {c.session_time for c in m.cells if c.weekday == for_date.weekday()}


def _cw_reject(clashes, action, extra=""):
    """Flash the refusal and stash the clashing bookings for the page to list.

    A bare refusal gives admin nothing to act on; the answer in practice is to
    talk to those members and cancel or move their bookings first, which is a
    conversation rather than something the system should override silently.

    extra explains WHY the change closes anything when that is not obvious — a
    delete closes sessions by handing its dates back to the map before it, which
    reads as a contradiction when the map being deleted is one that closes
    nothing at all.
    """
    from app.main.routes import _format_session_time
    session[_CW_CLASH_SESSION_KEY] = [
        {
            "date":         c["date"].strftime("%a %-d %b %Y"),
            "session":      _format_session_time(c["session_time"]),
            "rink":         c["rink_number"],
            "booking_type": c["booking_type"],
            "member_name":  c["member_name"],
        }
        for c in clashes
    ]
    flash(
        f"{action} would close {len(clashes)} booked "
        f"session{'s' if len(clashes) != 1 else ''} — nothing has been changed. "
        f"{extra}The bookings are listed below.",
        "danger",
    )
    return redirect(url_for("staff.closed_week"))


@bp.route("/closed-week")
@_admin_required
def closed_week():
    today = get_today()
    maps  = ClosedWeekMap.query.order_by(ClosedWeekMap.effective_from_date).all()

    views = []
    for i, m in enumerate(maps):
        next_from = maps[i + 1].effective_from_date if i + 1 < len(maps) else None
        views.append(_cw_map_view(m, today, next_from))

    # The add form's columns are the session times in force on its starting date, so
    # changing the date has to come back through here. The form itself posts to
    # closed_week_add — the date it shows IS the date it saves — and its change handler
    # reloads this page with the date and the ticks so far, which is why editing the date
    # does not throw the ticking away. Copy arrives the same way, from a map's Copy button.
    raw_from = request.args.get("applies_from", "")
    try:
        form_from = date_type.fromisoformat(raw_from)
    except ValueError:
        form_from = today
    if form_from < today:
        form_from = today

    form_grid = _cw_session_grid(form_from)

    # Sessions opened by exception, from today on. Read-only here: the pair of
    # buttons that create and remove one lives on the grid, where the date and the
    # session are in front of the eye. This list answers the question the grid
    # cannot — "what has been opened?" — without scrolling weeks of dates.
    from app.main.routes import _format_session_time
    ex_rows = (ClosedWeekException.query
               .filter(ClosedWeekException.date >= today)
               .order_by(ClosedWeekException.date, ClosedWeekException.session_time)
               .all())
    cw_exceptions = []
    for ex in ex_rows:
        cw_exceptions.append({
            "display":    ex.date.strftime("%a %-d %b %Y"),
            "session":    _format_session_time(ex.session_time),
            "created_by": ex.created_by or "",
            # A map added later may no longer shut that session, leaving the row
            # doing nothing. Say so rather than implying it is holding a session
            # open — and it stays removable on the grid.
            "in_effect":  ex.session_time in _cw_map_cells(ex.date),
        })

    copy_from = request.args.get("copy_from", type=int)
    copied    = next((v for v in views if v["id"] == copy_from), None)

    form_ticked = copied["cell_keys"] if copied else _cw_ticked_from_args(form_grid)

    return render_template(
        "staff/panel.html",
        active_section="closed_week",
        cw_maps=views,
        cw_today=today,
        cw_days=_CW_DAYS,
        cw_form_from=form_from,
        cw_form_grid=form_grid,
        cw_form_ticked=form_ticked,
        cw_copy_from=copy_from,
        cw_copy_note=(copied["note"] if copied else ""),
        cw_note_max_len=_CW_NOTE_MAX_LEN,
        cw_clashes=session.pop(_CW_CLASH_SESSION_KEY, None),
        cw_exceptions=cw_exceptions,
    )


@bp.route("/closed-week/session-grid")
@_admin_required
def closed_week_grid():
    """The add form's tick grid for one starting date, as an HTML fragment.

    The columns are the session times in force on that date, so they cannot be
    worked out in the browser. Fetching just this fragment — rather than reloading
    the page as the first version did — is what lets the date be TYPED: a date
    input fires change on every keystroke, and a page reload after the first digit
    took the focus with it.
    """
    today = get_today()
    try:
        form_from = date_type.fromisoformat(request.args.get("applies_from", ""))
    except ValueError:
        form_from = today
    if form_from < today:
        form_from = today

    form_grid = _cw_session_grid(form_from)
    return render_template(
        "staff/_cw_add_grid.html",
        cw_form_from=form_from,
        cw_form_grid=form_grid,
        cw_form_ticked=_cw_ticked_from_args(form_grid),
        cw_days=_CW_DAYS,
    )


@bp.route("/closed-week/add", methods=["POST"])
@_admin_required
def closed_week_add():
    today = get_today()
    raw_date = request.form.get("applies_from", "").strip()
    try:
        provisional_date = date_type.fromisoformat(raw_date)
    except ValueError:
        flash("Enter a valid starting date.", "danger")
        return redirect(url_for("staff.closed_week"))

    applies_from, note, cells, error = _cw_parse_form(_cw_session_grid(provisional_date))
    if error:
        flash(error, "danger")
        return redirect(url_for("staff.closed_week", applies_from=raw_date))

    if applies_from < today:
        flash("A map cannot start in the past — the past must keep printing as it was. "
              "Use today or a later date.", "danger")
        return redirect(url_for("staff.closed_week"))
    if ClosedWeekMap.query.filter_by(effective_from_date=applies_from).first():
        flash(f"A map already starts on {applies_from.strftime('%-d %b %Y')}. "
              "Edit that one, or choose another date.", "danger")
        return redirect(url_for("staff.closed_week"))

    def _add():
        m = ClosedWeekMap(
            effective_from_date=applies_from,
            note=note,
            created_at=datetime.now(timezone.utc),
            created_by=_cw_actor(),
        )
        for wd, st in cells:
            m.cells.append(ClosedWeekCell(weekday=wd, session_time=st))
        db.session.add(m)

    clashes = apply_timeline_change(_add, applies_from)
    if clashes:
        return _cw_reject(clashes, "That map")

    db.session.commit()
    current_app.logger.info(
        f"Closed-week map added: from {applies_from}, {len(cells)} closed cell(s), "
        f"note={note!r}, by {_cw_actor()}"
    )
    shut = (f"{len(cells)} session{'s' if len(cells) != 1 else ''} normally closed"
            if cells else "nothing closed — every session open")
    flash(f"Map saved — starts {applies_from.strftime('%a %-d %b %Y')}, {shut}.", "success")
    return redirect(url_for("staff.closed_week"))


@bp.route("/closed-week/<int:map_id>/edit", methods=["POST"])
@_admin_required
def closed_week_edit(map_id):
    today = get_today()
    m = ClosedWeekMap.query.get_or_404(map_id)
    if m.effective_from_date <= today:
        flash("That map has already started and cannot be changed. To change the week "
              "from here on, add a new map dated today or later.", "danger")
        return redirect(url_for("staff.closed_week"))

    old_from = m.effective_from_date
    applies_from, note, cells, error = _cw_parse_form(_cw_session_grid(old_from))
    if error:
        flash(error, "danger")
        return redirect(url_for("staff.closed_week"))
    if applies_from < today:
        flash("A map cannot start in the past. Use today or a later date.", "danger")
        return redirect(url_for("staff.closed_week"))
    clash_date = (ClosedWeekMap.query
                  .filter(ClosedWeekMap.effective_from_date == applies_from,
                          ClosedWeekMap.id != m.id)
                  .first())
    if clash_date:
        flash(f"A map already starts on {applies_from.strftime('%-d %b %Y')}.", "danger")
        return redirect(url_for("staff.closed_week"))

    def _edit():
        m.effective_from_date = applies_from
        m.note = note
        # Replace the cells by deleting the old rows and flushing BEFORE inserting
        # the new ones. Assigning the relationship instead lets SQLAlchemy order
        # the inserts ahead of the orphan deletes, and any cell the edit leaves
        # unchanged then trips the (map_id, weekday, session_time) unique index —
        # so editing a map without changing its shape failed outright.
        ClosedWeekCell.query.filter_by(map_id=m.id).delete(synchronize_session=False)
        db.session.expire(m, ["cells"])
        db.session.flush()
        for wd, st in cells:
            db.session.add(ClosedWeekCell(map_id=m.id, weekday=wd, session_time=st))

    # Moving the start date shifts the boundary with the map before it in BOTH
    # directions, so the range starts at the earlier of the two dates.
    clashes = apply_timeline_change(_edit, min(old_from, applies_from))
    if clashes:
        return _cw_reject(clashes, "That change")

    db.session.commit()
    current_app.logger.info(
        f"Closed-week map {map_id} edited: from {old_from} -> {applies_from}, "
        f"{len(cells)} closed cell(s), by {_cw_actor()}"
    )
    flash(f"Map updated — starts {applies_from.strftime('%a %-d %b %Y')}.", "success")
    return redirect(url_for("staff.closed_week"))


@bp.route("/closed-week/<int:map_id>/delete", methods=["POST"])
@_admin_required
def closed_week_delete(map_id):
    today = get_today()
    m = ClosedWeekMap.query.get_or_404(map_id)
    if m.effective_from_date <= today:
        flash("That map has already started and cannot be deleted — deleting it would "
              "rewrite dates that have already happened. Add a new map instead.", "danger")
        return redirect(url_for("staff.closed_week"))

    eff = m.effective_from_date

    # Deleting a future map hands its period back to the map before it, which can
    # re-close a session that is open by then and booked — which is why delete
    # goes through the same guard as add and edit.
    # Which map takes those dates over, for the refusal message: without it,
    # "deleting a map that closes nothing would close a booked session" reads as
    # a contradiction rather than as the map before it coming back into force.
    prev = (ClosedWeekMap.query
            .filter(ClosedWeekMap.effective_from_date < eff)
            .order_by(ClosedWeekMap.effective_from_date.desc())
            .first())
    prev_desc = ""
    if prev is not None:
        named = f" ({prev.note})" if prev.note else ""
        prev_desc = (f"Those dates would go back to the map starting "
                     f"{prev.effective_from_date.strftime('%-d %b %Y')}{named}, "
                     f"which closes them. ")

    clashes = apply_timeline_change(lambda: db.session.delete(m), eff)
    if clashes:
        return _cw_reject(clashes, "Deleting that map", prev_desc)

    db.session.commit()
    current_app.logger.info(f"Closed-week map {map_id} deleted (was from {eff}), by {_cw_actor()}")
    flash(f"Map deleted — the map before it now governs from {eff.strftime('%-d %b %Y')}.",
          "success")
    return redirect(url_for("staff.closed_week"))


def _cw_actor():
    """Who made the change, for the created_by stamp and the log. Admin has no
    database record, so this is a name and not a foreign key. At the kiosk,
    where nobody is signed in, the elevated steward's name."""
    if not current_user.is_authenticated and session.get(SESSION_STEWARD_ID_ELEVATED):
        st = Steward.query.get(session.get(SESSION_STEWARD_ID_ELEVATED))
        if st:
            return st.name
    return getattr(current_user, "name", None) or "admin"


# ── Opening and re-closing one dated session (closed_week_exception) ─────────
#
# The mirror image of "Block rink as Closed", and deliberately the only pair that
# runs this way round: a one-off CLOSURE is a closed slot, a one-off OPENING is an
# exception row. Each mechanism runs one way only, so there is never a question of
# which of the two shut a given cell.
#
# Staff, not admin: this is the same class of act as blocking a rink — the steward
# who has been asked to put a Friendly Match on a shut Sunday afternoon. The MAP
# stays admin-only, because that changes every week from here on.


def _slot_session_error(target_date, session_time):
    """None, or why a grid action cannot go in this cell: not one of that day's
    sessions (the grid has no row for it), or a day that has passed. The test
    _cwx_session_payload makes, for close_rink and book_other."""
    from app.main.routes import _get_session_times
    from app.booking.routes import _is_closed_to_actor
    if session_time not in _get_session_times(target_date):
        return "That is not a session on that date."
    if _is_closed_to_actor(target_date, session_time):
        return "That day has passed. Choose today or a later date."
    return None


def _cwx_session_payload():
    """Read and validate {date, session_time} for the two exception endpoints."""
    from app.main.routes import _get_session_times

    data = request.get_json() or {}
    try:
        target_date = date_type.fromisoformat(data.get("date", ""))
    except (ValueError, TypeError):
        return None, None, "Invalid date."
    session_time = data.get("session_time")
    if not isinstance(session_time, int):
        return None, None, "Invalid parameters."
    if session_time not in _get_session_times(target_date):
        return None, None, "That is not a session on that date."
    return target_date, session_time, None


@bp.route("/session-open", methods=["POST"])
@_staff_required
def session_open():
    """Open one normally-closed session for member booking — all rinks, one date."""
    from app.booking.routes import _fresh_grid
    from app.main.routes import _format_session_time

    target_date, session_time, error = _cwx_session_payload()
    if error:
        return jsonify({"ok": False, "error": error})

    today = get_today()
    if target_date < today:
        return jsonify({"ok": False, "error": "That date has passed."})
    if session_time not in closed_sessions_for_date(target_date):
        # Either the map does not shut it or an exception already has: both mean
        # members can book it now, so there is nothing for this button to do.
        return jsonify({"ok": False,
                        "error": "That session is not normally closed — members can book it already."})

    db.session.add(ClosedWeekException(
        date=target_date,
        session_time=session_time,
        note=None,
        created_at=datetime.now(timezone.utc),
        created_by=_cw_actor(),
    ))
    # No guard: an exception only ever OPENS a session. The check belongs to the
    # other direction, below.
    db.session.commit()
    current_app.logger.info(
        f"Session opened for booking: {target_date} "
        f"{_format_session_time(session_time)}, by {_cw_actor()}"
    )
    return jsonify({"ok": True, "grid_data": _fresh_grid(target_date.isoformat())})


@bp.route("/session-close", methods=["POST"])
@_staff_required
def session_close():
    """Remove an exception, returning that one session to normally closed."""
    from app.booking.routes import _fresh_grid
    from app.main.routes import _format_session_time

    target_date, session_time, error = _cwx_session_payload()
    if error:
        return jsonify({"ok": False, "error": error})

    ex = (ClosedWeekException.query
          .filter_by(date=target_date, session_time=session_time)
          .first())
    if ex is None:
        return jsonify({"ok": False, "error": "That session has not been opened."})
    if target_date < get_today():
        # Same rule as a map that has started: the past must keep printing as it
        # actually was, and that sheet has already been used and filed.
        return jsonify({"ok": False, "error": "That date has passed and cannot be changed."})

    # Re-closing a session is a closure, so it takes the guard every map change
    # takes — this is its fifth caller, and the reason the guard is one function.
    clashes = apply_timeline_change(lambda: db.session.delete(ex), target_date)
    if clashes:
        listed = "; ".join(
            f"rink {c['rink_number']}, {c['booking_type']} — {c['member_name']}"
            for c in clashes[:4]
        )
        more = f" and {len(clashes) - 4} more" if len(clashes) > 4 else ""
        return jsonify({"ok": False, "error": (
            f"{len(clashes)} booking{'s' if len(clashes) != 1 else ''} would be closed out "
            f"({listed}{more}). Cancel or move them first — nothing has been changed."
        )})

    db.session.commit()
    current_app.logger.info(
        f"Session returned to normally closed: {target_date} "
        f"{_format_session_time(session_time)}, by {_cw_actor()}"
    )
    return jsonify({"ok": True, "grid_data": _fresh_grid(target_date.isoformat())})


@bp.route("/session-times")
@_admin_required
def session_times():
    return render_template("staff/panel.html", active_section="session_times")


@bp.route("/late-finish")
@_staff_required
def late_finish():
    """The late finish section has gone. Earlier emails link here."""
    flash("Late finishes are no longer handled in the staff panel. The chief steward is emailed about each one.", "info")
    return redirect(url_for("staff.index"))


# ---------------------------------------------------------------------------
# Member accounts — CSV sync
# ---------------------------------------------------------------------------

def _sync_blocked(diff):
    """A member sync is blocked when more than [member_sync] max_absent_members
    active members are absent from the CSV (suspected truncation) AND other
    changes are present. Admin must re-run with a complete file; an absent-only
    file may be applied deliberately."""
    limit = current_app.config["APP_CONFIG"]["MEMBER_SYNC"]["max_absent_members"]
    if len(diff.get("absent", [])) <= limit:
        return False
    other = any(diff.get(k) for k in (
        "new_members", "reactivations", "name_changes",
        "email_changes", "card_changes", "deactivations",
    ))
    return bool(other)


@bp.route("/members")
@_admin_required
def members():
    pending = _get_pending("member_sync")
    _report_path = session.get("deactivation_report_path")
    download_report = bool(_report_path and os.path.exists(_report_path))
    last_sync = MemberSyncRecord.query.order_by(MemberSyncRecord.id.desc()).first()
    if pending:
        payload = json.loads(pending.payload)
        diff = payload["diff"]
        return render_template(
            "staff/panel.html",
            active_section="members",
            diff=diff,
            anomalies=payload["anomalies"],
            steward_warnings=payload.get("steward_warnings", []),
            pending_since=pending.created_at,
            pending_filename=pending.filename,
            show_diff=True,
            sync_blocked=_sync_blocked(diff),
            max_absent_members=current_app.config["APP_CONFIG"]["MEMBER_SYNC"]["max_absent_members"],
            download_report=download_report,
            last_sync=last_sync,
        )
    return render_template("staff/panel.html", active_section="members",
                           download_report=download_report, last_sync=last_sync)


_UNKNOWN_CATEGORY_MAX_SHOWN = 10


def _unknown_category_message(unknown_categories):
    """Flash text for a membership file carrying a category in none of the three
    lists in club_settings.toml.

    Every unrecognised value is named, with where to find it, because the admin's
    next action is to put each one in a list and the file does not say which of
    its values are new. Capped so that a file exported with the wrong column
    number — where every row is then an unrecognised 'category' — produces a
    readable message rather than a screenful.

    unknown_categories — the dict parse_csv returns: category to row numbers.
    """
    parts = []
    for cat, rows in list(unknown_categories.items())[:_UNKNOWN_CATEGORY_MAX_SHOWN]:
        shown = f"'{cat}'" if cat else "a blank value"
        if len(rows) == 1:
            parts.append(f"{shown} (row {rows[0]})")
        else:
            parts.append(f"{shown} ({len(rows)} rows, first at row {rows[0]})")
    hidden = len(unknown_categories) - len(parts)
    if hidden:
        parts.append(f"and {hidden} more")
    return (
        "Nothing was changed. This file has membership categories that are in none of "
        "the three category lists in config/club_settings.toml: "
        + "; ".join(parts)
        + ". Add each one to can_book, deactivated or known_cannot_book, then upload "
        "the file again."
    )


def _heading_mismatch_message(mismatches):
    """Flash text for a membership file whose headings are not at the configured
    column positions.

    One or two wrong headings are named, because that is a column renamed or
    moved and the detail is what finds it. Three or more is the whole file in
    another order — ClubV1 has twice produced an export with every column
    reversed — and six complaints in a row read as a mass of errors when there
    is one thing to do. The full list goes to the log either way.

    mismatches — HeadingMismatch.mismatches: (position, expected, found).
    """
    if len(mismatches) >= 3:
        return (
            "Nothing was changed. The columns in this file are not in the expected "
            "order. Download the file from the membership database again and upload "
            "that."
        )
    parts = []
    for position, expected, found in mismatches:
        shown = f"'{found}'" if found else "blank"
        parts.append(f"column {position} should be '{expected}' and is {shown}")
    return (
        "Nothing was changed. The headings in this file are not where the "
        "membership settings expect them: "
        + "; ".join(parts)
        + ". Download the file from the membership database again. If its columns "
        "have changed for good, the column positions under [member_sync] in "
        "config/club_settings.toml need changing to match."
    )


def _record_member_sync(filename, applied_at, summary, file_modified_at=None):
    """Add the durable record of a membership file applied. The caller commits."""
    db.session.add(MemberSyncRecord(
        filename=filename or "(file name not recorded)",
        applied_at=applied_at,
        summary=summary,
        file_modified_at=file_modified_at,
    ))


def _file_modified_from_form():
    """The uploaded file's last-modified time, sent by the upload form's script
    in milliseconds since 1970, as naive UTC; None when absent or unreadable."""
    try:
        ms = int(request.form.get("file_modified", ""))
        return datetime.fromtimestamp(ms / 1000, timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        return None


def _member_file_date_refusal(filename, file_modified):
    """The refusal message for a membership file whose name is dated wrongly,
    or None — see member_sync.check_file_date. Checked at upload and again at
    confirm, since a review left overnight ages its file."""
    from app.staff.member_sync import check_file_date
    from app.utils import now_local
    cfg = current_app.config["APP_CONFIG"]["MEMBER_SYNC"]
    if not cfg.get("file_name_date_format"):
        return None
    # The club's date, not the server's: the server runs on UTC, and a file
    # downloaded after midnight BST is named with the club's date.
    if current_app.config["APP_CONFIG"].get("FAKE_TODAY"):
        today = get_today()
    else:
        today = now_local().date()
    last = MemberSyncRecord.query.order_by(MemberSyncRecord.id.desc()).first()
    message = check_file_date(
        filename, file_modified,
        last.filename if last else None,
        (last.file_modified_at or last.applied_at) if last else None,
        today, cfg,
    )
    if message:
        current_app.logger.warning(
            f"Member sync refused: file date — {filename}, downloaded "
            f"{file_modified or 'time not sent'}; last applied "
            f"{last.filename if last else 'none'}")
    return message


def _member_sync_summary(diff, deactivated_count, steward_count):
    """One line saying what a sync did — the confirm flash and the durable record
    carry the same words."""
    parts = []
    if diff["new_members"]:
        parts.append(f"{len(diff['new_members'])} added")
    if diff["reactivations"]:
        parts.append(f"{len(diff['reactivations'])} reactivated")
    if deactivated_count:
        parts.append(f"{deactivated_count} deactivated")
    if steward_count:
        parts.append(f"{steward_count} steward{'s' if steward_count != 1 else ''} deactivated")
    changes = (
        len(diff["name_changes"]) +
        len(diff["email_changes"]) +
        len(diff["card_changes"])
    )
    if changes:
        parts.append(f"{changes} record{'s' if changes != 1 else ''} updated")
    return ", ".join(parts) if parts else "No changes applied"


@bp.route("/members/upload", methods=["POST"])
@_admin_required
def members_upload():
    """Receive the uploaded CSV, run the diff, store result in pending_uploads."""
    from flask import current_app
    from app.staff.member_sync import parse_csv, build_diff, HeadingMismatch

    # Block if a pending sync already exists.
    if _get_pending("member_sync"):
        flash(MEMBER_SYNC_PENDING_MESSAGE, "warning")
        return redirect(url_for("staff.members"))

    uploaded = request.files.get("csv_file")
    if not uploaded or not uploaded.filename:
        flash("No file selected.", "warning")
        return redirect(url_for("staff.members"))

    if not uploaded.filename.lower().endswith(".csv"):
        flash("File must be a CSV.", "warning")
        return redirect(url_for("staff.members"))

    # Name only, whatever path a browser sent with it; carried to the durable
    # record at confirm.
    filename = os.path.basename(uploaded.filename.replace("\\", "/"))[:200]
    file_modified = _file_modified_from_form()
    refusal = _member_file_date_refusal(filename, file_modified)
    if refusal:
        flash(refusal, "danger")
        return redirect(url_for("staff.members"))

    file_bytes = uploaded.read()
    member_sync_cfg = current_app.config["APP_CONFIG"]["MEMBER_SYNC"]

    try:
        csv_rows, anomalies, cannot_book_pids, unknown_categories = parse_csv(
            file_bytes, member_sync_cfg
        )
    except HeadingMismatch as e:
        # Refused before any data row is read. The rows are found by position,
        # so a file with its columns in another order parses cleanly into the
        # wrong fields and the diff that follows is a screenful of false changes.
        current_app.logger.warning(
            "Member sync refused: headings not at the configured positions — "
            + "; ".join(f"column {p} expected '{x}' found '{f}'" for p, x, f in e.mismatches)
        )
        flash(_heading_mismatch_message(e.mismatches), "danger")
        return redirect(url_for("staff.members"))
    except Exception as e:
        flash(f"Could not read CSV: {e}", "danger")
        return redirect(url_for("staff.members"))

    # An unrecognised category refuses the file outright, before any diff is built
    # or stored. A member on such a category is in the file, so the truncation
    # safeguard does not see them as missing, and the sync would read them as an
    # ordinary departure: bookings cancelled, account scrubbed, and an email
    # saying their club membership has ended. Which of the three lists a new
    # category belongs in is a club decision, so the file waits for it.
    if unknown_categories:
        current_app.logger.warning(
            "Member sync refused: unrecognised membership categories "
            + ", ".join(f"'{c}' x{len(r)}" for c, r in unknown_categories.items())
        )
        flash(_unknown_category_message(unknown_categories), "danger")
        return redirect(url_for("staff.members"))

    existing_members = Member.query.all()
    diff = build_diff(csv_rows, existing_members, cannot_book_pids)

    # Attach the full future-slot detail to every member who will lose bookings
    # (deactivations and absent), for the pre-commit review list (§983).
    from app.staff.member_deactivation import gather_member_slots
    by_pid = {m.person_id: m for m in existing_members}
    today = get_today()
    for entry in diff["deactivations"] + diff["absent"]:
        member = by_pid.get(entry["person_id"])
        entry["slots"] = gather_member_slots(member, today) if member else []

    # Check if any members losing bookings are active stewards. Absent members
    # are included because a sync within the absence limit applies them.
    deactivated_pids = {e["person_id"] for e in diff["deactivations"] + diff["absent"]}
    deactivated_member_ids = [
        m.id for m in existing_members
        if m.person_id in deactivated_pids and m.active
    ]
    steward_warnings = []
    if deactivated_member_ids:
        for s in Steward.query.filter(
            Steward.active == True,
            Steward.member_id.in_(deactivated_member_ids),
        ).all():
            steward_warnings.append({
                "steward_id": s.id,
                "name": s.member.name if s.member else s.name,
            })

    payload = json.dumps({
        "file_modified": file_modified.isoformat() if file_modified else None,
        "csv_rows": csv_rows,
        "diff": diff,
        "anomalies": anomalies,
        "steward_warnings": steward_warnings,
        "change_report": _save_member_change_report(
            filename, diff, anomalies, steward_warnings, csv_rows, existing_members),
    })

    pending = PendingUpload(
        upload_type="member_sync",
        payload=payload,
        created_at=_now(),
        filename=filename,
    )
    return _store_pending(pending, MEMBER_SYNC_PENDING_MESSAGE, "staff.members")


# Where the spreadsheet copy of each change report goes: the one-week folder
# that tools/prune_temp.py empties by age, so nothing here has to delete it.
# Gitignored, like the deactivation records, and for the same reason.
MEMBER_REPORT_DIRNAME = os.path.join("temp-delete-later", "1week")


def _member_report_dir():
    return os.path.join(os.path.dirname(current_app.root_path), MEMBER_REPORT_DIRNAME)


def _save_member_change_report(filename, diff, anomalies, steward_warnings,
                               csv_rows, existing_members):
    """Write the change report of a membership file just uploaded as a CSV.

    Written at upload, not at confirm, so a review that was cancelled or blocked
    leaves its report too. A failure to write is logged and goes no further: the
    file is a convenience copy and the review does not depend on it.

    Returns the file's name for the pending payload, so that confirm can mark
    it applied, or None when it was not written.
    """
    import csv
    from app.staff.member_sync import change_report_rows, CHANGE_REPORT_HEADINGS
    from app.utils import now_local

    # The uploaded file's address where it has one, so a member about to be
    # scrubbed still shows the address held now.
    emails = {m.person_id: m.email for m in existing_members}
    emails.update({r["person_id"]: r["email"] for r in csv_rows if r["email"]})

    local_now = now_local()
    rows = [[
        "File", "", "", "", "", "", "",
        f"{filename}, uploaded {local_now.strftime('%d %b %Y at %H:%M')}",
    ]]
    rows += change_report_rows(diff, anomalies, steward_warnings, emails, _reason_label)

    directory = _member_report_dir()
    name = f"member-update-{local_now.strftime('%Y%m%d-%H%M%S')}.csv"
    path = os.path.join(directory, name)
    try:
        os.makedirs(directory, exist_ok=True)
        # utf-8-sig so a spreadsheet opening it by double-click reads accented names.
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(CHANGE_REPORT_HEADINGS)
            writer.writerows([[_csv_safe(v) for v in r] for r in rows])
    except OSError as e:
        current_app.logger.warning(f"Member sync: change report not saved to {path}: {e}")
        return None
    return name


def _mark_member_change_report_applied(name, summary):
    """Add a closing 'Applied' row to the saved change report of a sync just
    confirmed. A report with no such row was cancelled, blocked or left pending.

    name — the file name from the pending payload; None for a review uploaded
    before the name was kept, or whose report was not written. A file already
    pruned is left gone.
    """
    import csv
    from app.utils import now_local

    if not name:
        return
    path = os.path.join(_member_report_dir(), os.path.basename(name))
    if not os.path.exists(path):
        return
    try:
        with open(path, "a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow([
                "Applied", "", "", "", "", "", "",
                f"{now_local().strftime('%d %b %Y at %H:%M')}: {summary}",
            ])
    except OSError as e:
        current_app.logger.warning(f"Member sync: change report {path} not marked applied: {e}")


_REASON_LABELS = {
    "cancelled":   "Cancelled",
    "deceased":    "Deceased",
    "cannot_book": "No longer eligible to book",
}


def _reason_label(reason):
    return _REASON_LABELS.get(reason, reason.capitalize() if reason else "")


@bp.route("/members/confirm", methods=["POST"])
@_admin_required
def members_confirm():
    """Apply the previously reviewed diff and remove the pending row.

    Non-destructive changes go through member_sync.apply_diff. Deactivations
    (explicit category changes plus, when allowed, absent-member removals) are
    handled by member_deactivation.deactivate_member, which cancels bookings,
    withdraws participation, scrubs personal data, and queues notification
    emails. A downloadable HTML record of every affected booking is generated
    and auto-downloaded on the next page load.
    """
    from app.staff.member_sync import apply_diff, diff_is_empty
    from app.staff.member_deactivation import (
        gather_member_slots, deactivate_member, build_report_html,
    )

    pending = _get_pending("member_sync")
    if not pending:
        flash("No pending sync found — please upload the file again.", "warning")
        return redirect(url_for("staff.members"))

    payload = json.loads(pending.payload)
    csv_rows = payload["csv_rows"]
    diff = payload["diff"]

    if diff_is_empty(diff):
        db.session.delete(pending)
        db.session.commit()
        flash("Nothing to apply — membership data is already up to date.", "info")
        return redirect(url_for("staff.members"))

    # Truncation safeguard: refuse if more active members than the limit are
    # absent from the file alongside other changes.
    if _sync_blocked(diff):
        flash(
            "Too many active members are absent from this file — this can mean a truncated "
            "export, so the sync was not applied. Re-run with a complete file.",
            "danger",
        )
        return redirect(url_for("staff.members"))

    file_modified = payload.get("file_modified")
    file_modified = datetime.fromisoformat(file_modified) if file_modified else None
    refusal = _member_file_date_refusal(pending.filename, file_modified)
    if refusal:
        db.session.delete(pending)
        db.session.commit()
        flash(refusal, "danger")
        return redirect(url_for("staff.members"))

    # Everything above this line can still bail out without touching the data.
    # From here the sync is going to be applied, so take the undo copy first.
    aborted = _snapshot_or_abort("member-upload", "staff.members")
    if aborted:
        return aborted

    existing_members = Member.query.all()
    by_pid = {m.person_id: m for m in existing_members}
    steward_warnings = payload.get("steward_warnings", [])

    # Explicit deactivations plus absent members (within the limit) — both treated
    # per §3.1 (cancel bookings, scrub, notify).
    deactivation_entries = list(diff["deactivations"]) + list(diff["absent"])

    today = get_today()
    now = _now()
    email_jobs = []
    report = []
    consequences = []

    try:
        pins_removed = apply_diff(diff, csv_rows, existing_members, db)

        for entry in deactivation_entries:
            member = by_pid.get(entry["person_id"])
            if not member or not member.active:
                continue
            reason = entry.get("reason", "cancelled")
            # Gather the full booking detail before anything is scrubbed.
            report.append({
                "name":        member.name,
                "card_number": member.card_number,
                "reason":      _reason_label(reason),
                "slots":       gather_member_slots(member, today),
            })
            consequences.append(deactivate_member(
                member, reason, now, email_jobs,
                email_member=entry.get("email_member", True)))

        # The stewards of the members deactivated just now — not the list
        # stored at upload, which misses a member made a steward since. The
        # stored list stays for the review page and the count.
        gone_ids = {m.id for m in by_pid.values() if m is not None and not m.active}
        if gone_ids:
            for s in Steward.query.filter(Steward.member_id.in_(gone_ids),
                                          Steward.active.is_(True)).all():
                s.active = False

        # In the same commit as the changes, so the record cannot say a file was
        # applied when it was rolled back, nor miss one that went in.
        summary = _member_sync_summary(diff, len(report), len(steward_warnings))
        _record_member_sync(pending.filename, now, summary, file_modified)

        db.session.delete(pending)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(f"Sync failed: {e}", "danger")
        return redirect(url_for("staff.members"))

    _mark_member_change_report_applied(payload.get("change_report"), summary)

    # Write the downloadable record; the members page offers it as a button.
    # Straight after the commit and before the emails: it is the record the
    # cancelled bookings are re-made from, and the emails can take long enough
    # for the request to be cut off.
    # Only when it has something to say: it exists so cancelled bookings can be
    # re-made, so it lists the deactivated members who had future bookings and
    # is not written at all when none of them had any.
    # File name and the report header use local time, not UTC. Seconds are in the
    # name so two syncs in the same minute cannot overwrite one another.
    record = [entry for entry in report if entry["slots"]]
    if record:
        from app.utils import now_local
        from app.staff.member_deactivation import report_dir
        local_now = now_local()
        html = build_report_html(record, local_now)
        name = f"member-deactivation-{local_now.strftime('%Y%m%d-%H%M%S')}.html"
        directory = report_dir(current_app)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(html)
        session["deactivation_report_path"] = path
        session["deactivation_report_name"] = name

    # Send queued notifications after commit so a rollback never orphans an email.
    for job in email_jobs:
        try:
            job()
        except Exception as ex:
            current_app.logger.error(f"Member-sync notification failed: {ex}")

    msg = f"Sync complete: {summary}."
    if record:
        msg += " Downloading the deactivation record…"
    flash(msg, "success")

    total_cancelled = sum(c["slots_cancelled"] for c in consequences)
    if total_cancelled:
        flash(f"{total_cancelled} future booking{'s' if total_cancelled != 1 else ''} cancelled.", "info")
    for c in consequences:
        for note in c["notes"]:
            flash(note, "info")
    for name in pins_removed:
        flash(
            f"{name}'s kiosk PIN was the same as their new card number, so it has "
            f"been removed. They can set a new one from Account.", "warning")

    return redirect(url_for("staff.members"))


def _latest_deactivation_report():
    """(path, name) of the most recent record on disk, or (None, None)."""
    from app.staff.member_deactivation import report_dir
    directory = report_dir(current_app)
    try:
        names = [n for n in os.listdir(directory) if n.endswith(".html")]
    except OSError:
        return None, None
    if not names:
        return None, None
    newest = max(names, key=lambda n: os.path.getmtime(os.path.join(directory, n)))
    return os.path.join(directory, newest), newest


@bp.route("/members/deactivation-report")
@_admin_required
def members_deactivation_report():
    """Serve the HTML deactivation record produced by the last commit.

    Repeatable and non-destructive, deliberately. This used to pop the session
    key and delete the file as it served it, which meant the record was consumed
    by the FETCH and not by a successful save: any browser that asked for it and
    then declined to keep it -- a blocked download, a cancelled save dialog, a
    crash mid-write -- destroyed the only account of the bookings that sync had
    just cancelled, and left the page's own fallback link reporting that no
    record existed. That happened on the practice laptop on 21 Aug 2026, where
    Chrome refused the download as insecure over plain http; the 200 in the
    access log is the file being deleted. Disposal is the daily task's job now,
    by age, like every other throwaway file here.
    """
    from flask import Response
    path = session.get("deactivation_report_path")
    name = session.get("deactivation_report_name", "member-deactivation.html")
    if not path or not os.path.exists(path):
        # Sessions are short and the file is kept for days, so an admin who was
        # logged out between the sync and the download has a path in neither.
        # Fall back to the newest record rather than say it is gone when it is not.
        path, name = _latest_deactivation_report()
    if not path:
        flash("No deactivation record available to download.", "warning")
        return redirect(url_for("staff.members"))
    with open(path, "r", encoding="utf-8") as fh:
        html = fh.read()
    resp = Response(html, mimetype="text/html")
    resp.headers["Content-Disposition"] = f'attachment; filename="{name}"'
    return resp


@bp.route("/members/cancel", methods=["POST"])
@_admin_required
def members_cancel():
    """Discard a pending sync without applying it."""
    pending = _get_pending("member_sync")
    if pending:
        db.session.delete(pending)
        db.session.commit()
    flash("Sync cancelled — no changes were made.", "info")
    return redirect(url_for("staff.members"))


# ---------------------------------------------------------------------------
# Batch management — CSV upload
# ---------------------------------------------------------------------------

@bp.route("/batches/upload", methods=["POST"])
@_admin_required
def batches_upload():
    from flask import current_app
    import os

    if _get_pending("batch_upload"):
        flash(BATCH_UPLOAD_PENDING_MESSAGE, "warning")
        return redirect(url_for("staff.batches"))

    uploaded = request.files.get("csv_file")
    if not uploaded or not uploaded.filename:
        flash("No file selected.", "warning")
        return redirect(url_for("staff.batches"))

    if not uploaded.filename.lower().endswith(".csv"):
        flash("File must be a CSV.", "warning")
        return redirect(url_for("staff.batches"))

    # Only the league upload is a CSV: every other batch type is uploaded as a
    # workbook (batches_workbook_upload).
    booking_type_key = "league"
    cfg = current_app.config["APP_CONFIG"]

    batch_id_str = os.path.splitext(uploaded.filename)[0]
    file_bytes   = uploaded.read()

    # Resolve the existing batch and its current active primary slots (common to both paths).
    # batch_id is globally UNIQUE, so match on it alone — including a previously
    # emptied batch whose removed_at is set. Re-uploading that name must REUSE the
    # row (the confirm route clears removed_at), not create a duplicate that trips
    # the unique constraint with no UI recovery.
    existing_batch = Batch.query.filter_by(batch_id=batch_id_str).first()
    is_new_batch   = existing_batch is None
    # The workbook upload refuses a sheet named after a batch of another type;
    # the league CSV is its sibling and does the same.
    if existing_batch is not None:
        from app.staff.workbook import _batch_type_keys
        others = _batch_type_keys(existing_batch) - {booking_type_key}
        if others:
            shown = ", ".join(sorted(cfg["BOOKING_TYPES"][k]["display_name"] for k in others))
            flash(f"Nothing was changed. '{batch_id_str}' is the name of a {shown} batch, "
                  "not a League one. Check the file name.", "danger")
            return redirect(url_for("staff.batches"))
    # Exclude auto-allocated slots from the diff. For pool types the system grows
    # and shrinks the rink set as members join/leave; those auto rinks are not part
    # of the uploaded batch record (requirements ~L1177), so an unchanged re-upload
    # must not diff them as "removed". The pool-event pass in apply_diff handles the
    # auto rinks (adoption / event-gone cancellation / post-reshape shrink).
    existing_slots = (
        Slot.query.filter(
            Slot.batch_id == existing_batch.id,
            Slot.cancelled_at == None,
            Slot.is_double_continuation == False,
            Slot.auto_allocated == False,
        ).all()
        if existing_batch else []
    )

    from app.staff.league_upload import parse_league_csv, build_league_diff
    from app.staff.batch_upload import check_conflicts

    try:
        csv_rows, parse_errors = parse_league_csv(file_bytes)
    except Exception as e:
        flash(f"Could not read CSV: {e}", "danger")
        return redirect(url_for("staff.batches"))

    # Validate each row's session time against SessionConfig for its date.
    from app.models import SessionConfig
    from datetime import date as date_type
    _sc_cache = {}

    def _get_times(iso_date_str):
        d = date_type.fromisoformat(iso_date_str)
        if d not in _sc_cache:
            sc = (SessionConfig.query
                  .filter(SessionConfig.effective_from_date <= d)
                  .order_by(SessionConfig.effective_from_date.desc())
                  .first())
            _sc_cache[d] = [int(t.strip()) for t in sc.session_times.split(",")] if sc else []
        return _sc_cache[d]

    def _fmt(t):
        h, m = divmod(t, 100)
        s = "am" if h < 12 else "pm"
        if h > 12: h -= 12
        if h == 0: h = 12
        return f"{h}:{m:02d}{s}"

    validated, csv_rows = csv_rows, []
    for row in validated:
        times = _get_times(row["date"])
        if not times:
            parse_errors.append(
                f"{row['date']} {_fmt(row['session'])}: no session config for this date — row skipped."
            )
            continue
        if row["session"] not in times:
            parse_errors.append(
                f"{row['date']} {_fmt(row['session'])}: session time not in config for this date — row skipped."
            )
            continue
        csv_rows.append(row)

    if parse_errors:
        for err in parse_errors:
            flash(err, "danger")
        flash("Upload rejected — correct the errors above and re-upload.", "danger")
        return redirect(url_for("staff.batches"))

    all_rinks       = Rink.query.filter_by(active=True).order_by(Rink.number).all()
    rinks_by_number = {r.number: r for r in all_rinks}

    from app.utils import get_today
    diff, rink_anomalies = build_league_diff(csv_rows, existing_slots, all_rinks, today=get_today())
    if diff is None:
        for err in rink_anomalies:
            flash(err, "danger")
        flash("Upload rejected — resolve the rink conflicts above and re-upload.", "danger")
        return redirect(url_for("staff.batches"))
    check_conflicts(diff, rinks_by_number)
    warnings = rink_anomalies
    late_finish_notes = []   # league rows are single sessions
    pool_events = []   # league is not a pool type
    is_league = True
    is_ladder = False

    payload = json.dumps({
        "is_league":             is_league,
        "is_ladder":             is_ladder,
        "csv_rows":              csv_rows,
        "booking_type_key":      booking_type_key,
        "batch_id_str":          batch_id_str,
        "is_new_batch":          is_new_batch,
        "existing_batch_db_id":  existing_batch.id if existing_batch else None,
        "diff":                  diff,
        "anomalies":             warnings,
        "late_finish_notes":     late_finish_notes,
        "pool_events":           pool_events,
    })

    pending = PendingUpload(
        upload_type="batch_upload",
        payload=payload,
        created_at=_now(),
        filename=uploaded.filename,
        batch_name=batch_id_str,
        batch_file_datetime=_now(),
    )
    return _store_pending(pending, BATCH_UPLOAD_PENDING_MESSAGE, "staff.batches")


@bp.route("/batches/confirm", methods=["POST"])
@_admin_required
def batches_confirm():
    from flask import current_app
    from app.staff.batch_upload import apply_diff, diff_is_empty, check_conflicts, batch_may_reallocate

    pending = _get_pending("batch_upload")
    if not pending:
        flash("No pending batch upload found — please upload the file again.", "warning")
        return redirect(url_for("staff.batches"))

    payload = json.loads(pending.payload)
    if payload.get("kind") == "workbook":
        return _confirm_workbook(pending, payload)
    diff = payload["diff"]

    if diff_is_empty(diff):
        # A blank file for a batch whose slots were all cancelled by hand (as an
        # upload may not cancel a pool event, this is how a pool batch is removed)
        # changes nothing, but the batch is now empty: mark it removed, as an
        # upload that empties it would.
        emptied = None
        if payload["existing_batch_db_id"]:
            b = db.session.get(Batch, payload["existing_batch_db_id"])
            if (b is not None and b.removed_at is None
                    and not Slot.query.filter(Slot.batch_id == b.id,
                                              Slot.cancelled_at.is_(None)).count()):
                b.removed_at = _now()
                emptied = b.batch_id
        db.session.delete(pending)
        db.session.commit()
        if emptied:
            flash(f"Batch '{emptied}' removed — none of its slots are left.", "success")
        else:
            flash("No changes to apply — batch is already up to date.", "info")
        return redirect(url_for("staff.batches"))

    cfg = current_app.config["APP_CONFIG"]
    booking_type_cfg = cfg["BOOKING_TYPES"][payload["booking_type_key"]]
    batch_id_str = payload["batch_id_str"]
    now = _now()

    rinks_by_number = {r.number: r for r in Rink.query.filter_by(active=True).all()}

    # Re-check conflicts against current DB state — conditions may have changed
    # since the diff review was generated.
    is_pool = bool(booking_type_cfg.get("pool_booking"))
    check_conflicts(
        diff, rinks_by_number,
        batch_db_id=payload["existing_batch_db_id"],
        is_pool=is_pool,
        may_reallocate=batch_may_reallocate(booking_type_cfg),
    )
    if diff["has_conflicts"]:
        flash(
            f"Cannot apply: {len(diff['conflict_slots'])} rink conflict(s) with existing bookings. "
            "Cancel this upload and resolve the conflicts before re-uploading.",
            "danger",
        )
        return redirect(url_for("staff.batches"))

    # Conflicts are clear and the upload is going ahead — take the undo copy
    # before the first write.
    aborted = _snapshot_or_abort(f"batch-{payload['booking_type_key']}", "staff.batches")
    if aborted:
        return aborted

    try:
        if payload["existing_batch_db_id"]:
            batch = db.session.get(Batch, payload["existing_batch_db_id"])
            batch.uploaded_at = now
            # Re-uploading reactivates a batch that a prior upload had emptied; if
            # this upload also empties it, the check below re-sets removed_at.
            batch.removed_at = None
        else:
            batch = Batch(
                batch_id=batch_id_str,
                csv_file_datetime=now,
                uploaded_at=now,
            )
            db.session.add(batch)
            db.session.flush()

        # Counted before apply_diff, which prunes the rows it adopts (auto-allocated
        # pool rinks the file now names) out of new_slots. Those are still rows
        # the file added, and the message is about the file.
        n_new, n_removed, n_modified = (len(diff["new_slots"]), len(diff["removed_slots"]),
                                        len(diff["modified_slots"]))
        # Cancelled on the grid since the upload: apply_diff skips them.
        n_skipped = len(diff.get("missing_slots") or [])
        n_removed -= _count_kind(diff, "removed")
        n_modified -= _count_kind(diff, "modified")

        # The capacity guard, or an event the file leaves no rinks, may raise
        # ValueError to abort.
        apply_diff(diff, batch, booking_type_cfg, rinks_by_number, db,
                   actor=actor_info())
        # Rows running one session past the end of the day are late finishes.
        db.session.flush()
        from app.booking.late_finish import mark_batch_late_finishes
        mark_batch_late_finishes(batch)

        # If the upload leaves the batch with no active slots, mark it removed
        # (finding 2.9 — Batch.removed_at was never populated).
        db.session.flush()
        remaining = Slot.query.filter(
            Slot.batch_id == batch.id,
            Slot.cancelled_at.is_(None),
        ).count()
        if remaining == 0 and batch.removed_at is None:
            batch.removed_at = now

        db.session.delete(pending)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(f"Upload failed: {e}", "danger")
        return redirect(url_for("staff.batches"))

    parts = []
    if n_new:
        parts.append(f"{n_new} slot{'s' if n_new != 1 else ''} added")
    if n_removed:
        parts.append(f"{n_removed} cancelled")
    if n_modified:
        parts.append(f"{n_modified} updated")
    if n_skipped:
        parts.append(f"{n_skipped} already cancelled on the grid, skipped")
    msg = f"Batch '{batch_id_str}' uploaded: {', '.join(parts) or 'no changes'}."
    n_realloc = len(diff.get("reallocations") or [])
    if n_realloc:
        msg += (f" Rinks reallocated in {n_realloc} session{'s' if n_realloc != 1 else ''}"
                " to make room.")
    flash(msg, "success")
    return redirect(url_for("staff.batches"))


# ---------------------------------------------------------------------------
# Batch management — workbooks (app/staff/workbook.py)
# ---------------------------------------------------------------------------

@bp.route("/batches/workbook/<type_key>")
@_admin_required
def batches_workbook_download(type_key):
    from flask import current_app, send_file
    from app.staff.workbook import WORKBOOK_TITLES, build_workbook
    from app.utils import now_local

    if type_key not in WORKBOOK_TITLES:
        abort(404)
    cfg = current_app.config["APP_CONFIG"]
    data, problems = build_workbook(type_key, cfg, _now(), get_today())
    if problems:
        for p in problems:
            flash(p, "danger")
        flash(f"The {WORKBOOK_TITLES[type_key]} workbook could not be made.", "danger")
        return redirect(url_for("staff.batches"))
    name = f"{WORKBOOK_TITLES[type_key]} {now_local():%Y-%m-%d %H%M}.xlsx"
    return send_file(
        io.BytesIO(data),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=name,
    )


@bp.route("/batches/workbook/upload", methods=["POST"])
@_admin_required
def batches_workbook_upload():
    from flask import current_app
    from app.staff.workbook import NotAWorkbook, prepare_upload

    if _get_pending("batch_upload"):
        flash(BATCH_UPLOAD_PENDING_MESSAGE, "warning")
        return redirect(url_for("staff.batches"))

    uploaded = request.files.get("workbook_file")
    if not uploaded or not uploaded.filename:
        flash("No file selected.", "warning")
        return redirect(url_for("staff.batches"))
    if not uploaded.filename.lower().endswith(".xlsx"):
        flash("The file must be an Excel workbook (.xlsx). In LibreOffice, save it with "
              "\"Use Excel 2007-365!\" when asked which format to keep.", "warning")
        return redirect(url_for("staff.batches"))

    try:
        payload, errors = prepare_upload(uploaded.read(), current_app.config["APP_CONFIG"],
                                         get_today())
    except NotAWorkbook as e:
        flash(str(e), "danger")
        return redirect(url_for("staff.batches"))
    if errors:
        for err in errors:
            flash(err, "danger")
        flash("Upload refused — nothing was changed. Correct the workbook and upload it again.",
              "danger")
        return redirect(url_for("staff.batches"))
    if not payload["batches"]:
        flash(f"No changes — every sheet of the {payload['workbook_title']} workbook matches "
              "the booking system.", "info")
        return redirect(url_for("staff.batches"))

    pending = PendingUpload(
        upload_type="batch_upload",
        payload=json.dumps(payload),
        created_at=_now(),
        filename=uploaded.filename,
        batch_name=payload["workbook_title"],
        batch_file_datetime=_now(),
    )
    return _store_pending(pending, BATCH_UPLOAD_PENDING_MESSAGE, "staff.batches")


def _confirm_workbook(pending, payload):
    """Apply every batch of a reviewed workbook in one transaction.

    Deleted sheets come first in the payload and are applied first, so a renamed
    sheet's rows can take the rinks the old name held. Each batch's conflicts are
    checked again just before it is applied, against the database as the batches
    before it have left it; any conflict abandons the whole upload.
    """
    from flask import current_app
    from app.staff.batch_upload import apply_diff, check_conflicts, batch_may_reallocate
    from app.booking.late_finish import mark_batch_late_finishes

    cfg = current_app.config["APP_CONFIG"]
    type_key = payload["booking_type_key"]
    bt_cfg = cfg["BOOKING_TYPES"][type_key]
    title = payload["workbook_title"]
    rinks_by_number = {r.number: r for r in Rink.query.filter_by(active=True).all()}
    is_pool = bool(bt_cfg.get("pool_booking"))
    now = _now()

    # The same refusal as at upload: another upload of this type since this
    # workbook was made would be undone.
    from app.staff.workbook import MADE_AT_FORMAT
    made_at = datetime.strptime(payload["made_at"], MADE_AT_FORMAT)
    last_upload = (db.session.query(func.max(Batch.uploaded_at))
                   .join(Slot, Slot.batch_id == Batch.id)
                   .filter(Slot.booking_type_key == type_key).scalar())
    if last_upload is not None and last_upload > made_at:
        flash(f"Another {title} upload was applied while this one waited for review. "
              "Cancel this one, download a fresh workbook and make the changes in that.",
              "danger")
        return redirect(url_for("staff.batches"))

    # Cheap check before the safety copy: conflicts as the review showed them.
    if any(e["diff"].get("has_conflicts") for e in payload["batches"]):
        flash("Cannot apply: the review shows conflicts. Cancel this upload and resolve them "
              "first.", "danger")
        return redirect(url_for("staff.batches"))

    aborted = _snapshot_or_abort(f"workbook-{type_key}", "staff.batches")
    if aborted:
        return aborted

    totals = {"new": 0, "removed": 0, "modified": 0, "realloc": 0, "skipped": 0}
    try:
        for entry in payload["batches"]:
            diff = entry["diff"]
            name = entry["batch_id_str"]
            db.session.flush()
            check_conflicts(diff, rinks_by_number,
                            batch_db_id=entry["existing_batch_db_id"],
                            is_pool=is_pool, may_reallocate=batch_may_reallocate(bt_cfg))
            if diff["has_conflicts"]:
                raise _WorkbookConflict(
                    f"Cannot apply: sheet '{name}' now has "
                    f"{len(diff['conflict_slots'])} rink conflict(s) with other bookings. "
                    "Nothing was changed. Cancel this upload, resolve the conflicts and "
                    "upload again.")

            if entry["existing_batch_db_id"]:
                batch = db.session.get(Batch, entry["existing_batch_db_id"])
                batch.uploaded_at = now
                batch.removed_at = None
            else:
                batch = Batch(batch_id=name, csv_file_datetime=now, uploaded_at=now)
                db.session.add(batch)
                db.session.flush()

            totals["new"] += len(diff["new_slots"])
            totals["removed"] += len(diff["removed_slots"]) - _count_kind(diff, "removed")
            totals["modified"] += len(diff["modified_slots"]) - _count_kind(diff, "modified")
            totals["skipped"] += len(diff.get("missing_slots") or [])
            totals["realloc"] += len(diff.get("reallocations") or [])

            apply_diff(diff, batch, bt_cfg, rinks_by_number, db, actor=actor_info())
            db.session.flush()
            mark_batch_late_finishes(batch)
            db.session.flush()
            if not Slot.query.filter(Slot.batch_id == batch.id,
                                     Slot.cancelled_at.is_(None)).count():
                batch.removed_at = now

        db.session.delete(pending)
        db.session.commit()
    except _WorkbookConflict as e:
        db.session.rollback()
        flash(str(e), "danger")
        return redirect(url_for("staff.batches"))
    except Exception as e:
        db.session.rollback()
        flash(f"Upload failed, and nothing was changed: {e}", "danger")
        return redirect(url_for("staff.batches"))

    n = len(payload["batches"])
    parts = []
    if totals["new"]:
        parts.append(f"{totals['new']} slot{'s' if totals['new'] != 1 else ''} added")
    if totals["removed"]:
        parts.append(f"{totals['removed']} cancelled")
    if totals["modified"]:
        parts.append(f"{totals['modified']} updated")
    if totals["skipped"]:
        parts.append(f"{totals['skipped']} already cancelled on the grid, skipped")
    msg = (f"{title} workbook uploaded, {n} batch{'es' if n != 1 else ''} changed: "
           f"{', '.join(parts) or 'no changes'}.")
    if totals["realloc"]:
        msg += (f" Rinks reallocated in {totals['realloc']} "
                f"session{'s' if totals['realloc'] != 1 else ''} to make room.")
    flash(msg, "success")
    return redirect(url_for("staff.batches"))


class _WorkbookConflict(Exception):
    pass


def _csv_safe(value):
    """A text cell a spreadsheet would read as a formula (=, +, -, @ first)
    gets a leading apostrophe, so opening the file runs nothing."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def _count_kind(diff, kind):
    """How many of the diff's removed or modified slots check_conflicts found
    already cancelled on the grid (apply_diff skips them)."""
    return sum(1 for m in diff.get("missing_slots") or [] if m.get("kind") == kind)


@bp.route("/batches/cancel", methods=["POST"])
@_admin_required
def batches_cancel():
    pending = _get_pending("batch_upload")
    if pending:
        db.session.delete(pending)
        db.session.commit()
    flash("Batch upload cancelled — no changes were made.", "info")
    return redirect(url_for("staff.batches"))


# ---------------------------------------------------------------------------
# Booking record
#
# Called "Booking record" everywhere a user can see it — the sidebar, the
# heading, the CSV filename, the guides. The internals keep the name "audit":
# the route, the endpoint, the ?section= key, the template variables, the
# write_audit() calls and the booking_audit table. That split is deliberate.
# "Audit log" oversold what this holds (booking actions only — no logins, no
# uploads, no member sync) and read as management oversight rather than the
# everyday tool a steward uses to put back a booking cancelled by mistake.
# Renaming the internals as well would mean a migration plus chasing hardcoded
# strings like the reinstate return_url in panel.html, for no user benefit.
# ---------------------------------------------------------------------------

@bp.route("/audit")
@_staff_required
def audit():
    from datetime import date as date_type
    from sqlalchemy.orm import joinedload

    today = get_today()
    try:
        from_date = date_type.fromisoformat(request.args.get("from_date", ""))
    except (ValueError, TypeError):
        from_date = today - timedelta(days=7)
    try:
        to_date = date_type.fromisoformat(request.args.get("to_date", ""))
    except (ValueError, TypeError):
        to_date = today

    # Local days, not UTC days — see local_day_bounds().
    from_dt, to_dt = local_day_bounds(from_date, to_date)

    rows = (BookingAudit.query
            .filter(BookingAudit.timestamp >= from_dt, BookingAudit.timestamp <= to_dt)
            .options(joinedload(BookingAudit.actor), joinedload(BookingAudit.subject))
            .order_by(BookingAudit.timestamp.desc())
            .all())

    slot_ids = list({r.slot_id for r in rows if r.slot_id})
    audit_active_slot_dates  = {}   # {slot_id: date} for active slots — grid link
    # slot_ids for cancelled slots — modal. A pool event's rink opens it too: the
    # modal says it is re-made by the admin, in place of the Reinstate button.
    audit_cancelled_slot_ids = set()

    if slot_ids:
        for s in (Slot.query
                  .filter(Slot.id.in_(slot_ids))
                  .with_entities(Slot.id, Slot.date, Slot.cancelled_at)):
            if s.cancelled_at is None:
                audit_active_slot_dates[s.id] = s.date
            else:
                audit_cancelled_slot_ids.add(s.id)

    return render_template(
        "staff/panel.html",
        active_section="audit",
        audit_rows=rows,
        audit_details=_audit_details(rows),
        audit_active_slot_dates=audit_active_slot_dates,
        audit_cancelled_slot_ids=audit_cancelled_slot_ids,
        from_date=from_date,
        to_date=to_date,
    )


def _audit_details(rows):
    """{audit row id: its detail, opening with the slot's position}.

    Entries written since positions were recorded already carry one and are
    left alone. Older ones gain it here, for as long as their slot is still in
    the table — a slot purged at slot_retention_days can no longer be looked up,
    which is why the position is written into the detail at the time now.
    """
    from app.booking.audit import format_slot_position, detail_with_position
    positions = {}
    slot_ids = list({r.slot_id for r in rows if r.slot_id})
    if slot_ids:
        for s in (Slot.query
                  .join(Rink, Slot.rink_id == Rink.id)
                  .filter(Slot.id.in_(slot_ids))
                  .with_entities(Slot.id, Slot.date, Slot.session_time, Rink.number)):
            positions[s.id] = format_slot_position(s.date, s.session_time, s.number)
    return {r.id: detail_with_position(r.detail, positions.get(r.slot_id)) for r in rows}


@bp.route("/audit/download")
@_staff_required
def audit_download():
    import csv
    import io
    from datetime import date as date_type
    from flask import make_response
    from sqlalchemy.orm import joinedload

    today = get_today()
    try:
        from_date = date_type.fromisoformat(request.args.get("from_date", ""))
    except (ValueError, TypeError):
        from_date = today - timedelta(days=7)
    try:
        to_date = date_type.fromisoformat(request.args.get("to_date", ""))
    except (ValueError, TypeError):
        to_date = today

    # Local days, not UTC days — see local_day_bounds().
    from_dt, to_dt = local_day_bounds(from_date, to_date)

    rows = (BookingAudit.query
            .filter(BookingAudit.timestamp >= from_dt, BookingAudit.timestamp <= to_dt)
            .options(joinedload(BookingAudit.actor), joinedload(BookingAudit.subject))
            .order_by(BookingAudit.timestamp.asc())
            .all())

    details = _audit_details(rows)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Timestamp", "Actor", "Role", "Action", "Slot ID", "Subject", "Detail"])
    for r in rows:
        actor_name  = r.actor.name  if r.actor  else ""
        subject_name = r.subject.name if r.subject else ""
        writer.writerow([_csv_safe(v) for v in (
            to_local(r.timestamp).strftime("%Y-%m-%d %H:%M:%S"),
            actor_name,
            r.actor_role,
            r.action,
            r.slot_id or "",
            subject_name,
            details.get(r.id, r.detail or ""),
        )])

    filename = f"booking_record_{from_date}_{to_date}.csv"
    response = make_response(output.getvalue())
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    return response


@bp.route("/slot/<int:slot_id>/detail")
@_staff_required
def slot_detail(slot_id):
    """Return full details for any slot (including cancelled) for the audit reinstate modal."""
    from app.main.routes import _format_session_time

    slot = (Slot.query
            .options(
                joinedload(Slot.rink),
                joinedload(Slot.member),
                joinedload(Slot.partners).joinedload(SlotPartner.member),
                joinedload(Slot.opponents).joinedload(SlotOpponent.member),
            )
            .filter_by(id=slot_id)
            .first())
    if not slot:
        return jsonify({"ok": False, "error": "Slot not found."})

    pool_type_keys = {
        k for k, v in current_app.config["APP_CONFIG"]["BOOKING_TYPES"].items()
        if v.get("pool_booking")
    }
    is_pool = slot.booking_type_key in pool_type_keys and slot.batch_id is not None

    partners = []
    for p in slot.partners:
        name = p.member.name if p.member else (p.visitor_label or "Visitor")
        if p.withdrawn_at:
            name += " (withdrawn)"
        partners.append(name)

    opponents = []
    for o in slot.opponents:
        name = o.member.name if o.member else "Unknown"
        if o.removed_at:
            name += " (removed)"
        opponents.append(name)

    has_continuation = False
    if slot.is_double_session:
        has_continuation = Slot.query.filter_by(
            primary_slot_id=slot.id, is_double_continuation=True
        ).count() > 0

    return jsonify({
        "ok":                   True,
        "slot_id":              slot.id,
        "is_pool":              is_pool,
        "date":                 slot.date.isoformat(),
        "date_display":         slot.date.strftime("%-d %b %Y"),
        "session_label":        _format_session_time(slot.session_time),
        "rink_number":          slot.rink.number if slot.rink else None,
        "booking_type":         slot.booking_type_display_name or slot.booking_type_key,
        "booking_type_key":     slot.booking_type_key,
        "member_name":          slot.member.name if slot.member else None,
        "line1":                slot.line1,
        "line2":                slot.line2,
        "line3":                slot.line3,
        "competition_category": slot.competition_category,
        "competition_format":   slot.competition_format,
        "competition_details":  slot.competition_details,
        "booking_note":         slot.booking_note,
        "max_players":          slot.max_players,
        "is_double_session":    slot.is_double_session,
        "has_continuation":     has_continuation,
        "partners":             partners,
        "opponents":            opponents,
    })


@bp.route("/slots/reinstate", methods=["POST"])
@_staff_required
def slots_reinstate():
    """Reinstate a cancelled slot, moving it to a chosen date/session/rink."""
    from app.main.routes import _get_session_times, _format_session_time
    from app.booking.routes import _match_provisional_group, _session_clash, _still_to_come

    data            = request.get_json() or {}
    slot_id         = data.get("slot_id")
    target_date_str = data.get("date", "")
    target_session  = data.get("session_time")
    target_rink_id  = data.get("rink_id")

    try:
        target_date = date_type.fromisoformat(target_date_str)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Invalid date."})

    if not isinstance(target_session, int) or not target_rink_id:
        return jsonify({"ok": False, "error": "Invalid parameters."})
    from app.main.routes import _get_session_times as _sessions_on
    if target_session not in _sessions_on(target_date):
        return jsonify({"ok": False, "error": "That is not a session on that date."})

    slot = (Slot.query
            .options(
                joinedload(Slot.rink),
                joinedload(Slot.member),
                joinedload(Slot.partners).joinedload(SlotPartner.member),
                joinedload(Slot.opponents).joinedload(SlotOpponent.member),
            )
            .filter_by(id=slot_id)
            .first())
    if not slot:
        return jsonify({"ok": False, "error": "Slot not found."})
    if not slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot is not cancelled."})
    if slot.is_double_continuation:
        return jsonify({"ok": False, "error": "Reinstate the primary booking — it will bring the double session with it."})
    # A booking comes back only to an active booker, and without any former
    # member still named on it (a deactivation withdraws them; one from before
    # that rule may not have been).
    if slot.member_id and (slot.member is None or not slot.member.active):
        return jsonify({"ok": False, "error": "The booker is no longer an active member, so this booking cannot be reinstated."})
    for p in slot.partners:
        if p.withdrawn_at is None and p.member is not None and not p.member.active:
            p.withdrawn_at = datetime.now(timezone.utc)

    pool_type_keys = {
        k for k, v in current_app.config["APP_CONFIG"]["BOOKING_TYPES"].items()
        if v.get("pool_booking")
    }
    if slot.booking_type_key in pool_type_keys and slot.batch_id is not None:
        return jsonify({"ok": False, "error": "Pool slots cannot be reinstated from here."})

    target_rink = db.session.get(Rink, target_rink_id)
    if not target_rink or not target_rink.active:
        return jsonify({"ok": False, "error": "Target rink not found."})

    # The sibling of the rule in slots_grid_move: a cancelled booking comes back
    # into any session today, or a later date, never an earlier day.
    from app.booking.routes import _is_closed_to_actor
    if _is_closed_to_actor(target_date, target_session):
        return jsonify({"ok": False, "error": "That day has passed. Choose today or a later date."})

    conflict = Slot.query.filter(
        Slot.date == target_date,
        Slot.session_time == target_session,
        Slot.rink_id == target_rink_id,
        Slot.cancelled_at.is_(None),
    ).first()
    if conflict:
        return jsonify({"ok": False, "error": f"Rink {target_rink.number} is already booked for that session."})

    # A double, or a late finish, comes back as two sessions' play or not at
    # all: never cut to a single. Its competition may require two sessions,
    # and it is grouped only with bookings of the same length. As the grid
    # move does: in the day's last session it is a late finish, in an earlier
    # one a double, its second session on the same rink in the next session.
    from app.booking.late_finish import LATE_FINISH
    day_sessions = _get_session_times(target_date)
    target_is_last = not day_sessions or target_session == day_sessions[-1]
    lf_allowed = (current_app.config["APP_CONFIG"]["SETTINGS"]
                  .get("late_finish", {}).get("late_finish_allowed", True))
    was_double = bool(slot.is_double_session) or slot.late_finish_approval is not None
    continuation     = None   # the booking's own second-session row, brought back
    new_cont_session = None   # the session its second half goes to
    cont_warning     = None
    new_late         = None
    new_is_double    = False
    if was_double and target_is_last:
        if not lf_allowed:
            return jsonify({"ok": False, "error": (
                "This is a double session, and that is the last session of the day. "
                "Choose an earlier session.")})
        new_late = LATE_FINISH
        if slot.is_double_session:
            cont_warning = "Reinstated as a late finish: it is the last session of the day."
    elif was_double:
        new_cont_session = day_sessions[day_sessions.index(target_session) + 1]
        if Slot.query.filter(
            Slot.date == target_date,
            Slot.session_time == new_cont_session,
            Slot.rink_id == target_rink_id,
            Slot.cancelled_at.is_(None),
        ).first():
            return jsonify({"ok": False, "error": (
                f"This is a double session, and Rink {target_rink.number} is booked in the "
                f"following session. Choose a rink free for both sessions.")})
        new_is_double = True
        continuation = Slot.query.filter_by(
            primary_slot_id=slot.id, is_double_continuation=True
        ).first()
        if slot.late_finish_approval is not None:
            cont_warning = "Reinstated as a double session: a late finish is two sessions' play."

    # Session clash checks for member and all active partners
    if slot.member_id:
        clash_sessions = [target_session]
        if new_cont_session:
            clash_sessions.append(new_cont_session)
        _comp_exc = (
            (slot.competition_category, slot.competition_format)
            if slot.booking_type_key == "competition"
            and slot.competition_category and slot.competition_format
            else None
        )
        # The booker's confirmed booking for the same competition is no clash:
        # it turns provisional and joins this one (below), as in create().
        _comp_booker = slot.member_id if _comp_exc else None
        member_name = slot.member.name if slot.member else "The member"
        for sess in clash_sessions:
            if _session_clash(slot.member_id, target_date, sess, allow_same_competition=_comp_exc, same_comp_booker_id=_comp_booker, new_start=target_session):
                return jsonify({"ok": False, "error": f"{member_name} is already booked in the {_format_session_time(sess)} session."})
        for p in slot.partners:
            if p.member_id and p.withdrawn_at is None:
                for sess in clash_sessions:
                    if _session_clash(p.member_id, target_date, sess, allow_same_competition=_comp_exc, same_comp_booker_id=_comp_booker, new_start=target_session):
                        return jsonify({"ok": False, "error": f"Partner {p.member.name} is already booked in the {_format_session_time(sess)} session."})
        for o in slot.opponents:
            if o.member_id and o.removed_at is None:
                for sess in clash_sessions:
                    if _session_clash(o.member_id, target_date, sess, allow_same_competition=_comp_exc, same_comp_booker_id=_comp_booker, new_start=target_session):
                        return jsonify({"ok": False, "error": f"Opponent {o.member.name} is already booked in the {_format_session_time(sess)} session."})

    # A competition booking comes back confirmed, unless the member has another
    # date still to come for the same competition. Then they are alternatives
    # for one match, as in create(): the reinstated booking joins the member's
    # provisional dates, and any confirmed date turns provisional and joins too.
    # (Slot still marked cancelled, so neither query finds it.)
    today = get_today()
    new_status       = "confirmed"
    group_action     = None
    existing_confirmed = []
    if (slot.booking_type_key == "competition"
            and slot.member_id
            and slot.competition_category
            and slot.competition_format):
        group, lone_slot, full = _match_provisional_group(
            slot.member_id, slot.competition_category, slot.competition_format, today
        )
        if full:
            member_name = slot.member.name if slot.member else "The member"
            return jsonify({"ok": False, "error": (
                f"{member_name}'s provisional group for {slot.competition_category} — "
                f"{slot.competition_format} is full. Cancel one of its dates first.")})
        existing_confirmed = Slot.query.filter(
            Slot.member_id == slot.member_id,
            Slot.competition_category == slot.competition_category,
            Slot.competition_format == slot.competition_format,
            Slot.status == "confirmed",
            Slot.cancelled_at.is_(None),
            _still_to_come(),
            Slot.is_double_continuation == False,
        ).all()
        if group:
            group_action = ("attach", group)
            new_status = "provisional"
        elif lone_slot:
            group_action = ("create", lone_slot)
            new_status = "provisional"
        elif existing_confirmed:
            group_action = ("create", None)
            new_status = "provisional"

        # Every booking in a group has the same number of sessions (create()).
        if new_status == "provisional":
            from app.booking.late_finish import is_late_finish
            new_double = bool(new_is_double) or new_late is not None
            refs = list(existing_confirmed)
            if group:
                refs += Slot.query.filter(
                    Slot.slot_group_id == group.id,
                    Slot.cancelled_at.is_(None),
                    Slot.is_double_continuation == False,
                    _still_to_come(),
                ).all()
            elif lone_slot:
                refs.append(lone_slot)
            for ref in refs:
                if (bool(ref.is_double_session) or is_late_finish(ref.late_finish_approval)) != new_double:
                    kind = "double-session" if new_double else "single-session"
                    return jsonify({"ok": False, "error": (
                        f"This booking would be reinstated as {kind}, but the member's other "
                        f"bookings for this competition are not. All the dates of one match "
                        f"must have the same number of sessions.")})

    reinstated_from = format_slot_position(
        slot.date, slot.session_time, slot.rink.number if slot.rink else "?")

    # Apply all changes
    slot.cancelled_at     = None
    slot.date             = target_date
    slot.session_time     = target_session
    slot.rink_id          = target_rink_id
    slot.status           = new_status
    slot.is_double_session = new_is_double
    slot.late_finish_approval = new_late
    slot.slot_group_id    = None  # detach from any dissolved group

    # The group's deadline is left as it is, and a new group gets none: a
    # reinstate is a staff action, as create() treats a staff proxy booking.
    if group_action and group_action[0] == "attach":
        slot.slot_group_id = group_action[1].id
    elif group_action and group_action[0] == "create":
        lone = group_action[1]
        new_grp = SlotGroup(status="open", expires_at=None, created_by=slot.member_id)
        db.session.add(new_grp)
        db.session.flush()
        if lone:
            lone.slot_group_id = new_grp.id
        slot.slot_group_id = new_grp.id

    if continuation:
        continuation.cancelled_at = None
        continuation.status       = new_status
        continuation.date         = target_date
        continuation.session_time = new_cont_session
        continuation.rink_id      = target_rink_id
    elif new_cont_session:
        # The booking's own type snapshot, not booking_types.toml: an existing
        # booking keeps the rules it was made under.
        snap = {c.name: getattr(slot, c.name) for c in Slot.__table__.columns
                if c.name.startswith("booking_type_")}
        db.session.add(Slot(
            rink_id=target_rink_id,
            session_time=new_cont_session,
            date=target_date,
            member_id=slot.member_id,
            created_by_role=slot.created_by_role,
            created_at=datetime.now(timezone.utc),
            status=new_status,
            is_double_continuation=True,
            primary_slot_id=slot.id,
            batch_id=slot.batch_id,
            **snap,
        ))

    am_id, a_role = _staff_audit_actor()
    write_audit("reinstate", slot.id, am_id, a_role, subject_member_id=slot.member_id,
                detail="Reinstated from " + reinstated_from)

    # The member's confirmed dates for the competition turn provisional and
    # join the group, each recorded against its own slot.
    for ec in existing_confirmed:
        ec.status = "provisional"
        ec.slot_group_id = slot.slot_group_id
        ec_cont = (Slot.query.filter_by(primary_slot_id=ec.id)
                   .filter(Slot.cancelled_at.is_(None)).first())
        if ec_cont:
            ec_cont.status = "provisional"
        write_audit("edit", ec.id, am_id, a_role, subject_member_id=ec.member_id,
                    detail="Made provisional: grouped with reinstated #" + str(slot.id))
    db.session.commit()

    # Notify the booker and any active partners/opponents that the booking is back.
    from app.email import send_slot_reinstated
    from app.booking.routes import _staff_identity
    # Kiosk included: nobody is signed in there, and the steward is the one
    # holding the PIN elevation.
    staff_name, staff_role, _ = _staff_identity()
    staff_email = _actor_email()
    if slot.member:
        send_slot_reinstated(slot.member, slot, staff_name, staff_role, "your booking", staff_email,
                             made_provisional=existing_confirmed)
    for sp in slot.partners:
        if sp.member and sp.withdrawn_at is None:
            send_slot_reinstated(sp.member, slot, staff_name, staff_role,
                                 "a booking you are a partner in", staff_email)
    for o in slot.opponents:
        if o.member and o.removed_at is None:
            send_slot_reinstated(o.member, slot, staff_name, staff_role,
                                 "a competition booking that named you as an opponent", staff_email)

    # As with the move above: no grid payload, so it carries the clock itself.
    resp = {
        "ok":            True,
        "slot_id":       slot.id,
        "date":          target_date_str,
        "session_label": _format_session_time(target_session),
        "rink_number":   target_rink.number,
        "steward_elevation_ms": steward_elevation_remaining_ms(),
    }
    if cont_warning:
        resp["warning"] = cont_warning
    if new_status == "provisional":
        resp["status_note"] = ("Reinstated as provisional, with the member's other "
                               "dates for this competition."
                               + (" Their confirmed date is now provisional too."
                                  if len(existing_confirmed) == 1 else
                                  f" Their {len(existing_confirmed)} confirmed dates are now provisional too."
                                  if existing_confirmed else ""))
    return jsonify(resp)
