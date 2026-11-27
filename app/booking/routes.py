# app/booking/routes.py — member booking actions (create, cancel, join, leave).
#
# All endpoints accept JSON and return JSON:
#   { "ok": true, "grid_data": {...} }   on success
#   { "ok": false, "error": "message" }  on failure
#
# On success the caller re-renders the grid from the returned grid_data.
# All server-side checks are authoritative; client-side checks are UX only.

import random
from datetime import datetime, timezone, timedelta, time as dt_time
from functools import wraps

from flask import current_app, jsonify, request, session
from flask_login import current_user, login_required
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.booking import bp
from app.booking.audit import write_audit, actor_info, slot_position
from app.booking.group import group_after_slot_departure
from app import hours as hours_mod
from app import rollup_budget
from app.models import db, CompetitionType, Member, Rink, Slot, SlotGroup, SlotOpponent, SlotPartner
from app.utils import get_today, resolve_booking_horizon, get_rink_capacity, SESSION_KIOSK_MEMBER_ID, session_started
from app.closed_week import is_session_closed, horizon_last_date, booking_opens_date
from app.booking.late_finish import LATE_FINISH, is_late_finish
from app.email import (
    send_booking_confirmation,
    send_cancellation_confirmation,
    send_join_confirmation,
    send_leave_confirmation,
    send_opponent_added_notification,
    send_opponent_removed_notification,
    send_opponent_added_to_booker,
    send_opponent_removed_to_booker,
    send_booking_modified_by_staff,
    send_booking_edit_confirmation,
    send_provisional_booking_confirmation,
    send_provisional_partner_notification,
    send_partner_added_notification,
    send_partner_removed_notification,
    send_provisional_group_confirmed,
    send_provisional_group_confirmed_participant,
    send_rollup_join_to_booker,
    send_partner_left_to_booker,
    send_rollup_partner_removed,
    send_rollup_handed_over,
    send_participant_removed_by_staff,
    send_slot_cancelled_to_participant,
)



# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _get_member():
    """Return the current user as an active Member, or None.
    Kiosk session takes priority over browser login so that a logged-in
    member on the same device cannot override the kiosk identity."""
    kiosk_id = session.get(SESSION_KIOSK_MEMBER_ID)
    if kiosk_id:
        return Member.query.filter_by(id=kiosk_id, active=True).first()
    user = current_user._get_current_object()
    if isinstance(user, Member) and user.active:
        return user
    return None


def _member_or_kiosk_required(f):
    """Decorator: allow access when authenticated, kiosk member identified, or steward elevated."""
    @wraps(f)
    def decorated(*args, **kwargs):
        from app.utils import (steward_elevation_remaining_ms, refresh_steward_elevation,
                               steward_elevation_lapsed)
        if (current_user.is_authenticated
                or session.get(SESSION_KIOSK_MEMBER_ID)
                or steward_elevation_remaining_ms() > 0):
            # Refresh the grace window only for the elevation's owner — the steward
            # acting in their own session, with no kiosk member identified. After
            # K1 the two states are mutually exclusive, but guarding here keeps the
            # invariant explicit: without it, a queue of members each POSTing would
            # keep a departed steward's elevation alive indefinitely (K2). The
            # absolute ceiling in steward_elevation_remaining_ms caps it regardless.
            if (request.method == 'POST'
                    and not session.get(SESSION_KIOSK_MEMBER_ID)
                    and steward_elevation_remaining_ms() > 0):
                refresh_steward_elevation()
            return f(*args, **kwargs)
        # Name the credential that brings this person back. The same 401 covers a
        # member whose kiosk session went quiet and a steward whose elevation ran
        # out, and the browser cannot tell them apart without being told.
        if steward_elevation_lapsed():
            return jsonify(ok=False, error="Steward privileges have timed out.",
                           steward_elevation_expired=True), 401
        return jsonify(ok=False, error="Not authenticated"), 401
    return decorated


def _json_integrity_guard(message):
    """Decorator: catch a race-lost IntegrityError from the wrapped view and return
    a friendly JSON message instead of an unhandled 500.

    The DB is safe either way — uq_active_slot makes a double-booked rink physically
    impossible, and the slot_partners partial unique index does the same for a
    double-join — but without this the race loser's flush raises an IntegrityError
    that surfaces to the browser as an HTML 500, which the grid JS misreports as
    "Network error — please try again". This turns it into the truth: someone else
    got there first. Innermost decorator so it wraps the raw view; rollback undoes
    the losing transaction so the request finishes cleanly."""
    def wrapper(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            try:
                return f(*args, **kwargs)
            except IntegrityError:
                db.session.rollback()
                current_app.logger.info(f"IntegrityError (race lost) in {f.__name__}")
                return jsonify(ok=False, error=message)
        return decorated
    return wrapper


# The booking note is the one free-text field a member can put into the system.
# The textarea carries maxlength="60", but that is a browser convenience: a
# copied booking, a stale page or a direct POST bypasses it entirely, and the
# note is then shipped to every viewer of that date and printed in full on the
# steward's daily sheet. Mirrors _MAX_OTHER_LINE_LEN, which does the same job
# for the staff free-text lines.
_MAX_BOOKING_NOTE_LEN = 60


def _clean_booking_note(data):
    """Return (note, error) for a submitted booking note. note is None when blank."""
    note = (data.get("booking_note") or "").strip()
    if len(note) > _MAX_BOOKING_NOTE_LEN:
        return None, f"The note must be {_MAX_BOOKING_NOTE_LEN} characters or fewer."
    return (note or None), None


_MAX_MARKER_NAME_LEN = 40


def _singles_types():
    """(category, format) of every competition type played one against one."""
    return {(ct.category, ct.format) for ct in CompetitionType.query.filter_by(team_size=1)}


def _marker_for(bt_key, category, fmt, data):
    """The marker's name for a singles competition booking, or None.

    Singles is any competition type with a team of one — club, county or
    national alike. The singles ladder is not a competition and has no marker.
    """
    if bt_key != "competition":
        return None
    name = " ".join((data.get("marker_name") or "").split())[:_MAX_MARKER_NAME_LEN]
    if not name:
        return None
    ct = CompetitionType.query.filter_by(category=category, format=fmt).first()
    return name if ct and ct.team_size == 1 else None


# The request fields that carry roll-up hours. The last two are what a page
# loaded before the hour was asked still sends.
_HOUR_FIELDS = ("own_hours", "partner_hours", "visitor_hours",
                "one_hour", "one_hour_partner_ids")


def _hour_marks(slot, data, visitor_count):
    """Who in a create/join/edit request plays one hour only, and which hour.

    Returns (own, {member id: hours}, [hours for each visitor, in order]) where
    own is the booker's or joiner's own. Each value is hours.FIRST or
    hours.SECOND, or None for the whole session. Empty unless the slot's own
    snapshot allows the mark — the request is not trusted to know.

    hours.ONE, one hour with the hour not said, comes from a page loaded before
    the hour was asked, and from an edit that leaves an older mark as it was.
    """
    n = max(0, visitor_count)
    if slot.booking_type_hour_choice != hours_mod.ONE_HOUR:
        return None, {}, [None] * n

    if not any(k in data for k in ("own_hours", "partner_hours", "visitor_hours")):
        ids = set()
        for v in data.get("one_hour_partner_ids") or []:
            try:
                ids.add(int(v))
            except (TypeError, ValueError):
                pass
        try:
            count = int(data.get("one_hour_visitors") or 0)
        except (TypeError, ValueError):
            count = 0
        own = hours_mod.ONE if data.get("one_hour") else None
        return own, {i: hours_mod.ONE for i in ids}, [hours_mod.ONE if i < count else None for i in range(n)]

    def pick(v):
        return v if v in hours_mod.ROLLUP_HOURS else None

    partners = {}
    raw = data.get("partner_hours")
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        try:
            if pick(v):
                partners[int(k)] = v
        except (TypeError, ValueError):
            pass
    vis = data.get("visitor_hours")
    vis = vis if isinstance(vis, list) else []
    return (pick(data.get("own_hours")), partners,
            [pick(vis[i]) if i < len(vis) else None for i in range(n)])


def _current_is_staff():
    """True when the current user has staff access (native staff/admin, or steward-elevated member)."""
    from app.utils import steward_elevation_remaining_ms
    return bool(current_user.is_staff) or steward_elevation_remaining_ms() > 0


COMPETITION_CHANGED = ("The players or opponents on this booking have changed since you opened it. "
                       "Close it and open it again to see who is on it now.")

ROLLUP_CHANGED = ("Someone has joined or left this booking since you opened it. "
                  "Close it and open it again to see who is on it now.")


def _tell_others_named(slot, changed_by_name, skip_ids):
    """Email everyone still named on a competition booking that its players or
    opponents have changed, apart from skip_ids — the booker and whoever was
    added or removed (they have emails of their own) and whoever made the change.
    The change is made to every date of a provisional group, so everyone named
    on any live date of it is told, each about a date they are named on.
    """
    from app.email import send_players_changed
    dates = [slot]
    if slot.slot_group_id:
        dates += (Slot.query.filter(Slot.slot_group_id == slot.slot_group_id,
                                    Slot.id != slot.id,
                                    Slot.cancelled_at.is_(None),
                                    Slot.is_double_continuation.is_(False))
                  .order_by(Slot.date, Slot.session_time).all())
    told = set(skip_ids)
    for d in dates:
        partners = (SlotPartner.query
                    .options(joinedload(SlotPartner.member))
                    .filter_by(slot_id=d.id, withdrawn_at=None)
                    .all())
        others = [sp.member for sp in partners if sp.member] + _active_opponent_members(d.id)
        for m in others:
            if m.id in told or not m.active:
                continue
            told.add(m.id)
            send_players_changed(m, d, changed_by_name)


def _active_opponent_members(slot_id):
    """Return active opponent Member objects for the given slot."""
    rows = (SlotOpponent.query
            .options(joinedload(SlotOpponent.member))
            .filter_by(slot_id=slot_id, removed_at=None)
            .all())
    return [o.member for o in rows if o.member]


def _resolve_competition_sessions(category, format_, requested_double):
    """Resolve a competition's session count. Returns (comp_type, double_session, error).

    The competition type decides how long the game runs for, not the member — the club
    has been telling members how many sessions to book and members have been booking one
    and over-running. sessions_required is therefore enforced, not merely defaulted:

        1 → one session,   the member's request is overridden
        2 → two sessions,  the member's request is overridden
        0 → the member chooses, and MUST choose — many competitions are one session up
            to the quarter-final and two for the semi-final and final, so the system
            cannot know. requested_double is None when the client sent no answer, which
            is refused rather than silently treated as "one".

    The browser hides or locks the control to match, but that is a convenience: a stale
    page, a copied booking, or a proxy booking can all arrive with the wrong value, so
    this is where the rule is actually applied.
    """
    if not category:
        return None, False, "Please select a competition category."
    if not format_:
        return None, False, "Please select a competition format."

    comp_type = CompetitionType.query.filter_by(
        category=category, format=format_, active=True
    ).first()
    if not comp_type:
        return None, False, "Invalid competition category or format."

    if comp_type.sessions_required == 1:
        return comp_type, False, None
    if comp_type.sessions_required == 2:
        return comp_type, True, None

    if requested_double is None:
        return comp_type, False, "Please choose whether this booking is for 1 or 2 sessions."
    return comp_type, bool(requested_double), None


def _slot_partners_missing(slot):
    """Return how many partners are still needed on a competition slot.

    0 means the team is complete (or the concept doesn't apply — e.g. rollup,
    reserved, or a malformed slot whose competition type can't be resolved).
    """
    if slot.booking_type_key != "competition":
        return 0
    ct = CompetitionType.query.filter_by(
        category=slot.competition_category,
        format=slot.competition_format,
    ).first()
    if not ct:
        return 0
    required = ct.team_size - 1
    active = sum(
        1 for p in (slot.partners or [])
        if p.withdrawn_at is None and p.partner_type == "member" and p.member_id
    )
    return max(0, required - active)


def _get_steward_id():
    """Return the current user's steward DB id, or None (admin or unelevated member)."""
    from app.models import Steward
    u = current_user._get_current_object()
    if isinstance(u, Member):
        steward = Steward.query.filter_by(member_id=u.id, active=True).first()
        return steward.id if steward else None
    return None


def _staff_identity():
    """Return (name, role, email) for whoever is acting with staff privileges.

    Admin and a logged-in steward come from Flask-Login. The kiosk has nobody
    logged in — the steward is identified by the PIN elevation held in the
    session — and GuestUser.name is the empty string, so reading current_user
    there attributes the action to a nameless "Steward".
    """
    from app.models import Steward
    from app.utils import SESSION_STEWARD_ID_ELEVATED
    if getattr(current_user, "is_admin", False):
        return current_user.name, "Admin", None
    if current_user.is_authenticated:
        return current_user.name, "Steward", getattr(current_user, "email", None)
    ks = Steward.query.get(session.get(SESSION_STEWARD_ID_ELEVATED))
    return (ks.name if ks else "Steward"), "Steward", (ks.email if ks else None)


def _staff_audit_actor():
    """Return (actor_member_id, actor_role) for a staff action, kiosk included.

    actor_info() reads Flask-Login alone, so at the kiosk — where the steward
    holds a PIN elevation and nobody is logged in — it reports the action as
    the admin's.
    """
    from app.models import Steward
    from app.utils import SESSION_STEWARD_ID_ELEVATED, steward_elevation_remaining_ms
    if not current_user.is_authenticated:
        ks = Steward.query.get(session.get(SESSION_STEWARD_ID_ELEVATED))
        if ks:
            return ks.member_id, "steward"
    # A member signed in on their own device, with a PIN elevation running, is
    # acting as a steward: recorded as one, as the same act at the kiosk is.
    elif (isinstance(current_user._get_current_object(), Member)
          and steward_elevation_remaining_ms() > 0):
        return current_user.id, "steward"
    return actor_info()


def _booking_cutoff_minutes():
    return (
        current_app.config["APP_CONFIG"]["SETTINGS"]
        .get("booking", {})
        .get("booking_cutoff_minutes", 60)
    )


def _is_past_session(slot_date, session_time):
    """True if this session is in the past or within the booking cutoff window."""
    today = get_today()
    if slot_date < today:
        return True
    if slot_date > today:
        return False
    # Same day — check wall-clock cutoff (not affected by fake_today)
    cutoff = _booking_cutoff_minutes()
    now = datetime.now()
    session_h, session_m = divmod(session_time, 100)
    session_mins = session_h * 60 + session_m
    now_mins = now.hour * 60 + now.minute
    return now_mins >= session_mins - cutoff


def _still_to_come():
    """SQL test: the slot's session is not yet past, as _is_past_session sees it.

    Used wherever a member's other bookings of a competition are gathered for a
    provisional group: a booking whose session is over (or inside the cutoff)
    has been played or is about to be, and is never swept into a group or
    cancelled because another date was confirmed.
    """
    from sqlalchemy import or_, and_
    today = get_today()
    now = datetime.now()
    first_open = now.hour * 60 + now.minute + _booking_cutoff_minutes()
    h, m = divmod(first_open, 60)
    # session_time is HHMM: in the same order as minutes, since m < 60.
    return or_(Slot.date > today, and_(Slot.date == today, Slot.session_time > h * 100 + m))


def _group_dates_to_come(slot):
    """The other provisional dates of this booking's group that are still to come.

    These are the dates a change to one date of a provisional group is copied
    to (partners, opponents, competition, single/double, status), and the dates
    confirming one date cancels. A date whose session is over, or inside the
    cutoff, is the record of a game played and is left as it is: nothing is
    copied onto it, and an edit of it is copied nowhere. A date already
    confirmed is not a provisional date and is never rewritten from another.
    """
    if (not slot.slot_group_id or slot.status != "provisional"
            or _is_past_session(slot.date, slot.session_time)):
        return []
    return Slot.query.filter(
        Slot.slot_group_id == slot.slot_group_id,
        Slot.id != slot.id,
        Slot.status == "provisional",
        Slot.cancelled_at.is_(None),
        Slot.is_double_continuation.is_(False),
        _still_to_come(),
    ).all()


def _is_closed_to_actor(slot_date, session_time):
    """The booking cutoff as it applies to whoever is acting on an existing booking.

    Staff may change any of today's bookings, whether its session is about to
    start, has started or has been played: a no-show is cancelled, a game moves
    to a rink that came free on the day. For them only an earlier day is shut.
    Members keep the cutoff. Creating and joining stay on _is_past_session().
    """
    if _current_is_staff():
        return slot_date < get_today()
    return _is_past_session(slot_date, session_time)


def _mapped_closed_error(slot_date, session_time):
    """Refusal message if the closed-week map shuts this session, else None.

    Staff are exempt, and deliberately so: a Friendly Match on a normally-shut
    Sunday afternoon is the case the map exists to make easy, and staff putting a
    booking there is what opens the session.

    Joining is NOT creating. A member may always join an event that already sits
    in a mapped-closed session — what they join is the event, not the cell — so
    this is called from the slot-creating paths only (create(), and the edit that
    adds a second session), never from the join and pool-join routes.
    """
    if _current_is_staff():
        return None
    if is_session_closed(slot_date, session_time):
        return "The club is not normally open for this session."
    return None


def _session_clash(member_id, slot_date, session_time, exclude_slot_id=None,
                   allow_same_competition=None, same_comp_booker_id=None,
                   new_start=None):
    """True if member has an active slot whose time overlaps this session — as
    booker, partner, or opponent.

    A slot overlaps the target session if it sits at that session (single or
    double), OR it sits at the previous session and is a double session (its
    second half lands on the target session). For the booker check this is
    already implicit: a double-session primary at S-1 produces a continuation
    slot at S with the same member_id. Partner/opponent rows live only on the
    primary, so the S-1 overlap is checked explicitly for those.

    allow_same_competition — (category, fmt) tuple: provisional competition slots for the
        same competition are not counted as clashes (one of them will be confirmed and the
        others cancelled when the group is resolved). The second half of a double session
        counts as the competition of its primary: the continuation row carries no
        competition of its own.
    same_comp_booker_id — when set alongside allow_same_competition, a *confirmed*
        same-competition slot owned by this booker is also not counted as a clash:
        making/keeping this booking reverts that one to provisional and groups them,
        so the overlap between candidate slots for the same match is expected.
    new_start — the session the new booking STARTS in. Defaults to session_time;
        a caller checking the second half of a double passes the first half's
        session. Both exceptions above hold only for an existing slot that starts
        in a different session: alternatives for one match may be a double at
        9:30 and a double at 11:30, but never two rinks starting at one session.
    """
    from sqlalchemy import or_
    from sqlalchemy.orm import aliased
    from app.main.routes import _get_session_times

    def _apply_exceptions(q):
        if exclude_slot_id:
            if isinstance(exclude_slot_id, (set, list, tuple)):
                ids = [i for i in exclude_slot_id if i]
                if ids:
                    q = q.filter(~Slot.id.in_(ids))
            else:
                q = q.filter(Slot.id != exclude_slot_id)
        if allow_same_competition:
            cat, fmt = allow_same_competition
            # A continuation row has competition_category and competition_format
            # NULL, so it is matched through its primary. Until Oct 2026 the
            # booker test instead dropped EVERY provisional continuation when the
            # new booking was provisional, which let a member holding a
            # provisional double session book a different competition in its
            # second half.
            primary = aliased(Slot)
            same_comp_primaries = (
                db.session.query(primary.id)
                .filter(
                    primary.booking_type_key == 'competition',
                    primary.competition_category == cat,
                    primary.competition_format == fmt,
                )
            )
            same_comp = (
                (Slot.booking_type_key == 'competition') &
                (
                    ((Slot.competition_category == cat) & (Slot.competition_format == fmt)) |
                    ((Slot.is_double_continuation == True) &
                     Slot.primary_slot_id.in_(same_comp_primaries))
                )
            )
            # Provisional same-competition slots never clash (the group resolves
            # to one). A confirmed same-competition slot owned by the same booker
            # is about to be reverted to provisional and grouped, so exclude it too.
            not_a_clash = (Slot.status == 'provisional')
            if same_comp_booker_id is not None:
                not_a_clash = not_a_clash | (Slot.member_id == same_comp_booker_id)
            # Only an alternative that starts in another session is exempt. A
            # continuation row starts where its primary does.
            start_of_primary = aliased(Slot)
            primary_start = (
                db.session.query(start_of_primary.session_time)
                .filter(start_of_primary.id == Slot.primary_slot_id)
                .correlate(Slot)
                .scalar_subquery()
            )
            existing_start = db.case(
                (Slot.is_double_continuation == True, primary_start),
                else_=Slot.session_time,
            )
            not_a_clash = not_a_clash & (existing_start != (new_start or session_time))
            # coalesce: a continuation row's NULL competition makes the whole
            # test NULL rather than false, and NOT NULL drops the row from the
            # clash query — which exempted every such row, whatever its competition.
            q = q.filter(~db.func.coalesce(same_comp & not_a_clash, False))
        return q

    # Booker check — direct slot at this session (continuation slots of a
    # backward double are themselves at session_time, so this is sufficient).
    q = Slot.query.filter(
        Slot.date == slot_date,
        Slot.session_time == session_time,
        Slot.member_id == member_id,
        Slot.cancelled_at.is_(None),
    )
    if _apply_exceptions(q).first():
        return True

    # Build an overlap clause covering: slots at session_time, plus double
    # slots at the previous session (their second half lands on session_time).
    session_times = _get_session_times(slot_date)
    overlap_clauses = [Slot.session_time == session_time]
    try:
        idx = session_times.index(session_time)
        if idx > 0:
            prev_st = session_times[idx - 1]
            overlap_clauses.append(
                (Slot.session_time == prev_st) & (Slot.is_double_session == True)
            )
    except ValueError:
        pass
    overlap = or_(*overlap_clauses)

    # Partner check.
    qp = (
        SlotPartner.query
        .join(Slot, SlotPartner.slot_id == Slot.id)
        .filter(
            Slot.date == slot_date,
            overlap,
            Slot.cancelled_at.is_(None),
            SlotPartner.member_id == member_id,
            SlotPartner.withdrawn_at.is_(None),
        )
    )
    if _apply_exceptions(qp).first():
        return True

    # Opponent check.
    qo = (
        SlotOpponent.query
        .join(Slot, SlotOpponent.slot_id == Slot.id)
        .filter(
            Slot.date == slot_date,
            overlap,
            Slot.cancelled_at.is_(None),
            SlotOpponent.member_id == member_id,
            SlotOpponent.removed_at.is_(None),
        )
    )
    return _apply_exceptions(qo).first() is not None



def _fresh_grid(date_str):
    """Return fresh grid_data dict for the given ISO date string."""
    from datetime import date as date_type
    from app.main.routes import _build_grid_data
    d = date_type.fromisoformat(date_str)
    return _build_grid_data(d, get_today())


def _snapshot_bt(bt_cfg):
    """Return the booking-type snapshot fields to copy onto a new Slot."""
    return dict(
        booking_type_key=bt_cfg["key"],
        booking_type_display_name=bt_cfg["display_name"],
        booking_type_background_colour=bt_cfg["background_colour"],
        booking_type_border_colour=bt_cfg["border_colour"],
        booking_type_text_colour=bt_cfg["text_colour"],
        booking_type_partner_entry=bt_cfg["partner_entry"],
        booking_type_provisional_allowed=bt_cfg["provisional_allowed"],
        booking_type_joining_allowed=bt_cfg["joining_allowed"],
        booking_type_has_owner=bt_cfg["has_owner"],
        booking_type_member_create_allowed=bt_cfg["member_create_allowed"],
        booking_type_member_create_only_when_full=bt_cfg["member_create_only_when_full"],
        booking_type_can_trigger_reallocation=bt_cfg["can_trigger_reallocation"],
        booking_type_reallocation_allowed=bt_cfg["reallocation_allowed"],
        booking_type_hour_choice=bt_cfg.get("hour_choice", "none"),
        booking_type_line1_source=bt_cfg.get("line1_source", "none"),
        booking_type_line2_source=bt_cfg.get("line2_source", "none"),
        booking_type_line3_source=bt_cfg.get("line3_source", "none"),
        booking_type_line1_style=bt_cfg.get("line1_style", ""),
        booking_type_line2_style=bt_cfg.get("line2_style", ""),
        booking_type_line3_style=bt_cfg.get("line3_style", ""),
        booking_type_line1_size=bt_cfg.get("line1_size", ""),
        booking_type_line2_size=bt_cfg.get("line2_size", ""),
        booking_type_line3_size=bt_cfg.get("line3_size", ""),
    )


# ---------------------------------------------------------------------------
# Provisional group helpers
# ---------------------------------------------------------------------------

def _provisional_cfg():
    return current_app.config["APP_CONFIG"]["SETTINGS"].get("provisional", {})


def _reallocation_freeze_days():
    return (
        current_app.config["APP_CONFIG"]["SETTINGS"]
        .get("booking", {})
        .get("reallocation_freeze_days", 2)
    )


def _do_reallocation(slot_date, session_time, requested_rink_id):
    """Randomly reassign all reallocation-allowed slots in the session so that
    requested_rink_id is freed for an incoming booking.

    requested_rink_id may also be a set of rink ids — a batch upload keeps clear
    every rink it is about to fill in the session, not only the occupied ones.

    Flushes each move individually in topological order to avoid SQLite UNIQUE
    constraint violations when slots are permuted among rinks (e.g. A→B, B→A).
    Returns (True, None) on success, (False, error_msg) if no space.
    """
    all_slots = Slot.query.filter(
        Slot.date == slot_date,
        Slot.session_time == session_time,
        Slot.cancelled_at.is_(None),
    ).all()

    realloc_slots = [s for s in all_slots if s.booking_type_reallocation_allowed]
    occupied_ids  = {s.rink_id for s in all_slots}
    realloc_ids   = {s.rink_id for s in realloc_slots}
    all_rink_ids  = {r.id for r in Rink.query.filter_by(active=True).all()}
    free_ids      = all_rink_ids - occupied_ids

    # Pool = rinks that realloc slots can move to (their current rinks + truly free rinks)
    requested = (set(requested_rink_id)
                 if isinstance(requested_rink_id, (set, frozenset, list, tuple))
                 else {requested_rink_id})
    pool      = free_ids | realloc_ids
    available = list(pool - requested)

    if len(available) < len(realloc_slots):
        return False, "No free rink is available — rink reallocation could not proceed."

    random.shuffle(available)

    # Process moves in an order that avoids UNIQUE constraint violations.
    # Always move a slot whose target is currently free; when every remaining
    # slot forms a cycle, break one by parking it on a genuinely free rink.
    # cur_free tracks rinks currently unoccupied (starts as truly free rinks;
    # each move adds the vacated rink and removes the newly occupied one —
    # so its size never changes, staying >= 1 as long as pool math holds).
    remaining = list(zip(realloc_slots, available))
    cur_free  = set(free_ids)

    while remaining:
        next_remaining = []
        progress = False
        for slot, target in remaining:
            if target in cur_free:
                old_rink     = slot.rink_id
                slot.rink_id = target
                db.session.flush()
                cur_free.discard(target)
                cur_free.add(old_rink)
                progress = True
            else:
                next_remaining.append((slot, target))

        if not progress and next_remaining:
            # All remaining slots form cycles; park one on a free rink to break it
            temp = next(iter(cur_free))
            cycle_slot, cycle_target = next_remaining[0]
            old_rink      = cycle_slot.rink_id
            cycle_slot.rink_id = temp
            db.session.flush()
            cur_free.discard(temp)
            cur_free.add(old_rink)
            next_remaining[0] = (cycle_slot, cycle_target)

        remaining = next_remaining

    return True, None


def _provisional_allowed(days_before):
    """True if days_before >= min_days_before (provisional booking is permitted)."""
    return days_before >= _provisional_cfg().get("min_days_before", 7)


def provisional_auto_cancel_enabled():
    """True unless [provisional] provisional_auto_cancel is switched off."""
    return _provisional_cfg().get("provisional_auto_cancel", True)


def _confirmation_deadline_at(today, slot_date):
    """Midnight UTC of the confirmation deadline for a provisional booking made today.

    deadline = min(today + confirmation_window_days, slot_date - 2)
    """
    window = _provisional_cfg().get("confirmation_window_days", 3)
    dl_date = min(today + timedelta(days=window), slot_date - timedelta(days=2))
    return datetime.combine(dl_date, dt_time(0, 0, 0), tzinfo=timezone.utc)


def _group_deadline_at(slot_dates, today):
    """Earliest confirmation deadline across multiple slot dates (for group expires_at).

    Returns None if slot_dates is empty.
    """
    result = None
    for d in slot_dates:
        dl = _confirmation_deadline_at(today, d)
        if result is None or dl < result:
            result = dl
    return result



def _merge_keeps_exemption(slot, siblings, existing_same_comp):
    """True if any booking about to be merged is exempt from the confirmation deadline.

    A SlotGroup with expires_at NULL is a staff proxy booking: it has no deadline,
    gets no reminder or pre-cancel warning, and _run_provisional_expiry() will not
    auto-cancel it. That NULL is the only record of the exemption anywhere — the
    slot carries nothing to say it was made by staff on a member's behalf, and the
    edit path has no is_proxy of its own because it does not know who originally
    booked. So a merge has to read the exemption off the existing groups.

    Exemption wins where bookings disagree. The two ways to be wrong are not
    equal: dropping it auto-cancels a booking staff deliberately protected, while
    keeping it leaves a rink held until someone confirms or cancels by hand, which
    is visible on the grid.
    """
    group_ids = {s.slot_group_id
                 for s in [slot, *siblings, *existing_same_comp]
                 if s.slot_group_id}
    if not group_ids:
        return False
    return db.session.query(SlotGroup.id).filter(
        SlotGroup.id.in_(group_ids),
        SlotGroup.expires_at.is_(None),
    ).first() is not None


def _match_provisional_group(member_id, category, fmt, today):
    """Return (group, lone_slot, error) for provisional group matching.

    group     — existing open SlotGroup to attach the new slot to
    lone_slot — existing unmatched provisional Slot to form a new group with
    error     — string if the booking should be blocked (group full)

    Same category+format = same competition = same group, regardless of partners.
    Only considers future slots (date >= today).
    """
    cfg       = _provisional_cfg()
    max_slots = cfg.get("provisional_max_slots", 3)

    existing = Slot.query.filter(
        Slot.member_id == member_id,
        Slot.competition_category == category,
        Slot.competition_format == fmt,
        Slot.status == "provisional",
        Slot.cancelled_at.is_(None),
        _still_to_come(),
    ).all()

    if not existing:
        return None, None, None

    group_ids = {s.slot_group_id for s in existing if s.slot_group_id}
    if group_ids:
        group = SlotGroup.query.filter(
            SlotGroup.id.in_(group_ids),
            SlotGroup.status == "open",
        ).first()
        if group:
            count = sum(1 for s in existing if s.slot_group_id == group.id)
            if count >= max_slots:
                return None, None, (
                    f"Your provisional group for {category} — {fmt} is full. "
                    f"Cancel an existing booking in the group before adding another."
                )
            return group, None, None

    lone = [s for s in existing if not s.slot_group_id]
    if lone:
        return None, lone[0], None

    return None, None, None


# ---------------------------------------------------------------------------
# Competition helpers
# ---------------------------------------------------------------------------

@bp.route("/partner-search")
@_member_or_kiosk_required
def partner_search():
    member = _get_member()
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"members": []})
    # Staff in proxy mode pass the proxy member's id so they aren't added as their own partner
    raw_excl = request.args.get("exclude_id")
    if raw_excl and _current_is_staff():
        try:
            exclude_id = int(raw_excl)
        except (ValueError, TypeError):
            exclude_id = -1
    else:
        exclude_id = member.id if member else -1
    results = (
        Member.query
        .filter(Member.active == True, Member.id != exclude_id, Member.name.ilike(f"%{q}%"))
        .order_by(Member.name)
        .limit(20)
        .all()
    )
    return jsonify({"members": [{"id": m.id, "name": m.name} for m in results]})


@bp.route("/opponent-search")
@_member_or_kiosk_required
def opponent_search():
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"members": []})
    results = (
        Member.query
        .filter(Member.active == True, Member.name.ilike(f"%{q}%"))
        .order_by(Member.name)
        .limit(20)
        .all()
    )
    return jsonify({"members": [{"id": m.id, "name": m.name} for m in results]})


@bp.route("/recent-partners")
@_member_or_kiosk_required
def recent_partners():
    """Return a member's most recently used named partners.

    Staff may pass ?member_id= to retrieve recent partners for a proxy member.
    """
    member_id_param = request.args.get("member_id")
    if member_id_param and _current_is_staff():
        try:
            member = Member.query.filter_by(id=int(member_id_param), active=True).first()
        except (ValueError, TypeError):
            member = None
    else:
        member = _get_member()
    if not member:
        return jsonify({"members": []})
    cfg = current_app.config["APP_CONFIG"]
    limit = cfg["SETTINGS"].get("display", {}).get("recent_partners_list_size", 10)
    subq = (
        db.session.query(SlotPartner.member_id, func.max(SlotPartner.joined_at).label("last_used"))
        .join(Slot, SlotPartner.slot_id == Slot.id)
        .filter(
            Slot.member_id == member.id,
            SlotPartner.partner_type == "member",
            SlotPartner.member_id.isnot(None),
            # A roll-up handed over keeps the new organiser's withdrawn partner row.
            SlotPartner.member_id != member.id,
        )
        .group_by(SlotPartner.member_id)
        .order_by(func.max(SlotPartner.joined_at).desc())
        .limit(limit)
        .subquery()
    )
    rows = (
        db.session.query(Member)
        .join(subq, Member.id == subq.c.member_id)
        .filter(Member.active == True)
        .order_by(subq.c.last_used.desc())
        .all()
    )
    return jsonify({"members": [{"id": m.id, "name": m.name} for m in rows]})


@bp.route("/group-info")
@_member_or_kiosk_required
def group_info():
    """Return partner/session info for the member's existing bookings of this competition.

    Used by the booking form to auto-populate a new booking, and to settle its session
    count. Any future booking of the same competition counts, confirmed or provisional:
    a second booking of a competition is forced into a provisional group with the first
    (see create()), and every booking in a group must carry the same partners and the
    same number of sessions. So where a sibling exists, the new booking's session count
    is not the member's to choose — it is already decided, and the form says so rather
    than asking a question whose only wrong answer is rejected at Book time.
    """
    category = (request.args.get("category") or "").strip()
    fmt      = (request.args.get("format") or "").strip()
    if not category or not fmt:
        return jsonify({"found": False})

    # Staff booking on behalf of a member: it is that member's bookings that group with
    # this one, not the steward's own. Mirrors ?member_id= on /recent-partners.
    member_id_param = request.args.get("member_id")
    if member_id_param and _current_is_staff():
        try:
            member = Member.query.filter_by(id=int(member_id_param), active=True).first()
        except (ValueError, TypeError):
            member = None
    else:
        member = _get_member()
    if not member:
        return jsonify({"found": False})

    today   = get_today()
    # Provisional first: where the member has both, the open group is the better source
    # of partners, and its session count is the one the new booking must match.
    existing = (
        Slot.query
        .filter(
            Slot.member_id == member.id,
            Slot.competition_category == category,
            Slot.competition_format == fmt,
            Slot.status.in_(("provisional", "confirmed")),
            Slot.cancelled_at.is_(None),
            _still_to_come(),
            Slot.is_double_continuation == False,
        )
        .order_by((Slot.status == "provisional").desc(), Slot.date, Slot.session_time)
        .first()
    )
    if not existing:
        return jsonify({"found": False})

    active_partners = (
        SlotPartner.query
        .filter_by(slot_id=existing.id)
        .filter(SlotPartner.withdrawn_at.is_(None))
        .options(joinedload(SlotPartner.member))
        .all()
    )
    partners = [
        {"id": p.member_id, "name": p.member.display_name}
        for p in active_partners
        if p.member_id and p.member and p.member.active
    ]
    # Matches how create() reads a sibling's session count: a late finish is a
    # double-session intent stored on one slot.
    is_double = bool(existing.is_double_session) or is_late_finish(existing.late_finish_approval)
    return jsonify({
        "found": True,
        "partners": partners,
        "is_double": is_double,
        "provisional": existing.status == "provisional",
    })


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

@bp.route("/create", methods=["POST"])
@_member_or_kiosk_required
@_json_integrity_guard("Sorry, that rink has just been booked by someone else — the grid will refresh.")
def create():
    data = request.get_json() or {}

    proxy_member_id = data.get("proxy_member_id")
    # A booking for someone else, sent by a caller no longer staff (the
    # elevation lapsed since the page was drawn), is refused rather than made
    # in the caller's own name.
    if proxy_member_id and not _current_is_staff():
        return jsonify(ok=False, error="Steward privileges have timed out.",
                       steward_elevation_expired=True), 401
    if proxy_member_id:
        try:
            member = Member.query.filter_by(id=int(proxy_member_id), active=True).first()
        except (ValueError, TypeError):
            member = None
        if not member:
            return jsonify({"ok": False, "error": "Proxy member not found or inactive."})
        is_proxy = True
    else:
        member = _get_member()
        if not member:
            return jsonify({"ok": False, "error": "Members only."})
        is_proxy = False

    date_str    = data.get("date", "")
    session_time = data.get("session_time")
    rink_id     = data.get("rink_id")
    bt_key      = data.get("booking_type_key", "")
    max_players = data.get("max_players")
    booking_note, _note_err = _clean_booking_note(data)
    if _note_err:
        return jsonify({"ok": False, "error": _note_err})
    # None means "the client did not answer", which is distinct from "no" — a competition
    # whose sessions_required is 0 must be answered explicitly. See
    # _resolve_competition_sessions.
    requested_double = data.get("double_session")
    double_session   = bool(requested_double)
    competition_category = (data.get("competition_category") or "").strip() or None
    competition_format   = (data.get("competition_format")   or "").strip() or None
    partner_ids          = data.get("partner_ids") or []
    visitor_count        = max(0, int(data.get("visitor_count") or 0))
    force_provisional    = bool(data.get("force_provisional", False))
    # Staff-only. The override is OFFERED to staff by the client (grid.html sets this
    # flag after the server answers staff_override_available), but the flag arrives in
    # the request body, so it must be authorised here as well — otherwise a member can
    # re-send their own refused booking with the flag set and defeat the provisional
    # window entirely. Silently dropping it for non-staff means they get the ordinary
    # refusal, which is what they would have seen anyway.
    force_override_rules = bool(data.get("force_override_rules", False)) and _current_is_staff()
    opponent_ids         = data.get("opponent_ids") or []

    # Parse date
    try:
        from datetime import date as date_type
        slot_date = date_type.fromisoformat(date_str)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Invalid date."})

    if not isinstance(session_time, int):
        return jsonify({"ok": False, "error": "Invalid session."})

    rink = Rink.query.filter_by(id=rink_id, active=True).first()
    if not rink:
        return jsonify({"ok": False, "error": "Invalid rink."})

    # Booking type validation
    bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(bt_key)
    if not bt_cfg:
        return jsonify({"ok": False, "error": "Unknown booking type."})
    if bt_cfg["staff_only"] or not bt_cfg["member_create_allowed"]:
        return jsonify({"ok": False, "error": "Members cannot create this booking type."})

    today = get_today()

    # Booking horizon — staff (admin or PIN-elevated steward) are exempt.
    # The horizon counts only days the club is open, so the last bookable date
    # comes from horizon_last_date() rather than from adding days to today; a
    # maintenance week between here and there moves it further out. The grid
    # resolves the same function's answer out of the payload, so what it offers
    # and what this accepts cannot drift apart.
    horizon = resolve_booking_horizon(bt_cfg)
    last_bookable = horizon_last_date(today, horizon)
    if slot_date > last_bookable and not _current_is_staff():
        return jsonify({"ok": False, "error": f"{bt_cfg['display_name']} bookings can be made up to {last_bookable:%a %-d %b}."})

    if _is_past_session(slot_date, session_time):
        return jsonify({"ok": False, "error": "This session is no longer bookable."})

    # Validate session exists on that date
    from app.main.routes import _get_session_times
    session_times = _get_session_times(slot_date)
    if session_time not in session_times:
        return jsonify({"ok": False, "error": "Invalid session for this date."})

    # Normally-shut session (closed-week map). The grid already draws these cells
    # as Closed and gives members no booking form, so this is the server half of
    # that rule — the client can be bypassed, and the reallocation path arrives
    # here too, where the cell holds a displaceable slot rather than nothing.
    _closed_err = _mapped_closed_error(slot_date, session_time)
    if _closed_err:
        return jsonify({"ok": False, "error": _closed_err})

    # max_players required for types where the member sets the cap per slot
    if bt_cfg.get("member_sets_max_players"):
        cap = get_rink_capacity()
        lo  = rollup_budget.MIN_ROLLUP_MAX
        if not isinstance(max_players, int) or not (lo <= max_players <= cap):
            return jsonify({"ok": False, "error": f"Please select the maximum number of players ({lo}–{cap})."})

    # Roll-up reduction budget. Staff proxy bookings are held to it as well —
    # staff hold a rink closed with Book Other or Close Rink instead. The form
    # only offers what the session can afford, so a refusal here means someone
    # else spent the budget while this form was open; the answer carries the
    # new figure so the panel can re-offer without a reload. Checked again
    # under the write lock after the insert, below.
    if bt_key == "rollup":
        _left = rollup_budget.budget_left(slot_date, session_time)
        if not rollup_budget.within_budget(max_players, _left):
            return jsonify({"ok": False, "error": rollup_budget.BUDGET_REFUSAL,
                            "rollup_budget_left": _left})

    # Competition: the type dictates the session count, so it must be resolved before the
    # double-session logic below — that logic decides whether a second slot is created or,
    # on the last session of the day, the booking becomes a late finish instead.
    comp_type = None
    if bt_key == "competition":
        comp_type, double_session, error = _resolve_competition_sessions(
            competition_category, competition_format, requested_double
        )
        if error:
            return jsonify({"ok": False, "error": error})

    # Double session: allowed only for types with double_session_allowed = true
    if double_session and not bt_cfg.get("double_session_allowed", False):
        return jsonify({"ok": False, "error": "Double-session booking is not available for this booking type."})

    # Double session: find the following session and check rink availability.
    # Exception: competition on the last session of the day is a late finish, stored
    # as one slot, instead of creating a second slot.
    second_session_time = None
    second_session_needs_realloc = False
    late_finish = False
    if double_session:
        idx = session_times.index(session_time)
        if idx + 1 >= len(session_times):
            lf_allowed = current_app.config["APP_CONFIG"]["SETTINGS"].get("late_finish", {}).get("late_finish_allowed", True)
            if bt_key != "competition" or not lf_allowed:
                # The member may not have asked for a double session at all — a competition
                # with sessions_required = 2 forces one — so say why they are stuck.
                if comp_type is not None and comp_type.sessions_required == 2:
                    return jsonify({"ok": False, "error": (
                        f"{competition_category} {competition_format} is played over 2 sessions, "
                        "and this is the last session of the day. Please choose an earlier session."
                    )})
                return jsonify({"ok": False, "error": "No following session available for a double-session booking."})
            late_finish = True
        else:
            second_session_time = session_times[idx + 1]
            # The second session is a second slot, so it has to clear the map too.
            if _mapped_closed_error(slot_date, second_session_time):
                return jsonify({"ok": False, "error": (
                    "The club is not normally open for the following session, so a "
                    "double-session booking is not possible here."
                )})
            occupied2 = Slot.query.filter_by(
                date=slot_date, session_time=second_session_time, rink_id=rink_id,
            ).filter(Slot.cancelled_at.is_(None)).first()
            if occupied2:
                if bt_cfg["can_trigger_reallocation"] and occupied2.booking_type_reallocation_allowed:
                    second_session_needs_realloc = True
                else:
                    return jsonify({"ok": False, "error": "The following session on this rink is already booked."})

    # Competition: validate category, format, partners, and provisional choice
    partner_members          = []
    booking_status           = "confirmed"
    booking_warning          = None
    provisional_group_action = None  # ("attach", group) | ("create", lone_slot) | None
    existing_confirmed       = []    # confirmed competition slots to revert if group forms
    if bt_key == "competition":
        ct = comp_type   # already resolved and validated above
        required_partners = ct.team_size - 1
        max_partners      = ct.team_size - 1

        if len(partner_ids) > max_partners:
            return jsonify({"ok": False, "error": f"{competition_format} needs {max_partners} partner(s) — too many added."})
        if len(set(partner_ids)) != len(partner_ids):
            return jsonify({"ok": False, "error": "Duplicate partners are not allowed."})

        for pid in partner_ids:
            pm = Member.query.filter_by(id=pid, active=True).first()
            if not pm:
                return jsonify({"ok": False, "error": "One or more partners could not be found."})
            if pm.id == member.id:
                return jsonify({"ok": False, "error": "You cannot add yourself as a partner."})
            partner_members.append(pm)

        # Partners and opponents must not overlap (e.g. when copying a booking)
        opponent_members = []
        if opponent_ids:
            partner_id_set = {pm.id for pm in partner_members}
            seen_opponent_ids = set()
            for oid in opponent_ids:
                try:
                    oid_int = int(oid)
                except (ValueError, TypeError):
                    continue
                if oid_int in seen_opponent_ids:
                    return jsonify({"ok": False, "error": "Duplicate opponents are not allowed."})
                seen_opponent_ids.add(oid_int)
                if oid_int in partner_id_set:
                    return jsonify({"ok": False, "error": "A member cannot be both a partner and an opponent."})
                om = Member.query.filter_by(id=oid_int, active=True).first()
                if om and om.id != member.id:
                    opponent_members.append(om)

        _same_comp = (competition_category, competition_format)
        for pm in partner_members:
            if _session_clash(pm.id, slot_date, session_time, allow_same_competition=_same_comp, same_comp_booker_id=member.id):
                return jsonify({"ok": False, "error": f"{pm.name} already has a booking in this session."})
            if double_session and second_session_time:
                if _session_clash(pm.id, slot_date, second_session_time, allow_same_competition=_same_comp, same_comp_booker_id=member.id, new_start=session_time):
                    return jsonify({"ok": False, "error": f"{pm.name} already has a booking in the following session."})

        for om in opponent_members:
            if _session_clash(om.id, slot_date, session_time, allow_same_competition=_same_comp, same_comp_booker_id=member.id):
                return jsonify({"ok": False, "error": f"{om.name} already has a booking in this session."})
            if double_session and second_session_time:
                if _session_clash(om.id, slot_date, second_session_time, allow_same_competition=_same_comp, same_comp_booker_id=member.id, new_start=session_time):
                    return jsonify({"ok": False, "error": f"{om.name} already has a booking in the following session."})

        # Incomplete teams (missing partners) no longer force provisional status.
        # The booking falls through to the same group-matching path as a complete
        # team; the missing-partners state is surfaced via the INCOMPLETE badge.
        existing_confirmed = Slot.query.filter(
            Slot.member_id == member.id,
            Slot.competition_category == competition_category,
            Slot.competition_format == competition_format,
            Slot.status == "confirmed",
            Slot.cancelled_at.is_(None),
            _still_to_come(),
            Slot.is_double_continuation == False,
        ).all()

        # A second rink at a session the member already holds is refused here, before
        # they are asked to make the booking provisional. The member clash check
        # further down does the same for every booking type.
        _early = (competition_category, competition_format)
        if _session_clash(member.id, slot_date, session_time,
                          allow_same_competition=_early, same_comp_booker_id=member.id):
            return jsonify({"ok": False, "error": "You already have a rink booked in this session."})
        if double_session and second_session_time and _session_clash(
                member.id, slot_date, second_session_time, allow_same_competition=_early,
                same_comp_booker_id=member.id, new_start=session_time):
            return jsonify({"ok": False, "error": "You already have a rink booked in the following session."})

        # If grouping would force an existing booking into provisional but it is already
        # within the no-provisional window, block the new booking. Members only — staff
        # are trusted to judge the booking rules, and the exemption is keyed on staff
        # rather than proxy so a steward's own booking is treated the same as one they
        # make for someone else.
        if existing_confirmed and not _current_is_staff():
            min_db = _provisional_cfg().get("min_days_before", 7)
            for ec in existing_confirmed:
                if not _provisional_allowed((ec.date - today).days):
                    return jsonify({"ok": False, "error": (
                        f"This booking would need to group with an existing booking on "
                        f"{ec.date.strftime('%d %b %Y')} that is within {min_db} days — "
                        f"too soon to be made provisional. Please cancel that booking first."
                    )})

        # Check for an existing provisional group (same competition = same group)
        group, lone_slot, err = _match_provisional_group(
            member.id, competition_category, competition_format, today
        )
        # A full group is still a group: the next date of the competition is
        # refused whatever the provisional choice, not booked confirmed beside it.
        if err:
            return jsonify({"ok": False, "error": err})
        would_join_group = group is not None or lone_slot is not None
        is_prov_choice   = data.get("provisional_choice") == "provisional"

        # Any existing booking (provisional or confirmed) means all must be provisional
        needs_force = would_join_group or bool(existing_confirmed)

        if needs_force and not is_prov_choice and not force_provisional:
            # Count existing bookings that will be grouped (not the new one)
            count = 0
            if group:
                count = Slot.query.filter(
                    Slot.slot_group_id == group.id, Slot.cancelled_at.is_(None)
                ).count()
            elif lone_slot:
                count = 1
            count += len(existing_confirmed)
            return jsonify({"ok": False, "force_provisional_needed": True, "group_size": count})

        if is_prov_choice or force_provisional:
            # Provisional date-window check
            days_before = (slot_date - today).days
            if not _provisional_allowed(days_before) and not force_override_rules:
                min_db = _provisional_cfg().get("min_days_before", 7)
                if _current_is_staff():
                    # Staff: warn and offer override. Not gated on is_proxy — a steward
                    # booking their OWN late provisional needs the override too, and
                    # gating on proxy left them with no path at all (they had to book
                    # confirmed and then edit, which bypassed this warning entirely).
                    return jsonify({"ok": False,
                        "error": (
                            f"This session is within {min_db} days — outside the normal provisional booking window."
                        ),
                        "staff_override_available": True,
                    })
                return jsonify({"ok": False, "error": (
                    f"Provisional bookings cannot be made within {min_db} days of the session date."
                )})
            if err:
                return jsonify({"ok": False, "error": err})
            booking_status = "provisional"
            if group:
                provisional_group_action = ("attach", group)
            elif lone_slot:
                provisional_group_action = ("create", lone_slot)
            else:
                provisional_group_action = ("create", None)

            # Session-count consistency check: all group bookings must be the same (double or single)
            new_is_double = double_session  # late_finish is still a double-session intent
            ref_slots = []
            if group:
                ref_slots = Slot.query.filter(
                    Slot.slot_group_id == group.id,
                    Slot.cancelled_at.is_(None),
                    Slot.is_double_continuation == False,
                    _still_to_come(),
                ).all()
            elif lone_slot:
                ref_slots = [lone_slot]
            ref_slots.extend(existing_confirmed)
            for ref in ref_slots:
                ref_is_double = bool(ref.is_double_session) or is_late_finish(ref.late_finish_approval)
                if ref_is_double != bool(new_is_double):
                    kind = "double-session" if ref_is_double else "single-session"
                    return jsonify({"ok": False, "error": (
                        f"All bookings in a provisional group must have the same number of sessions. "
                        f"Other bookings for this competition are {kind}. "
                        f"Please adjust your booking or cancel and rebook the others."
                    )})

            # Partner/opponent consistency: every booking in a group carries
            # identical partners and opponents, so joining a group applies this
            # booking's entries to all the others. If they differ from what the
            # group already holds, warn the booker before overwriting.
            if ref_slots and not data.get("confirm_mirror"):
                new_pid_set = {pm.id for pm in partner_members}
                new_oid_set = {om.id for om in opponent_members}
                for ref in ref_slots:
                    ref_pids = {
                        p.member_id for p in SlotPartner.query.filter_by(slot_id=ref.id)
                        .filter(SlotPartner.withdrawn_at.is_(None)).all() if p.member_id
                    }
                    ref_oids = {
                        o.member_id for o in SlotOpponent.query.filter_by(
                            slot_id=ref.id, removed_at=None
                        ).all() if o.member_id
                    }
                    if ref_pids != new_pid_set or ref_oids != new_oid_set:
                        return jsonify({
                            "ok": False,
                            "mirror_confirm_needed": True,
                            "sibling_count": len(ref_slots),
                        })

    # Optional partner entry (rollup, reserved)
    opt_partner_members = []
    if bt_cfg.get("partner_entry") == "optional":
        if len(set(pid for pid in partner_ids)) != len(partner_ids):
            return jsonify({"ok": False, "error": "Duplicate partners are not allowed."})
        if not bt_cfg.get("member_sets_max_players"):
            # Reserved has no member-set cap; enforce the physical rink limit so
            # the player list can't grow past what a rink actually holds, which
            # would otherwise overflow the grid card and daily sheet. Checked
            # before the per-partner DB validation — the outcome is decided by
            # counts alone, so an over-cap request costs no queries.
            cap = get_rink_capacity()
            total_players = 1 + len(partner_ids) + visitor_count
            if total_players > cap:
                return jsonify({"ok": False, "error": (
                    f"A rink holds at most {cap} players — that would be {total_players} "
                    f"(you + {len(partner_ids)} partner(s) + {visitor_count} visitor(s))."
                )})
        for pid in partner_ids:
            pm = Member.query.filter_by(id=pid, active=True).first()
            if not pm:
                return jsonify({"ok": False, "error": "One or more partners could not be found."})
            if pm.id == member.id:
                return jsonify({"ok": False, "error": "You cannot add yourself as a partner."})
            opt_partner_members.append(pm)
        for pm in opt_partner_members:
            if _session_clash(pm.id, slot_date, session_time):
                return jsonify({"ok": False, "error": f"{pm.name} already has a booking in this session."})
        if bt_cfg.get("member_sets_max_players") and isinstance(max_players, int):
            min_needed = 1 + len(opt_partner_members) + visitor_count
            if max_players < min_needed:
                return jsonify({"ok": False, "error": (
                    f"Maximum players must be at least {min_needed} "
                    f"(you + {len(opt_partner_members)} partner(s) + {visitor_count} visitor(s))."
                )})

    # Member session clash check.
    _comp_exc = (competition_category, competition_format) if bt_key == "competition" else None
    _comp_booker = member.id if bt_key == "competition" else None
    if _session_clash(member.id, slot_date, session_time, allow_same_competition=_comp_exc, same_comp_booker_id=_comp_booker):
        return jsonify({"ok": False, "error": "You already have a rink booked in this session."})
    if double_session and second_session_time:
        if _session_clash(member.id, slot_date, second_session_time, allow_same_competition=_comp_exc, same_comp_booker_id=_comp_booker, new_start=session_time):
            return jsonify({"ok": False, "error": "You already have a rink booked in the following session."})

    # Rink occupancy check — attempt reallocation if conditions are met
    reallocation_occurred = False
    occupied = Slot.query.filter_by(
        date=slot_date, session_time=session_time, rink_id=rink_id,
    ).filter(Slot.cancelled_at.is_(None)).first()
    if occupied:
        if not (bt_cfg["can_trigger_reallocation"] and occupied.booking_type_reallocation_allowed):
            return jsonify({"ok": False, "error": "Sorry, that rink has just been booked by someone else."})
        freeze_days = _reallocation_freeze_days()
        if (slot_date - today).days < freeze_days:
            return jsonify({"ok": False, "error": (
                f"Rink reallocation is frozen for sessions within the next {freeze_days} days. "
                f"Please select a free rink."
            )})
        ok, err = _do_reallocation(slot_date, session_time, rink_id)
        if not ok:
            return jsonify({"ok": False, "error": err})
        reallocation_occurred = True

    if second_session_needs_realloc:
        freeze_days = _reallocation_freeze_days()
        if (slot_date - today).days < freeze_days:
            return jsonify({"ok": False, "error": (
                f"Rink reallocation is frozen for sessions within the next {freeze_days} days. "
                f"Please select a free rink."
            )})
        ok, err = _do_reallocation(slot_date, second_session_time, rink_id)
        if not ok:
            return jsonify({"ok": False, "error": err})
        reallocation_occurred = True

    now = datetime.now(timezone.utc)
    snap = _snapshot_bt(bt_cfg)

    res_cap = get_rink_capacity() if bt_key == "reserved" else None

    slot = Slot(
        rink_id=rink_id,
        session_time=session_time,
        date=slot_date,
        member_id=member.id if bt_cfg["has_owner"] else None,
        created_by_role="staff" if is_proxy else "member",
        created_by_steward_id=_get_steward_id() if is_proxy else None,
        created_at=now,
        status=booking_status,
        # Roll-up carries the member's chosen maximum; Reserved carries the
        # physical rink capacity, READ ONCE HERE AND FROZEN. Reserved used to
        # store None and have every later check re-read rink_capacity from live
        # config, which is the anti-pattern the Snapshot Principle exists to
        # forbid: lowering the setting made existing over-cap bookings
        # un-editable — the error was unsatisfiable, since it fired on a
        # note-only edit that changed no player at all — and the edit panel's
        # clamp quietly rewrote the stored cap of any slot it touched. A
        # create-time read is snapshot-compatible; an edit-time one is not.
        max_players=(
            max_players     if bt_key == "rollup"
            else res_cap    if bt_key == "reserved"
            else None
        ),
        booking_note=booking_note or None,
        marker_name=_marker_for(bt_key, competition_category, competition_format, data),
        is_double_session=double_session and not late_finish,
        late_finish_approval=LATE_FINISH if late_finish else None,
        competition_category=competition_category if bt_key == "competition" else None,
        competition_format=competition_format if bt_key == "competition" else None,
        **snap,
    )
    db.session.add(slot)
    db.session.flush()  # need slot.id before continuation and group attachment

    # Budget recount under our write lock (SQLite single-writer), as the join
    # route does for capacity: a roll-up committed after the check above could
    # have spent the same places. Our own row is included now, so anything
    # below zero is ours to give back. A booking at the baseline or above costs
    # nothing and is never refused, even in a session later fixtures have
    # pushed over budget.
    if bt_key == "rollup" and rollup_budget.reduction_cost(max_players) > 0:
        _left = rollup_budget.budget_left(slot_date, session_time)
        if _left < 0:
            db.session.rollback()
            return jsonify({"ok": False, "error": rollup_budget.BUDGET_REFUSAL,
                            "rollup_budget_left": _left + rollup_budget.reduction_cost(max_players)})

    # Provisional group: attach to existing group or form a new one
    if provisional_group_action:
        action_type, obj = provisional_group_action
        if action_type == "attach":
            group = obj
            slot.slot_group_id = group.id
            if not is_proxy and group.expires_at is not None:
                # New slot may tighten the group confirmation deadline. A group
                # with no deadline is a staff proxy booking or one staff have
                # put a hold on, and a date added to it does not end that.
                new_dl = _confirmation_deadline_at(today, slot_date)
                stored = group.expires_at.replace(tzinfo=timezone.utc)
                if new_dl < stored:
                    group.expires_at = new_dl
        else:  # "create" — form a new group from the lone slot (if any) + this slot
            lone_slot = obj
            dates = [lone_slot.date, slot_date] if lone_slot else [slot_date]
            new_group = SlotGroup(
                status="open",
                expires_at=_group_deadline_at(dates, today) if not is_proxy else None,
                created_by=member.id,
            )
            db.session.add(new_group)
            db.session.flush()
            if lone_slot:
                lone_slot.slot_group_id = new_group.id
            slot.slot_group_id = new_group.id

    # Revert all existing confirmed competition bookings to provisional and attach to this group
    if booking_status == "provisional" and existing_confirmed:
        if not slot.slot_group_id:
            # No group yet — create one for the new slot and all confirmed slots being reverted
            ec_dates = [ec.date for ec in existing_confirmed]
            new_grp = SlotGroup(
                status="open",
                expires_at=_group_deadline_at([slot_date] + ec_dates, today) if not is_proxy else None,
                created_by=member.id,
            )
            db.session.add(new_grp)
            db.session.flush()
            slot.slot_group_id = new_grp.id
        for ec in existing_confirmed:
            ec.status = "provisional"
            ec_cont = Slot.query.filter_by(
                primary_slot_id=ec.id
            ).filter(Slot.cancelled_at.is_(None)).first()
            if ec_cont:
                ec_cont.status = "provisional"
            ec.slot_group_id = slot.slot_group_id

    if double_session and second_session_time:
        cont = Slot(
            rink_id=rink_id,
            session_time=second_session_time,
            date=slot_date,
            member_id=member.id if bt_cfg["has_owner"] else None,
            created_by_role="staff" if is_proxy else "member",
            created_by_steward_id=_get_steward_id() if is_proxy else None,
            created_at=now,
            status=booking_status,
            is_double_continuation=True,
            primary_slot_id=slot.id,
            **snap,
        )
        db.session.add(cont)

    # Competition: add named partners and any opponents carried over from a copy
    added_opponents = []
    if bt_key == "competition":
        for pm in partner_members:
            db.session.add(SlotPartner(
                slot_id=slot.id,
                member_id=pm.id,
                partner_type="member",
                joined_at=now,
            ))
        max_opp = ct.team_size if ct else 4
        # Use the validated opponent_members list (booker and partner overlaps
        # already excluded) rather than re-iterating the raw opponent_ids — the
        # raw list can include the booker, who must never be their own opponent.
        for opp_member in opponent_members[:max_opp]:
            db.session.add(SlotOpponent(
                slot_id=slot.id,
                member_id=opp_member.id,
                added_by_member_id=member.id,
                added_at=now,
            ))
            added_opponents.append(opp_member)

    # Mirror partners and opponents onto all group siblings — every booking in
    # a provisional group carries identical entries (the booker acknowledged
    # the mirror warning before reaching this point).
    mirror_removed_partners = []   # (Member, Slot) — partner withdrawn from a sibling
    mirror_removed_opps     = []   # (Member, Slot) — opponent removed from a sibling
    mirror_opp_slots        = {}   # opponent member_id -> [Slot] newly added to
    if bt_key == "competition" and slot.slot_group_id:
        new_pid_set = {pm.id for pm in partner_members}
        new_oid_set = {om.id for om in opponent_members}
        group_sibs = _group_dates_to_come(slot)
        for sib in group_sibs:
            sib_partners = (
                SlotPartner.query.filter_by(slot_id=sib.id)
                .filter(SlotPartner.withdrawn_at.is_(None)).all()
            )
            sib_pids = {p.member_id for p in sib_partners if p.member_id}
            for p in sib_partners:
                if p.member_id and p.member_id not in new_pid_set:
                    p.withdrawn_at = now
                    rm = Member.query.filter_by(id=p.member_id, active=True).first()
                    if rm:
                        mirror_removed_partners.append((rm, sib))
            for pm in partner_members:
                if pm.id not in sib_pids:
                    db.session.add(SlotPartner(
                        slot_id=sib.id, member_id=pm.id,
                        partner_type="member", joined_at=now,
                    ))
            sib_opps = SlotOpponent.query.filter_by(slot_id=sib.id, removed_at=None).all()
            sib_oids = {o.member_id for o in sib_opps if o.member_id}
            for o in sib_opps:
                if o.member_id and o.member_id not in new_oid_set:
                    o.removed_at = now
                    rm = Member.query.filter_by(id=o.member_id, active=True).first()
                    if rm:
                        mirror_removed_opps.append((rm, sib))
            for om in opponent_members:
                if om.id not in sib_oids:
                    db.session.add(SlotOpponent(
                        slot_id=sib.id, member_id=om.id,
                        added_by_member_id=member.id, added_at=now,
                    ))
                    mirror_opp_slots.setdefault(om.id, []).append(sib)

    # Optional partner entry: add named members and visitor entries
    if bt_cfg.get("partner_entry") == "optional":
        own_hours, partner_hours, visitor_hours = _hour_marks(slot, data, visitor_count)
        slot.booker_hours = own_hours
        for pm in opt_partner_members:
            db.session.add(SlotPartner(
                slot_id=slot.id,
                member_id=pm.id,
                partner_type="member",
                joined_at=now,
                hours=partner_hours.get(pm.id),
            ))
        for i in range(visitor_count):
            db.session.add(SlotPartner(
                slot_id=slot.id,
                member_id=None,
                partner_type="visitor",
                visitor_label="Visitor",
                joined_at=now,
                hours=visitor_hours[i],
            ))

    am_id, a_role = actor_info()
    write_audit("book", slot.id, am_id, a_role, subject_member_id=member.id)
    db.session.commit()

    if bt_cfg.get("notify_participant_on_booking"):
        all_players = [member] + partner_members if bt_key == "competition" else None
        if booking_status == "confirmed":
            send_booking_confirmation(member, slot, players=all_players)
            if bt_key == "competition":
                for pm in partner_members:
                    send_partner_added_notification(pm, slot, member)
            elif bt_cfg.get("partner_entry") == "optional":
                for pm in opt_partner_members:
                    send_partner_added_notification(
                        pm, slot, member, hours=partner_hours.get(pm.id))
        elif booking_status == "provisional":
            send_provisional_booking_confirmation(member, slot, players=all_players)
            for pm in partner_members:
                send_provisional_partner_notification(pm, slot, member, players=all_players)
    for opp in added_opponents:
        send_opponent_added_notification(opp, [slot] + mirror_opp_slots.get(opp.id, []), member.name)
    # Mirror fall-out: participants displaced from siblings by the group mirror
    for pm, sib in mirror_removed_partners:
        send_partner_removed_notification(pm, sib, member)
    for om, sib in mirror_removed_opps:
        send_opponent_removed_notification(om, sib, member.name)
    resp = {"ok": True, "grid_data": _fresh_grid(date_str)}
    if reallocation_occurred:
        alloc_note = "Rinks have been reallocated to accommodate your booking."
        resp["warning"] = f"{booking_warning} {alloc_note}".strip() if booking_warning else alloc_note
    elif booking_warning:
        resp["warning"] = booking_warning
    return jsonify(resp)


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------

@bp.route("/cancel", methods=["POST"])
@_member_or_kiosk_required
def cancel():
    member = _get_member()
    if not member:
        return jsonify({"ok": False, "error": "Members only."})

    data     = request.get_json() or {}
    slot_id  = data.get("slot_id")
    date_str = data.get("date", "")

    slot = Slot.query.options(joinedload(Slot.rink)).filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})

    # Cancel on either card of a double cancels the whole booking (decided
    # 16 Nov 2026). A member makes a double single through Edit, which keeps
    # the two-session competitions and a provisional group's dates alike.
    if slot.is_double_continuation and slot.primary_slot_id:
        primary = Slot.query.options(joinedload(Slot.rink)).filter_by(id=slot.primary_slot_id).first()
        if not primary or primary.cancelled_at:
            return jsonify({"ok": False, "error": "Slot not found."})
        slot = primary

    if slot.member_id != member.id:
        return jsonify({"ok": False, "error": "You can only cancel your own bookings."})

    if _is_closed_to_actor(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session can no longer be cancelled."})

    now = datetime.now(timezone.utc)

    # Collect active partners and opponents for notifications before cancelling
    active_partners = (
        SlotPartner.query
        .options(joinedload(SlotPartner.member))
        .filter_by(slot_id=slot.id)
        .filter(SlotPartner.withdrawn_at.is_(None))
        .all()
    )
    partner_members  = [p.member for p in active_partners if p.member]
    opponent_members = _active_opponent_members(slot.id)

    slot.cancelled_at = now
    slot.status = "cancelled"

    # Cancel all continuation slots
    for cont in Slot.query.filter_by(primary_slot_id=slot.id).filter(Slot.cancelled_at.is_(None)).all():
        cont.cancelled_at = now
        cont.status = "cancelled"

    group_after_slot_departure(slot)

    write_audit("cancel", slot.id, member.id, "member", subject_member_id=member.id)
    db.session.commit()

    send_cancellation_confirmation(member, slot)
    bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
    if bt_cfg.get("notify_participant_on_cancel"):
        for pm in partner_members:
            send_slot_cancelled_to_participant(pm, slot)
        for om in opponent_members:
            send_slot_cancelled_to_participant(om, slot)

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Confirm provisional
# ---------------------------------------------------------------------------

@bp.route("/confirm-provisional", methods=["POST"])
@_member_or_kiosk_required
def confirm_provisional():
    member = _get_member()
    if not member:
        return jsonify({"ok": False, "error": "Members only."})

    data     = request.get_json() or {}
    slot_id  = data.get("slot_id")
    date_str = data.get("date", "")

    slot = Slot.query.options(joinedload(Slot.rink)).filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})
    if slot.member_id != member.id:
        return jsonify({"ok": False, "error": "You can only confirm your own bookings."})
    if slot.status != "provisional":
        return jsonify({"ok": False, "error": "This slot is not provisional."})
    if not slot.slot_group_id:
        return jsonify({"ok": False, "error": "This slot is not part of a provisional group."})
    if _is_closed_to_actor(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session can no longer be confirmed."})

    now   = datetime.now(timezone.utc)
    group = slot.slot_group

    siblings = (
        Slot.query
        .options(joinedload(Slot.rink))
        .filter(
            Slot.slot_group_id == group.id,
            Slot.id != slot.id,
            Slot.cancelled_at.is_(None),
        )
        .all()
    )

    # Collect participants of the confirmed slot before commit (so they receive
    # the consolidated confirmation email matching the booker's).
    confirmed_partners = [
        p.member for p in SlotPartner.query
            .options(joinedload(SlotPartner.member))
            .filter_by(slot_id=slot.id)
            .filter(SlotPartner.withdrawn_at.is_(None))
            .all()
        if p.member
    ]
    confirmed_opponents = _active_opponent_members(slot.id)

    slot.status = "confirmed"
    for cont in Slot.query.filter_by(primary_slot_id=slot.id).filter(Slot.cancelled_at.is_(None)).all():
        cont.status = "confirmed"

    cancelled_slots = []
    sibling_detail = f"Cancelled because {slot_position(slot.id)} was confirmed"
    for sib in siblings:
        if _is_past_session(sib.date, sib.session_time):
            continue  # played, or about to be: left as it is
        sib.cancelled_at = now
        sib.status = "cancelled"
        for cont in Slot.query.filter_by(primary_slot_id=sib.id).filter(Slot.cancelled_at.is_(None)).all():
            cont.cancelled_at = now
            cont.status = "cancelled"
        cancelled_slots.append(sib)
        write_audit("cancel", sib.id, member.id, "member",
                    subject_member_id=sib.member_id, detail=sibling_detail)

    group.status = "confirmed"
    write_audit("confirm", slot.id, member.id, "member", subject_member_id=member.id)
    db.session.commit()

    if cancelled_slots:
        send_provisional_group_confirmed(member, slot, cancelled_slots)
    for pm in confirmed_partners:
        send_provisional_group_confirmed_participant(pm, member, slot, cancelled_slots, "partner")
    for om in confirmed_opponents:
        send_provisional_group_confirmed_participant(om, member, slot, cancelled_slots, "opponent")

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Join
# ---------------------------------------------------------------------------

@bp.route("/join", methods=["POST"])
@_member_or_kiosk_required
@_json_integrity_guard("Someone beat you to the last space — please check the event and try again.")
def join():
    member = _get_member()
    if not member:
        return jsonify({"ok": False, "error": "Members only."})

    data          = request.get_json() or {}
    slot_id       = data.get("slot_id")
    date_str      = data.get("date", "")
    partner_ids   = data.get("partner_ids") or []
    try:
        visitor_count = max(0, int(data.get("visitor_count") or 0))
    except (ValueError, TypeError):
        visitor_count = 0

    slot = Slot.query.options(
        joinedload(Slot.rink), joinedload(Slot.member)
    ).filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})

    if not slot.booking_type_joining_allowed:
        return jsonify({"ok": False, "error": "This slot does not allow joining."})

    if _is_past_session(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session is no longer bookable."})

    # Booking horizon — a member may only join within the type's horizon (staff exempt).
    bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
    horizon = resolve_booking_horizon(bt_cfg)
    last_bookable = horizon_last_date(get_today(), horizon)
    if slot.date > last_bookable and not _current_is_staff():
        return jsonify({"ok": False, "error": f"This opens for joining on {booking_opens_date(slot.date, horizon):%a %-d %b}."})

    # Can't join your own slot (you're the booker)
    if slot.member_id == member.id:
        return jsonify({"ok": False, "error": "You are already the booker of this slot."})

    # Already an active participant?
    if SlotPartner.query.filter_by(
        slot_id=slot.id, member_id=member.id
    ).filter(SlotPartner.withdrawn_at.is_(None)).first():
        return jsonify({"ok": False, "error": "You are already in this slot."})

    is_rollup = slot.booking_type_key == "rollup"

    # Guests (named members + visitors) may be brought along only on roll-ups.
    # Any other joinable type: the caller joins alone.
    partner_members = []
    if is_rollup:
        active_ids = {
            p.member_id
            for p in SlotPartner.query.filter_by(slot_id=slot.id)
            .filter(SlotPartner.withdrawn_at.is_(None)).all()
            if p.member_id is not None
        }
        if len(set(partner_ids)) != len(partner_ids):
            return jsonify({"ok": False, "error": "Duplicate partners are not allowed."})
        for pid in partner_ids:
            pm = Member.query.filter_by(id=pid, active=True).first()
            if not pm:
                return jsonify({"ok": False, "error": "One or more partners could not be found."})
            if pm.id == member.id:
                return jsonify({"ok": False, "error": "You cannot add yourself as a partner."})
            if pm.id == slot.member_id:
                return jsonify({"ok": False, "error": f"{pm.name} is already the booker of this Roll-up."})
            if pm.id in active_ids:
                return jsonify({"ok": False, "error": f"{pm.name} is already in this Roll-up."})
            partner_members.append(pm)
    else:
        partner_ids, visitor_count = [], 0

    # Capacity check — the joiner plus any guests must fit the remaining seats.
    active_count = SlotPartner.query.filter_by(
        slot_id=slot.id
    ).filter(SlotPartner.withdrawn_at.is_(None)).count()
    seats_needed = 1 + len(partner_members) + visitor_count  # caller + guests

    if is_rollup:
        current_count = active_count + 1  # +1 for owner
        max_p = slot.max_players or 0
        if slot.manually_closed:
            return jsonify({"ok": False, "error": "This Roll-up is closed."})
        if max_p > 0 and current_count + seats_needed > max_p:
            spaces = max(0, max_p - current_count)
            if spaces <= 0:
                return jsonify({"ok": False, "error": "This Roll-up is full."})
            return jsonify({"ok": False, "error": (
                f"Only {spaces} space{'' if spaces == 1 else 's'} left in this Roll-up."
            )})

    # Session clash — the caller and each named guest must be free this session.
    if _session_clash(member.id, slot.date, slot.session_time, exclude_slot_id=slot.id):
        return jsonify({"ok": False, "error": "You already have a booking in this session."})
    for pm in partner_members:
        if _session_clash(pm.id, slot.date, slot.session_time, exclude_slot_id=slot.id):
            return jsonify({"ok": False, "error": f"{pm.name} already has a booking in this session."})

    now = datetime.now(timezone.utc)
    own_hours, partner_hours, visitor_hours = _hour_marks(slot, data, visitor_count)
    db.session.add(SlotPartner(
        slot_id=slot.id,
        member_id=member.id,
        partner_type="member",
        joined_at=now,
        hours=own_hours,
    ))
    write_audit("join", slot.id, member.id, "member", subject_member_id=member.id)
    for pm in partner_members:
        db.session.add(SlotPartner(
            slot_id=slot.id,
            member_id=pm.id,
            partner_type="member",
            joined_at=now,
            hours=partner_hours.get(pm.id),
        ))
        write_audit("join", slot.id, member.id, "member", subject_member_id=pm.id)
    for i in range(visitor_count):
        db.session.add(SlotPartner(
            slot_id=slot.id,
            member_id=None,
            partner_type="visitor",
            visitor_label="Visitor",
            joined_at=now,
            hours=visitor_hours[i],
        ))

    # Capacity recount under our write lock (SQLite single-writer): a concurrent
    # joiner who committed after our count above could push the roll-up past
    # max_players. Re-count now — our own rows are included — and roll back rather
    # than overfill. (Postgres caveat: under READ COMMITTED this needs SELECT ...
    # FOR UPDATE on the slot or a serializable transaction.)
    if is_rollup and (slot.max_players or 0) > 0:
        db.session.flush()
        total_now = 1 + SlotPartner.query.filter_by(   # +1 for the owner
            slot_id=slot.id
        ).filter(SlotPartner.withdrawn_at.is_(None)).count()
        if total_now > slot.max_players:
            db.session.rollback()
            return jsonify({"ok": False, "error": "Sorry, this Roll-up has just filled up."})
    # Read again under the write lock: the booking may have been cancelled
    # between the check at the top and now.
    db.session.flush()
    if db.session.query(Slot.cancelled_at).filter(Slot.id == slot.id).scalar() is not None:
        db.session.rollback()
        return jsonify({"ok": False, "error": "This booking has just been cancelled."})
    db.session.commit()

    send_join_confirmation(member, slot, hours=own_hours)
    for pm in partner_members:
        send_partner_added_notification(pm, slot, member, hours=partner_hours.get(pm.id))
    if is_rollup and slot.member:
        send_rollup_join_to_booker(slot.member, member, slot)

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Leave
# ---------------------------------------------------------------------------

@bp.route("/leave", methods=["POST"])
@_member_or_kiosk_required
def leave():
    member = _get_member()
    if not member:
        return jsonify({"ok": False, "error": "Members only."})

    data     = request.get_json() or {}
    slot_id  = data.get("slot_id")
    date_str = data.get("date", "")

    slot = Slot.query.options(
        joinedload(Slot.rink), joinedload(Slot.member)
    ).filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})

    if _is_past_session(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session cannot be modified."})

    # A pool event is left through pool_leave, which also gives back a rink the
    # event no longer needs.
    bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
    if bt_cfg.get("pool_booking") and slot.batch_id is not None:
        return jsonify({"ok": False, "error": "Use Leave event for this booking."})

    partner_rec = SlotPartner.query.filter_by(
        slot_id=slot.id, member_id=member.id
    ).filter(SlotPartner.withdrawn_at.is_(None)).first()
    if not partner_rec:
        return jsonify({"ok": False, "error": "You are not in this slot."})

    now = datetime.now(timezone.utc)
    partner_rec.withdrawn_at = now
    write_audit("leave", slot.id, member.id, "member", subject_member_id=member.id)
    _withdraw_from_group_dates(slot, member.id, now, "leave", member.id, "member")
    db.session.commit()

    send_leave_confirmation(member, slot)
    # Any booking with an owner, not just a roll-up. Requirements 9.3 says the
    # booker is notified when a partner withdraws and puts no type on it; the
    # test here was booking_type_key == "rollup", so a competition partner or a
    # reserved-rink player could drop out in silence and the booker — the one
    # person who can name a replacement — was never told. Pool events fall out
    # naturally: they have no owner, so slot.member is None. The identity guard
    # is for the pool-join case, the one place a booker is also a SlotPartner.
    if slot.member and slot.member_id != member.id:
        send_partner_left_to_booker(slot.member, member, slot)
    if slot.booking_type_key == "competition":
        _tell_others_named(slot, member.name, {member.id, slot.member_id})

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Rollup — toggle closed
# ---------------------------------------------------------------------------

@bp.route("/rollup/toggle-close", methods=["POST"])
@_member_or_kiosk_required
def rollup_toggle_close():
    member = _get_member()
    if not member:
        return jsonify({"ok": False, "error": "Members only."})

    data     = request.get_json() or {}
    slot_id  = data.get("slot_id")
    date_str = data.get("date", "")

    rollup_close_allowed = current_app.config["APP_CONFIG"]["SETTINGS"].get("rollup", {}).get("rollup_close_allowed", True)

    slot = Slot.query.filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})
    if slot.booking_type_key != "rollup":
        return jsonify({"ok": False, "error": "Not a roll-up slot."})
    if slot.member_id != member.id:
        return jsonify({"ok": False, "error": "Not your roll-up."})
    if _is_past_session(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "Session has passed."})
    if not rollup_close_allowed and not slot.manually_closed:
        return jsonify({"ok": False, "error": "Closing roll-ups is not permitted."})

    slot.manually_closed = not slot.manually_closed
    am_id, a_role = actor_info()
    write_audit("edit", slot.id, am_id, a_role, subject_member_id=slot.member_id)
    db.session.commit()

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Rollup — organiser leaves, handing over to another member
# ---------------------------------------------------------------------------

@bp.route("/rollup/hand-over", methods=["POST"])
@_member_or_kiosk_required
def rollup_hand_over():
    """The roll-up organiser leaves and hands ownership to a named member who has
    joined. The chosen member is promoted to booker (their participant record is
    withdrawn); the old organiser is removed. To leave without a successor the
    organiser simply cancels the roll-up (a separate action)."""
    member = _get_member()
    if not member:
        return jsonify({"ok": False, "error": "Members only."})

    data         = request.get_json() or {}
    slot_id      = data.get("slot_id")
    date_str     = data.get("date", "")
    new_owner_id = data.get("new_owner_id")

    slot = Slot.query.options(
        joinedload(Slot.rink), joinedload(Slot.member)
    ).filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})
    if slot.booking_type_key != "rollup":
        return jsonify({"ok": False, "error": "Not a roll-up slot."})
    if slot.member_id != member.id:
        return jsonify({"ok": False, "error": "Only the organiser can hand over this roll-up."})
    if _is_past_session(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session can no longer be modified."})

    sp = (SlotPartner.query
          .options(joinedload(SlotPartner.member))
          .filter_by(slot_id=slot.id, member_id=new_owner_id, partner_type="member")
          .filter(SlotPartner.withdrawn_at.is_(None))
          .first())
    if not sp or not sp.member:
        return jsonify({"ok": False, "error": "Please choose a member who has joined this roll-up."})

    new_owner = sp.member
    now = datetime.now(timezone.utc)
    slot.member_id  = new_owner.id   # promote the chosen member to organiser
    slot.booker_hours = sp.hours     # their hour mark moves with them
    sp.withdrawn_at = now            # they are the owner now, not a partner
    am_id, a_role = actor_info()
    write_audit("edit", slot.id, am_id, a_role, subject_member_id=new_owner.id)
    db.session.commit()

    send_rollup_handed_over(new_owner, slot, member)
    send_leave_confirmation(member, slot)

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Rollup — remove a partner
# ---------------------------------------------------------------------------

@bp.route("/rollup/remove-partner", methods=["POST"])
@_member_or_kiosk_required
def rollup_remove_partner():
    member = _get_member()
    if not member:
        return jsonify({"ok": False, "error": "Members only."})

    data       = request.get_json() or {}
    slot_id    = data.get("slot_id")
    partner_id = data.get("partner_id")
    reason     = (data.get("reason") or "").strip() or None
    date_str   = data.get("date", "")

    slot = Slot.query.options(
        joinedload(Slot.rink), joinedload(Slot.member)
    ).filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})
    if slot.booking_type_key != "rollup":
        return jsonify({"ok": False, "error": "Not a roll-up slot."})
    if slot.member_id != member.id:
        return jsonify({"ok": False, "error": "Not your roll-up."})
    if _is_past_session(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "Session has passed."})

    partner_rec = (
        SlotPartner.query
        .options(joinedload(SlotPartner.member))
        .filter_by(id=partner_id, slot_id=slot.id)
        .filter(SlotPartner.withdrawn_at.is_(None))
        .first()
    )
    if not partner_rec:
        return jsonify({"ok": False, "error": "Partner not found."})

    removed_member     = partner_rec.member
    now                = datetime.now(timezone.utc)
    partner_rec.removal_reason = reason
    partner_rec.withdrawn_at   = now
    am_id, a_role = actor_info()
    write_audit("edit", slot.id, am_id, a_role, subject_member_id=slot.member_id)
    db.session.commit()

    if removed_member:
        send_rollup_partner_removed(removed_member, slot, member, reason)

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Staff: remove a participant from a slot (pool event, roll-up, or reserved)
# ---------------------------------------------------------------------------

@bp.route("/staff/remove-participant", methods=["POST"])
@_member_or_kiosk_required
def staff_remove_participant():
    """Staff (admin or elevated steward) withdraw one participant from a booking
    that continues — chiefly to trim a pool (ladder) event, but works for any
    slot's active SlotPartner. Identified by the globally-unique SlotPartner id."""
    if not _current_is_staff():
        return jsonify({"ok": False, "error": "Staff only."})

    data     = request.get_json() or {}
    sp_id    = data.get("sp_id")
    date_str = data.get("date", "")

    sp = (SlotPartner.query
          .options(joinedload(SlotPartner.member),
                   joinedload(SlotPartner.slot).joinedload(Slot.rink))
          .filter_by(id=sp_id)
          .filter(SlotPartner.withdrawn_at.is_(None))
          .first())
    if not sp:
        return jsonify({"ok": False, "error": "Participant not found."})
    slot = sp.slot
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})
    if _is_closed_to_actor(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session can no longer be modified."})

    removed_member = sp.member
    now = datetime.now(timezone.utc)
    sp.withdrawn_at = now
    am_id, a_role = _staff_audit_actor()
    write_audit("edit", slot.id, am_id, a_role, subject_member_id=sp.member_id)
    if sp.member_id:
        _withdraw_from_group_dates(slot, sp.member_id, now, "edit", am_id, a_role)

    # Pools: shrink any now-surplus auto-allocated rink(s) after the removal.
    bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
    if bt_cfg.get("pool_booking") and slot.batch_id is not None:
        pool_slots = _pool_get_slots(slot.batch_id, slot.booking_type_key, slot.date, slot.session_time)
        if pool_slots:
            anchor = _pool_anchor(pool_slots)
            max_players = bt_cfg.get("max_players", 4)
            current = pool_slots
            while _pool_auto_deallocate(anchor, current, max_players, now):
                current = _pool_get_slots(slot.batch_id, slot.booking_type_key, slot.date, slot.session_time)

    db.session.commit()

    if removed_member:
        staff_name, staff_role, staff_mail = _staff_identity()
        send_participant_removed_by_staff(
            removed_member, slot, staff_name, staff_role, staff_mail,
        )
        # The owner is told as well. Only the removed player was, so a steward
        # trimming a roll-up or taking a partner off a competition left the
        # booker's own booking changed underneath them with no word of it. Pool
        # events have no owner and are skipped by slot.member being None, which
        # is right: trimming a ladder is exactly what this route is mostly for.
        if slot.member and slot.member_id != removed_member.id:
            send_partner_left_to_booker(
                slot.member, removed_member, slot,
                staff_name, staff_role, staff_mail,
            )
    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Pool booking helpers
# ---------------------------------------------------------------------------

def _withdraw_from_group_dates(slot, member_id, now, action, actor_id, actor_role):
    """A provisional group's dates name the same players (requirements, Group
    consistency): a member withdrawn from one date is withdrawn from every
    other live date of the group as well, each with its own audit row."""
    for sib in _group_dates_to_come(slot):
        rows = SlotPartner.query.filter_by(slot_id=sib.id, member_id=member_id) \
            .filter(SlotPartner.withdrawn_at.is_(None)).all()
        for r in rows:
            r.withdrawn_at = now
        if rows:
            write_audit(action, sib.id, actor_id, actor_role, subject_member_id=member_id)


def _pool_get_slots(batch_id, bt_key, slot_date, session_time):
    """Return all non-cancelled slots in this pool, ordered by id.

    Thin wrapper over the shared app.pool.pool_slots so the booking routes, the
    staff cancel routes and the batch pipeline all agree on what a pool event is.
    """
    from app.pool import pool_slots
    return pool_slots(batch_id, bt_key, slot_date, session_time)


def _pool_anchor(slots):
    """The slot the participants hang off — lowest-id NON-auto slot (falling back
    to lowest-id overall). Thin wrapper over the shared app.pool.pool_anchor.

    Must be used everywhere the anchor is resolved: plain ``slots[0]`` (lowest-id
    OVERALL) diverges from this once a reshape mints high-id non-auto rinks while
    an auto slot survives, which would split-brain join/leave against the anchor
    the batch pipeline and staff routes use.
    """
    from app.pool import pool_anchor
    return pool_anchor(slots)


def _pool_count(anchor_id):
    """Return current active participant count for a pool (all on anchor slot)."""
    return SlotPartner.query.filter_by(
        slot_id=anchor_id
    ).filter(SlotPartner.withdrawn_at.is_(None)).count()


def _pool_free_rinks(slot_date, session_time):
    """Return list of Rink objects not occupied in this session.

    Derived closures are deliberately NOT filtered out. Every caller is expanding
    a pool event that already sits in this session, and the rule is that
    auto-allocation may not START an event in a mapped-closed session but may
    grow one already there — the event's presence is what opened the session. Skip
    the map cells here and a batch Mixed Drive on a normally-shut Sunday would
    stop growing the moment the next member joined: its own rink is occupied and
    every other cell in the session is mapped-closed, so the join would succeed
    and find no rink to allocate.

    (Nothing starts a pool event through this function. Events arrive by batch
    upload, which is staff and exempt, and a real slot always beats the map.)
    """
    all_rinks = Rink.query.filter_by(active=True).all()
    occupied = {
        s.rink_id for s in
        Slot.query.filter_by(date=slot_date, session_time=session_time)
        .filter(Slot.cancelled_at.is_(None)).all()
    }
    return [r for r in all_rinks if r.id not in occupied]


def _pool_hours_full(anchor_id, joining, rinks, max_players, included=False):
    """Error text if the people joining a ladder do not fit their hour, else None.

    joining is the stored hour value of each person (None for "2 games"); rinks
    is how many the event will hold once they are in. included says their rows
    are already flushed and so already in the counts. Only an hour somebody is
    joining is checked, so an hour left over-full by a rink staff took away does
    not stop people joining the other one.
    """
    joining = list(joining)
    want2 = sum(1 for h in joining if h == hours_mod.SECOND)
    want1 = len(joining) - want2
    have1, have2 = hours_mod.hour_counts(anchor_id)
    if included:
        have1, have2 = have1 - want1, have2 - want2
    places = hours_mod.per_hour_places(rinks, max_players)
    for n, want, have, other_free in (
        (1, want1, have1, places - have2 - want2), (2, want2, have2, places - have1 - want1),
    ):
        if not want or have + want <= places:
            continue
        left = max(0, places - have)
        msg = (f"Hour {n} is full" if left == 0
               else f"Only {left} place{'' if left == 1 else 's'} left in hour {n}")
        if other_free > 0:
            msg += f" — hour {3 - n} still has room"
        return msg + "."
    return None


def _build_auto_alloc_slot(anchor, new_rink_id, now):
    """Build a new auto-allocated Slot copying the booking type snapshot from anchor."""
    return Slot(
        rink_id=new_rink_id,
        session_time=anchor.session_time,
        date=anchor.date,
        member_id=None,
        created_by_role="staff",
        created_at=now,
        status="confirmed",
        batch_id=anchor.batch_id,
        auto_allocated=True,
        line1=anchor.line1,
        line2=anchor.line2,
        line3=anchor.line3,
        booking_type_key=anchor.booking_type_key,
        booking_type_display_name=anchor.booking_type_display_name,
        booking_type_background_colour=anchor.booking_type_background_colour,
        booking_type_border_colour=anchor.booking_type_border_colour,
        booking_type_text_colour=anchor.booking_type_text_colour,
        booking_type_partner_entry=anchor.booking_type_partner_entry,
        booking_type_provisional_allowed=anchor.booking_type_provisional_allowed,
        booking_type_joining_allowed=anchor.booking_type_joining_allowed,
        booking_type_has_owner=anchor.booking_type_has_owner,
        booking_type_member_create_allowed=anchor.booking_type_member_create_allowed,
        booking_type_member_create_only_when_full=anchor.booking_type_member_create_only_when_full,
        booking_type_can_trigger_reallocation=anchor.booking_type_can_trigger_reallocation,
        booking_type_reallocation_allowed=anchor.booking_type_reallocation_allowed,
        booking_type_hour_choice=anchor.booking_type_hour_choice,
        booking_type_line1_source=anchor.booking_type_line1_source,
        booking_type_line2_source=anchor.booking_type_line2_source,
        booking_type_line3_source=anchor.booking_type_line3_source,
        booking_type_line1_style=anchor.booking_type_line1_style,
        booking_type_line2_style=anchor.booking_type_line2_style,
        booking_type_line3_style=anchor.booking_type_line3_style,
        booking_type_line1_size=anchor.booking_type_line1_size,
        booking_type_line2_size=anchor.booking_type_line2_size,
        booking_type_line3_size=anchor.booking_type_line3_size,
    )


def _pool_auto_deallocate(anchor, pool_slots, max_players, now):
    """Cancel the most recently auto-allocated slot if pool fits in one fewer rink.

    May run multiple times (called in a loop by leave route). Returns True if a
    slot was cancelled (not yet committed). Thin wrapper over the shared helper.
    """
    from app.pool import pool_auto_deallocate
    return pool_auto_deallocate(anchor, pool_slots, max_players, now)


# ---------------------------------------------------------------------------
# Pool join / leave
# ---------------------------------------------------------------------------

@bp.route("/pool-join", methods=["POST"])
@_member_or_kiosk_required
@_json_integrity_guard("Someone beat you to the last space — please check the event and try again.")
def pool_join():
    data        = request.get_json() or {}
    slot_id     = data.get("slot_id")
    date_str    = data.get("date", "")
    partner_ids = data.get("partner_ids") or []

    # Staff proxy: a steward signs a member into the event for them, exactly as
    # /create lets them make a booking for one. Without it there is no path at
    # all — at the kiosk no member is identified when the steward is elevated,
    # and a steward on their own phone could only add somebody by joining
    # alongside them, which puts the steward in the ladder too.
    proxy_member_id = data.get("proxy_member_id")
    # A booking for someone else, sent by a caller no longer staff (the
    # elevation lapsed since the page was drawn), is refused rather than made
    # in the caller's own name.
    if proxy_member_id and not _current_is_staff():
        return jsonify(ok=False, error="Steward privileges have timed out.",
                       steward_elevation_expired=True), 401
    if proxy_member_id:
        try:
            member = Member.query.filter_by(id=int(proxy_member_id), active=True).first()
        except (TypeError, ValueError):
            member = None
        if not member:
            return jsonify({"ok": False, "error": "Proxy member not found or inactive."})
        is_proxy = True
    else:
        member = _get_member()
        if not member:
            return jsonify({"ok": False, "error": "Members only."})
        is_proxy = False

    slot = Slot.query.filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})

    if slot.batch_id is None:
        return jsonify({"ok": False, "error": "Slot not found."})

    bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
    if not bt_cfg.get("pool_booking") or not bt_cfg.get("pool_member_joining"):
        return jsonify({"ok": False, "error": "This slot does not support member joining."})

    if _is_past_session(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session can no longer be joined."})

    # Booking horizon — a member may only join within the type's horizon (staff exempt).
    horizon = resolve_booking_horizon(bt_cfg)
    last_bookable = horizon_last_date(get_today(), horizon)
    if slot.date > last_bookable and not _current_is_staff():
        return jsonify({"ok": False, "error": f"This opens for joining on {booking_opens_date(slot.date, horizon):%a %-d %b}."})

    pool_slots = _pool_get_slots(slot.batch_id, slot.booking_type_key, slot.date, slot.session_time)
    if not pool_slots:
        return jsonify({"ok": False, "error": "Slot not found."})
    anchor = _pool_anchor(pool_slots)

    # Already in pool?
    already = SlotPartner.query.filter_by(
        slot_id=anchor.id, member_id=member.id
    ).filter(SlotPartner.withdrawn_at.is_(None)).first()
    if already:
        return jsonify({"ok": False, "error": (
            f"{member.name} is already in this event." if is_proxy
            else "You are already in this event."
        )})

    max_players   = bt_cfg.get("max_players", 4)
    spare_reserve = bt_cfg.get("pool_spare_rink_reserve", 2)
    count         = _pool_count(anchor.id)
    capacity      = max_players * len(pool_slots)
    free_rinks    = _pool_free_rinks(slot.date, slot.session_time)

    # Guests: for pool types that opt in (ladder), one member may sign up other
    # members alongside themselves. Each is an independent participant (they can
    # leave on their own). Restricted to named members — no visitors in a pool,
    # since a pool has no booker to clear an orphaned visitor entry.
    partner_members = []
    if bt_cfg.get("pool_member_guests"):
        active_ids = {
            p.member_id
            for p in SlotPartner.query.filter_by(slot_id=anchor.id)
            .filter(SlotPartner.withdrawn_at.is_(None)).all()
            if p.member_id is not None
        }
        if len(set(partner_ids)) != len(partner_ids):
            return jsonify({"ok": False, "error": "Duplicate players are not allowed."})
        for pid in partner_ids:
            pm = Member.query.filter_by(id=pid, active=True).first()
            if not pm:
                return jsonify({"ok": False, "error": "One or more players could not be found."})
            if pm.id == member.id:
                return jsonify({"ok": False, "error": (
                    f"{pm.name} is already being added." if is_proxy
                    else "You cannot add yourself as a guest."
                )})
            if pm.id in active_ids:
                return jsonify({"ok": False, "error": f"{pm.name} is already in this event."})
            partner_members.append(pm)

    # Hour choice (ladder): each person joining says two games if space permits,
    # one game in hour 1 or one game in hour 2 (see app/hours.py). Required, with
    # no default — it fixes when they turn up, so nobody is given one by omission.
    hour_mode  = anchor.booking_type_hour_choice == hours_mod.FIRST_SECOND
    hours_for  = {}                                       # member id -> stored value
    if hour_mode:
        guest_choices = data.get("partner_hours") or {}
        if not isinstance(guest_choices, dict):
            guest_choices = {}
        for m, raw in [(member, data.get("hours"))] + [
            (pm, guest_choices.get(str(pm.id))) for pm in partner_members
        ]:
            chosen, ok = hours_mod.parse_ladder_choice(raw)
            if not ok:
                return jsonify({"ok": False, "error": (
                    "Please choose how many games you want to play."
                    if m.id == member.id and not is_proxy
                    else f"Please choose how many games {m.name} wants to play."
                )})
            hours_for[m.id] = chosen

    # Capacity: seat the whole group or nobody. A pool grows by auto-allocating
    # rinks, so the real limit is how many free rinks remain after the reserve.
    group        = 1 + len(partner_members)               # joiner + guests
    allowed_new  = max(0, len(free_rinks) - spare_reserve)  # rinks we may still open
    spaces_avail = (capacity - count) + allowed_new * max_players
    if spaces_avail <= 0:
        return jsonify({"ok": False, "error": "Sorry, this event is full."})
    if group > spaces_avail:
        return jsonify({"ok": False, "error": (
            f"Only room for {spaces_avail} more "
            f"player{'' if spaces_avail == 1 else 's'} right now — please add fewer."
        )})

    # Each hour holds half the places. A new rink is taken only when the whole
    # event is full, so an hour that is full while the other has room is simply
    # not on offer: the answer is the other hour, not another rink.
    if hour_mode:
        rinks_after = max(len(pool_slots), -(-(count + group) // max_players))
        hour_err = _pool_hours_full(anchor.id, hours_for.values(), rinks_after, max_players)
        if hour_err:
            return jsonify({"ok": False, "error": hour_err})

    # Session clash — the joiner and each guest must be free this session.
    if _session_clash(member.id, slot.date, slot.session_time):
        return jsonify({"ok": False, "error": (
            f"{member.name} already has a booking in this session." if is_proxy
            else "You already have a booking in this session."
        )})
    for pm in partner_members:
        if _session_clash(pm.id, slot.date, slot.session_time):
            return jsonify({"ok": False, "error": f"{pm.name} already has a booking in this session."})

    now = datetime.now(timezone.utc)
    for m in [member] + partner_members:
        db.session.add(SlotPartner(
            slot_id=anchor.id,
            member_id=m.id,
            partner_type="member",
            joined_at=now,
            hours=hours_for.get(m.id),
        ))
    db.session.flush()

    # Capacity recount under our write lock. SQLite is single-writer, so once this
    # flush holds RESERVED no other writer can commit until we finish — meaning a
    # re-read now sees the true state, including our own rows and any joiner who
    # committed between our reads above and this flush. If the pool no longer has
    # room for the group we just inserted, roll the whole thing back rather than
    # seat players with nowhere to sit. (Postgres caveat: under READ COMMITTED this
    # recount is not watertight — it needs SELECT ... FOR UPDATE on the anchor slot
    # or a serializable transaction. Revisit when migrating off SQLite.)
    pool_slots_now = _pool_get_slots(slot.batch_id, slot.booking_type_key, slot.date, slot.session_time)
    # The anchor was resolved before the lock; a steward cancelling that rink
    # in between moves the players to another one, and our rows would sit on
    # the cancelled rink. Read it again and let the member try again.
    if not pool_slots_now or _pool_anchor(pool_slots_now).id != anchor.id:
        db.session.rollback()
        return jsonify({"ok": False, "error": "The event has just changed. Please try again."})
    count_now      = _pool_count(anchor.id)
    free_now       = _pool_free_rinks(slot.date, slot.session_time)
    allowed_now    = max(0, len(free_now) - spare_reserve)
    if count_now - max_players * len(pool_slots_now) > allowed_now * max_players:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Sorry, this event has just filled up."})

    # Auto-allocate as many new rinks as the whole group needs (may be zero), from
    # the freshly re-read counts so the rink total tracks the real participant total.
    required_rinks = -(-count_now // max_players)   # ceil division
    rinks_to_add   = max(0, required_rinks - len(pool_slots_now))
    # The hours, recounted under the same lock and for the same reason: our own
    # rows are in the counts now, so nothing more is added to them.
    if hour_mode and _pool_hours_full(
        anchor.id, hours_for.values(), max(required_rinks, len(pool_slots_now)),
        max_players, included=True,
    ):
        db.session.rollback()
        return jsonify({"ok": False, "error": "Sorry, that hour has just filled up."})
    for rink in random.sample(free_now, rinks_to_add):
        db.session.add(_build_auto_alloc_slot(anchor, rink.id, now))

    am_id, a_role = _staff_audit_actor() if is_proxy else (member.id, "member")
    write_audit("join", anchor.id, am_id, a_role, subject_member_id=member.id)
    for pm in partner_members:
        write_audit("join", anchor.id, am_id, a_role, subject_member_id=pm.id)
    db.session.commit()
    staff_name, staff_role, _ = _staff_identity() if is_proxy else (None, None, None)
    send_join_confirmation(member, anchor, added_by_name=staff_name, added_by_role=staff_role,
                           hours=hours_for.get(member.id))
    for pm in partner_members:
        send_partner_added_notification(pm, anchor, member, hours=hours_for.get(pm.id))
    resp = {"ok": True, "grid_data": _fresh_grid(date_str)}
    if hour_mode:
        # Say what they have been given: "2 games" is a request, and whether the
        # second is theirs depends on who joined before them.
        from app.main.routes import _format_session_time
        rows  = (SlotPartner.query.filter_by(slot_id=anchor.id)
                 .filter(SlotPartner.withdrawn_at.is_(None)).all())
        rinks = len(_pool_get_slots(anchor.batch_id, anchor.booking_type_key, anchor.date, anchor.session_time))
        marks = hours_mod.ladder_marks(rows, rinks, max_players)
        mine  = next((r for r in rows if r.member_id == member.id), None)
        if mine:
            resp["note"] = hours_mod.ladder_joined_note(
                mine.hours, marks.get(mine.id, ""),
                _format_session_time(anchor.session_time),
                _format_session_time(anchor.session_time + 100),
                name=member.name if is_proxy else None,
            )
    return jsonify(resp)


@bp.route("/pool-leave", methods=["POST"])
@_member_or_kiosk_required
def pool_leave():
    member = _get_member()
    if not member:
        return jsonify({"ok": False, "error": "Members only."})

    data     = request.get_json() or {}
    slot_id  = data.get("slot_id")
    date_str = data.get("date", "")

    slot = Slot.query.filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})

    if slot.batch_id is None:
        return jsonify({"ok": False, "error": "Slot not found."})

    if _is_past_session(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session cannot be modified."})

    pool_slots = _pool_get_slots(slot.batch_id, slot.booking_type_key, slot.date, slot.session_time)
    if not pool_slots:
        return jsonify({"ok": False, "error": "Slot not found."})
    anchor = _pool_anchor(pool_slots)

    partner_rec = SlotPartner.query.filter_by(
        slot_id=anchor.id, member_id=member.id
    ).filter(SlotPartner.withdrawn_at.is_(None)).first()
    if not partner_rec:
        return jsonify({"ok": False, "error": "You are not in this event."})

    bt_cfg      = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
    max_players = bt_cfg.get("max_players", 4)

    now = datetime.now(timezone.utc)
    partner_rec.withdrawn_at = now
    db.session.flush()

    # Auto-deallocate iteratively until pool fits remaining rinks
    current_pool = list(pool_slots)
    while _pool_auto_deallocate(anchor, current_pool, max_players, now):
        db.session.flush()
        current_pool = [s for s in current_pool if not s.cancelled_at]

    write_audit("leave", anchor.id, member.id, "member", subject_member_id=member.id)
    db.session.commit()
    send_cancellation_confirmation(member, anchor)
    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Member search (staff proxy)
# ---------------------------------------------------------------------------

@bp.route("/member-search")
@_member_or_kiosk_required
def member_search():
    """Staff-only: search active members by name or WHOLE card number.

    This is the one search box where a card number is worth accepting: the
    member is standing at the desk holding the card, and staff are the people
    who need to tell two members of the same name apart. The member-facing
    partner and opponent boxes deliberately do NOT accept a number — a booker
    knows who they are playing with by name and would not know their card
    number, so the lookup buys them nothing and gives every logged-in member a
    card-number-to-name map the kiosk gate does not cover.

    Whole numbers only, so this cannot be walked two digits at a time into a
    directory of the membership. Card numbers are not unique in the schema — a
    reissued number stays live on the old record until the next sync — so this
    is a filter, not a lookup, and a number held twice offers both names to
    choose between.
    """
    if not _current_is_staff():
        return jsonify(ok=False, error="Steward privileges have timed out.",
                       steward_elevation_expired=True), 401
    from app.utils import refresh_steward_elevation
    refresh_steward_elevation()
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"members": []})
    results = (
        Member.query
        .filter(Member.active == True,
                or_(Member.name.ilike(f"%{q}%"), Member.card_number == q))
        .order_by(Member.name)
        .limit(20)
        .all()
    )
    return jsonify({"members": [{"id": m.id, "name": m.name} for m in results]})


# ---------------------------------------------------------------------------
# My bookings (for copy-booking feature)
# ---------------------------------------------------------------------------

@bp.route("/my-bookings")
@_member_or_kiosk_required
def my_bookings():
    """Return primary slots owned by the current (or proxy) member, to copy from.

    Cancelled bookings are included from today on, so a member changing rink
    cancels and then copies the cancelled booking onto the new rink. Past
    cancelled bookings are left out.

    Staff may pass ?member_id= to list a specific member's bookings.
    """
    from app.main.routes import _format_session_time
    from app.utils import refresh_steward_elevation
    member_id_param = request.args.get("member_id")
    if member_id_param:
        if not _current_is_staff():
            return jsonify(ok=False, error="Steward privileges have timed out.",
                           steward_elevation_expired=True), 401
        refresh_steward_elevation()
        try:
            member = Member.query.filter_by(id=int(member_id_param), active=True).first()
        except (ValueError, TypeError):
            member = None
    else:
        member = _get_member()
    if not member:
        return jsonify({"bookings": []})

    from sqlalchemy import or_
    today = get_today()
    slots = (
        Slot.query
        .options(
            joinedload(Slot.rink),
            joinedload(Slot.partners).joinedload(SlotPartner.member),
            joinedload(Slot.opponents).joinedload(SlotOpponent.member),
        )
        .filter(
            Slot.member_id == member.id,
            Slot.is_double_continuation == False,
            or_(Slot.cancelled_at.is_(None), Slot.date >= today),
        )
        .order_by(Slot.date.desc(), Slot.session_time)
        .limit(120)
        .all()
    )
    # Selected newest-first so the limit keeps the most RECENT 120, then
    # presented oldest-first: dates read naturally that way, and it matches the
    # My Bookings panel, which a member may well have just been looking at.
    # Re-sorting rather than reversing, so session_time stays ascending within
    # a date instead of being flipped with it.
    slots.sort(key=lambda s: (s.date, s.session_time))

    pool_types = {k for k, v in current_app.config["APP_CONFIG"]["BOOKING_TYPES"].items()
                  if v.get("pool_booking")}
    singles_types = _singles_types()

    bookings = []
    for slot in slots:
        # A partner who has since left the club is dropped from this list
        # entirely, not shown with an empty name. Deactivation scrubs the name
        # and deliberately leaves past bookings alone, so they are still a
        # partner on this slot; but /create refuses an inactive member, so
        # offering them here means the copy is refused with "one or more
        # partners could not be found" and nothing on screen says which.
        # Opponents below are dropped for the same reason.
        active_partners = [
            p for p in slot.partners
            if not p.withdrawn_at and (p.member is None or p.member.active)
        ]
        if slot.booking_type_key == "competition":
            display = " ".join(x for x in (slot.competition_category,
                                           slot.competition_format) if x)
        elif slot.booking_type_key == "rollup":
            display = f"Roll-up ({slot.max_players or '?'} max)"
        else:
            display = slot.booking_type_display_name
        bookings.append({
            "slot_id":              slot.id,
            "date":                 slot.date.isoformat(),
            # The booker is NOT a SlotPartner for competition, roll-up or
            # reserved — only pool joins add the member themselves. The list
            # shows the booker first among the players, so it has to be named
            # separately or that person silently vanishes from their own booking.
            "booker_id":            slot.member_id,
            "booker_name":          member.name,
            # Decided here, not in the browser. get_today() is the authority —
            # it honours fake_today in development, and more importantly the
            # kiosk Pi's own clock cannot be trusted: a locked-down VLAN that
            # blocks NTP leaves it stale, which would silently mis-shade the
            # whole list.
            "is_past":              slot.date < today,
            "is_pool":              slot.booking_type_key in pool_types and slot.batch_id is not None,
            "session_label":        _format_session_time(slot.session_time),
            "rink_number":          slot.rink.number if slot.rink else "",
            "booking_type_key":     slot.booking_type_key,
            "display":              display,
            "competition_category": slot.competition_category,
            "competition_format":   slot.competition_format,
            "booking_note":         slot.booking_note or "",
            "marker_name":          slot.marker_name or "",
            "marker_needed":        (slot.booking_type_key == "competition"
                                     and slot.status == "confirmed"
                                     and slot.date >= today
                                     and not slot.marker_name
                                     and slot.member_id == member.id
                                     and (slot.competition_category, slot.competition_format) in singles_types),
            "max_players":          slot.max_players,
            "is_double_session":    bool(slot.is_double_session),
            "late_finish_approval": slot.late_finish_approval,
            "status":               slot.status,
            "is_cancelled":         slot.cancelled_at is not None,
            "partners":             [
                {
                    "id":         p.member_id,
                    "name":       p.member.display_name if p.member else (p.visitor_label or "Visitor"),
                    "is_visitor": p.partner_type == "visitor",
                }
                for p in active_partners
            ],
            "opponents": [
                {"id": o.member_id, "name": o.member.display_name}
                for o in slot.opponents
                if not o.removed_at and o.member is not None and o.member.active
            ] if slot.booking_type_key == "competition" else [],
        })
    return jsonify({"bookings": bookings})


@bp.route("/my-bookings-panel")
@_member_or_kiosk_required
def my_bookings_panel():
    """Return upcoming non-cancelled bookings for the current member across all roles.

    Upcoming means the session has not started by the club's clock: a booking
    played earlier today is not listed. (The copy list, my_bookings(), keeps
    past bookings on purpose.)

    Roles returned: booker (created the slot), player (named partner), opponent (named opponent).
    Ordered chronologically. Not available to staff (returns 403).
    """
    from app.main.routes import _format_session_time
    member = _get_member()
    if not member:
        return jsonify({"bookings": []})

    today = get_today()
    base = [
        Slot.is_double_continuation == False,
        Slot.cancelled_at.is_(None),
        Slot.date >= today,
    ]
    opts = [
        joinedload(Slot.rink),
        joinedload(Slot.member),
        joinedload(Slot.partners).joinedload(SlotPartner.member),
        joinedload(Slot.opponents).joinedload(SlotOpponent.member),
    ]

    booker_slots = Slot.query.options(*opts).filter(
        Slot.member_id == member.id, *base
    ).all()

    player_sid_q = db.session.query(SlotPartner.slot_id).filter(
        SlotPartner.member_id == member.id,
        SlotPartner.withdrawn_at.is_(None),
    ).scalar_subquery()
    player_slots = Slot.query.options(*opts).filter(
        Slot.id.in_(player_sid_q), *base
    ).all()

    opponent_sid_q = db.session.query(SlotOpponent.slot_id).filter(
        SlotOpponent.member_id == member.id,
        SlotOpponent.removed_at.is_(None),
    ).scalar_subquery()
    opponent_slots = Slot.query.options(*opts).filter(
        Slot.id.in_(opponent_sid_q), *base
    ).all()

    # Merge with role priority: booker > player > opponent
    by_id = {}
    for slot in opponent_slots:
        by_id[slot.id] = (slot, "opponent")
    for slot in player_slots:
        if slot.id not in by_id or by_id[slot.id][1] == "opponent":
            by_id[slot.id] = (slot, "player")
    for slot in booker_slots:
        by_id[slot.id] = (slot, "booker")

    merged = sorted((v for v in by_id.values()
                     if not session_started(v[0].date, v[0].session_time)),
                    key=lambda x: (x[0].date, x[0].session_time))

    pool_types = {k for k, v in current_app.config["APP_CONFIG"]["BOOKING_TYPES"].items()
                  if v.get("pool_booking")}

    singles_types = _singles_types()
    bookings = []
    for slot, role in merged:
        if slot.booking_type_key == "competition":
            display = " ".join(x for x in (slot.competition_category,
                                           slot.competition_format) if x)
        elif slot.booking_type_key == "rollup":
            display = f"Roll-up ({slot.max_players or '?'} max)"
        else:
            display = slot.booking_type_display_name
        active = [p for p in slot.partners if not p.withdrawn_at]
        is_ladder = slot.booking_type_hour_choice == hours_mod.FIRST_SECOND
        bookings.append({
            "slot_id":           slot.id,
            "date":              slot.date.isoformat(),
            "session_time":      slot.session_time,
            # The member's own hours: "(1h)" on a roll-up, their games on a
            # ladder. A ladder entry lists nobody, so this line is the only
            # place the list can say it.
            "my_note":           hours_mod.my_bookings_note(
                slot, member.id, active,
                len(_pool_get_slots(slot.batch_id, slot.booking_type_key, slot.date, slot.session_time))
                if is_ladder and slot.batch_id is not None else 1,
                current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {}).get("max_players", 4),
                _format_session_time(slot.session_time + 100),
            ),
            "booker_hours":      slot.booker_hours,
            "session_label":     _format_session_time(slot.session_time),
            "rink_id":           slot.rink_id,
            "rink_number":       slot.rink.number if slot.rink else "",
            "booking_type_key":  slot.booking_type_key,
            "display":           display,
            "role":              role,
            "status":            slot.status,
            "is_double_session": bool(slot.is_double_session),
            "marker_name":       slot.marker_name or "",
            # The reminder is the booker's: only the booker can name a marker.
            "marker_needed":     (role == "booker"
                                  and slot.booking_type_key == "competition"
                                  and slot.status == "confirmed"
                                  and not slot.marker_name
                                  and (slot.competition_category, slot.competition_format) in singles_types),
            "is_pool":           slot.booking_type_key in pool_types and slot.batch_id is not None,
            # Named so the list can show the whole cast, not just the viewer's
            # own place in it. The booker is separate from partners for every
            # type except a pool join — see the note in my_bookings().
            "booker_id":         slot.member_id,
            "booker_name":       slot.member.display_name if slot.member else "",
            "partners": [
                {
                    "id":         p.member_id,
                    "name":       p.member.display_name if p.member else (p.visitor_label or "Visitor"),
                    "is_visitor": p.partner_type == "visitor",
                    "hours":      p.hours,
                }
                for p in active
            ],
            "opponents": [
                {"id": o.member_id, "name": o.member.display_name if o.member else ""}
                for o in slot.opponents if not o.removed_at
            ] if slot.booking_type_key == "competition" else [],
        })
    return jsonify({"bookings": bookings})


# ---------------------------------------------------------------------------
# Opponents
# ---------------------------------------------------------------------------

@bp.route("/add-opponent", methods=["POST"])
@_member_or_kiosk_required
def add_opponent():
    data      = request.get_json() or {}
    slot_id   = data.get("slot_id")
    member_id = data.get("member_id")

    if not slot_id or not member_id:
        return jsonify({"ok": False, "error": "Missing slot_id or member_id."})

    slot = Slot.query.get(slot_id)
    if slot is None or slot.cancelled_at is not None:
        return jsonify({"ok": False, "error": "Booking not found."})
    if slot.is_double_continuation and slot.primary_slot_id:
        slot = Slot.query.get(slot.primary_slot_id)
        if slot is None:
            return jsonify({"ok": False, "error": "Booking not found."})
    if slot.booking_type_key != "competition":
        return jsonify({"ok": False, "error": "Opponents can only be added to competition bookings."})
    if _is_closed_to_actor(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session can no longer be changed."})

    opponent = Member.query.filter_by(id=member_id, active=True).first()
    if opponent is None:
        return jsonify({"ok": False, "error": "Member not found."})

    if slot.member_id == opponent.id:
        return jsonify({"ok": False, "error": f"{opponent.name} is the booker — cannot be added as an opponent."})

    already = SlotOpponent.query.filter_by(slot_id=slot.id, member_id=member_id, removed_at=None).first()
    if already:
        return jsonify({"ok": False, "error": f"{opponent.name} is already listed as an opponent."})

    # Must not be a partner in this slot or any sibling in the same group
    group_slot_ids = [slot.id]
    if slot.slot_group_id:
        group_slot_ids += [
            s.id for s in Slot.query.filter(
                Slot.slot_group_id == slot.slot_group_id,
                Slot.id != slot.id,
                Slot.is_double_continuation == False,
                Slot.cancelled_at.is_(None),
            ).all()
        ]
    if SlotPartner.query.filter(
        SlotPartner.slot_id.in_(group_slot_ids),
        SlotPartner.member_id == opponent.id,
        SlotPartner.withdrawn_at.is_(None),
    ).first():
        return jsonify({"ok": False, "error": f"{opponent.name} is already a partner in a booking in this group."})

    ct = CompetitionType.query.filter_by(
        category=slot.competition_category, format=slot.competition_format
    ).first()
    max_opp = ct.team_size if ct else 4
    current_count = SlotOpponent.query.filter_by(slot_id=slot.id, removed_at=None).count()
    if current_count >= max_opp:
        return jsonify({"ok": False, "error": f"Maximum {max_opp} opponent(s) for this format."})

    # Session clash — opponent will be propagated to provisional siblings, so the
    # check must cover every session the opponent will end up in. Same-competition
    # provisionals are exempted (the group resolves to a single surviving slot).
    from app.main.routes import _get_session_times
    comp_exc = (slot.competition_category, slot.competition_format) if slot.status == "provisional" else None
    comp_booker = slot.member_id if slot.status == "provisional" else None

    group_dates = _group_dates_to_come(slot)
    slots_to_check = [slot] + group_dates

    # Each slot is left out of its own check: the opponent may already be on it,
    # and being on the booking being checked is not a clash with it.
    for s in slots_to_check:
        if _session_clash(opponent.id, s.date, s.session_time, exclude_slot_id=s.id, allow_same_competition=comp_exc, same_comp_booker_id=comp_booker):
            return jsonify({"ok": False, "error": f"{opponent.name} has a conflicting booking on {s.date.isoformat()}."})
        if s.is_double_session:
            session_times = _get_session_times(s.date)
            try:
                i = session_times.index(s.session_time)
                next_st = session_times[i + 1] if i + 1 < len(session_times) else None
            except ValueError:
                next_st = None
            if next_st and _session_clash(opponent.id, s.date, next_st, exclude_slot_id=s.id, allow_same_competition=comp_exc, same_comp_booker_id=comp_booker, new_start=s.session_time):
                return jsonify({"ok": False, "error": f"{opponent.name} has a conflicting booking on {s.date.isoformat()} (second session)."})

    adder = _get_member()
    now = datetime.now(timezone.utc)
    entry = SlotOpponent(
        slot_id=slot.id,
        member_id=opponent.id,
        added_by_member_id=adder.id if adder else None,
        added_at=now,
    )
    db.session.add(entry)

    # Propagate to all provisional group siblings — every booking in a group
    # carries identical opponent entries.
    siblings_affected = []
    if group_dates:
        for sib in group_dates:
            already = SlotOpponent.query.filter_by(
                slot_id=sib.id, member_id=opponent.id, removed_at=None
            ).count()
            if not already:
                db.session.add(SlotOpponent(
                    slot_id=sib.id,
                    member_id=opponent.id,
                    added_by_member_id=adder.id if adder else None,
                    added_at=now,
                ))
                siblings_affected.append(sib)

    am_id, a_role = actor_info()
    write_audit("add_opponent", slot.id, am_id, a_role, subject_member_id=opponent.id)
    db.session.commit()

    added_by_name = adder.name if adder else (current_user.name if hasattr(current_user, "name") else "Staff")
    send_opponent_added_notification(opponent, [slot] + siblings_affected, added_by_name)
    if adder is None or slot.member_id != adder.id:
        booker = Member.query.filter_by(id=slot.member_id, active=True).first() if slot.member_id else None
        if booker:
            for s in [slot] + siblings_affected:
                send_opponent_added_to_booker(booker, opponent, s, added_by_name)
    _tell_others_named(slot, added_by_name,
                       {opponent.id, slot.member_id, adder.id if adder else None})

    return jsonify({"ok": True, "grid_data": _fresh_grid(slot.date.isoformat())})


@bp.route("/remove-opponent", methods=["POST"])
@_member_or_kiosk_required
def remove_opponent():
    data        = request.get_json() or {}
    opponent_id = data.get("opponent_id")

    if not opponent_id:
        return jsonify({"ok": False, "error": "Missing opponent_id."})

    entry = SlotOpponent.query.get(opponent_id)
    if entry is None or entry.removed_at is not None:
        return jsonify({"ok": False, "error": "Opponent entry not found."})

    slot = Slot.query.get(entry.slot_id)
    if slot is None or slot.cancelled_at is not None:
        return jsonify({"ok": False, "error": "Booking not found."})
    if _is_closed_to_actor(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session can no longer be changed."})
    date_str = slot.date.isoformat()
    opponent_member = Member.query.get(entry.member_id) if entry.member_id else None

    now = datetime.now(timezone.utc)
    entry.removed_at = now
    # Mirror the removal across the provisional group — every booking in a
    # group carries identical opponent entries.
    sib_ids = [s.id for s in _group_dates_to_come(slot)] if slot and entry.member_id else []
    if sib_ids:
        sib_entries = SlotOpponent.query.filter(
            SlotOpponent.slot_id.in_(sib_ids),
            SlotOpponent.member_id == entry.member_id,
            SlotOpponent.removed_at.is_(None),
        ).all()
        for e in sib_entries:
            e.removed_at = now
    am_id, a_role = actor_info()
    write_audit("remove_opponent", entry.slot_id, am_id, a_role, subject_member_id=entry.member_id)
    db.session.commit()

    if opponent_member and slot:
        remover = _get_member()
        removed_by_name = remover.name if remover else (current_user.name if hasattr(current_user, "name") else "Staff")
        send_opponent_removed_notification(opponent_member, slot, removed_by_name)
        if remover is None or slot.member_id != remover.id:
            booker = Member.query.filter_by(id=slot.member_id, active=True).first() if slot.member_id else None
            if booker:
                send_opponent_removed_to_booker(booker, opponent_member, slot, removed_by_name)
        _tell_others_named(slot, removed_by_name,
                           {opponent_member.id, slot.member_id, remover.id if remover else None})

    return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

@bp.route("/edit", methods=["POST"])
@_member_or_kiosk_required
@_json_integrity_guard("Someone else changed this booking at the same moment — please close it and open it again.")
def edit():
    """Edit an existing slot owned by the current member, or any slot (staff)."""
    data     = request.get_json() or {}
    slot_id  = data.get("slot_id")
    date_str = data.get("date", "")

    slot = Slot.query.options(joinedload(Slot.rink)).filter_by(id=slot_id).first()
    if not slot or slot.cancelled_at:
        return jsonify({"ok": False, "error": "Slot not found."})
    if slot.is_double_continuation:
        return jsonify({"ok": False, "error": "Open the primary booking to edit it."})
    if _is_closed_to_actor(slot.date, slot.session_time):
        return jsonify({"ok": False, "error": "This session can no longer be edited."})

    # Permission: slot owner or staff
    staff_modified_by_other = False
    staff_modifier_name     = None
    staff_modifier_role     = None
    if _current_is_staff():
        acting_member = Member.query.filter_by(id=slot.member_id, active=True).first() if slot.member_id else None
        # Detect staff acting on a slot they don't own — they trigger a notification
        # to the booker after the edit completes.
        active_user = current_user._get_current_object()
        actor_is_booker = isinstance(active_user, Member) and slot.member_id == active_user.id
        if not actor_is_booker:
            staff_modified_by_other = True
            if getattr(current_user, "is_admin", False):
                staff_modifier_role = "Admin"
                staff_modifier_name = current_user.name
            elif current_user.is_authenticated:
                staff_modifier_role = "Steward"
                staff_modifier_name = current_user.name
            else:
                from app.utils import SESSION_STEWARD_ID_ELEVATED
                from app.models import Steward
                _ks = Steward.query.get(session.get(SESSION_STEWARD_ID_ELEVATED))
                staff_modifier_role = "Steward"
                staff_modifier_name = _ks.name if _ks else "Steward"
    else:
        acting_member = _get_member()
        if not acting_member or slot.member_id != acting_member.id:
            return jsonify({"ok": False, "error": "You can only edit your own bookings."})


    bt_key      = slot.booking_type_key
    booking_note, _note_err = _clean_booking_note(data)
    if _note_err:
        return jsonify({"ok": False, "error": _note_err})
    now          = datetime.now(timezone.utc)

    # ── Rollup: max_players + partners + note ───────────────────────────────
    if bt_key == "rollup":
        max_players   = data.get("max_players")
        partner_ids   = data.get("partner_ids") or []
        visitor_count = max(0, int(data.get("visitor_count") or 0))

        # An edit may KEEP a maximum the slot already carries even if it is above
        # today's rink_capacity, but may not raise one past it. Without the first
        # half, lowering the club setting would make a larger roll-up refuse
        # every edit including a note change, and the panel — which used to clamp
        # its dropdown to rink_capacity — would have written the smaller number
        # back on the first save. Without the second, the check would be no check.
        cap = max(get_rink_capacity(), slot.max_players or 0)
        # Likewise the floor: 2, unless the slot already carries a lower
        # maximum from before the floor existed, which it may keep.
        lo  = min(rollup_budget.MIN_ROLLUP_MAX, slot.max_players or rollup_budget.MIN_ROLLUP_MAX)
        if not isinstance(max_players, int) or not (lo <= max_players <= cap):
            return jsonify({"ok": False, "error": f"Please select the maximum number of players ({lo}–{cap})."})

        # Lowering the maximum spends budget exactly as booking at it would —
        # otherwise booking at 6 and editing down would be a second way to the
        # same place. Only a LOWER maximum is judged: keeping or raising one is
        # always allowed, even in a session later fixtures pushed over budget.
        # The slot's own current cost is left out of the figure, since the
        # question is what it may become given everyone else.
        lowering = max_players < (slot.max_players or rollup_budget.baseline())
        if lowering:
            _left = rollup_budget.budget_left(slot.date, slot.session_time, exclude_slot_id=slot.id)
            if not rollup_budget.within_budget(max_players, _left):
                return jsonify({"ok": False, "error": rollup_budget.BUDGET_REFUSAL,
                                "rollup_budget_left": _left
                                    - rollup_budget.reduction_cost(slot.max_players)})
        if len(set(partner_ids)) != len(partner_ids):
            return jsonify({"ok": False, "error": "Duplicate partners are not allowed."})

        partner_members = []
        for pid in partner_ids:
            pm = Member.query.filter_by(id=pid, active=True).first()
            if not pm:
                return jsonify({"ok": False, "error": "One or more partners could not be found."})
            if acting_member and pm.id == acting_member.id:
                return jsonify({"ok": False, "error": "You cannot add yourself as a partner."})
            partner_members.append(pm)

        for pm in partner_members:
            if _session_clash(pm.id, slot.date, slot.session_time, exclude_slot_id=slot.id):
                return jsonify({"ok": False, "error": f"{pm.name} already has a booking in this session."})

        new_count = 1 + len(partner_members) + visitor_count
        if max_players < new_count:
            return jsonify({"ok": False, "error": f"Maximum must be at least {new_count} (you + partners + visitors)."})

        existing_active = (
            SlotPartner.query.filter_by(slot_id=slot.id)
            .filter(SlotPartner.withdrawn_at.is_(None)).all()
        )
        old_member_partner_ids = {p.member_id for p in existing_active if p.partner_type == "member" and p.member_id}
        # The edit rewrites every player row from the form. A form opened before
        # someone joined or left would take them off or put them back, so it is
        # refused unless the players are as it saw them.
        if "opened_partner_ids" in data:
            try:
                opened_ids = {int(i) for i in (data.get("opened_partner_ids") or [])}
                opened_vis = int(data.get("opened_visitor_count") or 0)
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Invalid parameters."})
            old_vis = sum(1 for p in existing_active if p.partner_type == "visitor")
            if opened_ids != old_member_partner_ids or opened_vis != old_vis:
                return jsonify({"ok": False, "error": ROLLUP_CHANGED})
        new_member_partner_id_set = set(partner_ids)
        added_ids   = new_member_partner_id_set - old_member_partner_ids
        removed_ids = old_member_partner_ids - new_member_partner_id_set

        # One-hour marks. The edit rewrites every partner row, so a request that
        # says nothing about the marks (a page loaded before they existed) keeps
        # the ones already there rather than clearing them.
        if any(k in data for k in _HOUR_FIELDS):
            _own, partner_hours, visitor_hours = _hour_marks(slot, data, visitor_count)
            if slot.booking_type_hour_choice == hours_mod.ONE_HOUR:
                slot.booker_hours = _own
        else:
            partner_hours = {p.member_id: p.hours for p in existing_active
                             if p.member_id and p.hours}
            kept = [p.hours for p in sorted(existing_active, key=lambda p: p.id)
                    if p.partner_type == "visitor"]
            visitor_hours = [kept[i] if i < len(kept) else None for i in range(visitor_count)]

        for p in existing_active:
            p.withdrawn_at = now
        for pm in partner_members:
            db.session.add(SlotPartner(
                slot_id=slot.id, member_id=pm.id, partner_type="member", joined_at=now,
                hours=partner_hours.get(pm.id),
            ))
        for i in range(visitor_count):
            db.session.add(SlotPartner(
                slot_id=slot.id, member_id=None, partner_type="visitor",
                visitor_label="Visitor", joined_at=now,
                hours=visitor_hours[i],
            ))

        slot.max_players  = max_players
        slot.booking_note = booking_note
        # Someone who joined between the read above and this write is not among
        # the rows just withdrawn: refuse rather than leave them on unseen.
        db.session.flush()
        live_rows = (SlotPartner.query.filter_by(slot_id=slot.id)
                     .filter(SlotPartner.withdrawn_at.is_(None)).count())
        if live_rows != len(partner_members) + visitor_count:
            db.session.rollback()
            return jsonify({"ok": False, "error": ROLLUP_CHANGED})
        # Recount under the write lock, as on create.
        if lowering and rollup_budget.reduction_cost(max_players) > 0:
            db.session.flush()
            _left = rollup_budget.budget_left(slot.date, slot.session_time)
            if _left < 0:
                db.session.rollback()
                _left_now = rollup_budget.budget_left(slot.date, slot.session_time)
                return jsonify({"ok": False, "error": rollup_budget.BUDGET_REFUSAL,
                                "rollup_budget_left": _left_now})
        am_id, a_role = actor_info()
        write_audit("edit", slot.id, am_id, a_role, subject_member_id=slot.member_id)
        db.session.commit()

        booker = acting_member or (Member.query.filter_by(id=slot.member_id, active=True).first() if slot.member_id else None)
        if booker:
            for pid in added_ids:
                pm = next((m for m in partner_members if m.id == pid), None)
                if pm:
                    send_partner_added_notification(
                        pm, slot, booker, hours=partner_hours.get(pm.id))
            for pid in removed_ids:
                pm = Member.query.filter_by(id=pid, active=True).first()
                if pm:
                    send_partner_removed_notification(pm, slot, booker,
                                                      actor_name=staff_modifier_name,
                                                      actor_role=staff_modifier_role)

        if staff_modified_by_other and acting_member:
            send_booking_modified_by_staff(acting_member, slot, staff_modifier_name, staff_modifier_role)
        elif booker:
            send_booking_edit_confirmation(booker, slot)

        return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})

    # ── Competition: full edit (category, format, partners, provisional, note, double) ──
    if bt_key == "competition":
        competition_category = (data.get("competition_category") or "").strip() or None
        competition_format   = (data.get("competition_format") or "").strip() or None
        partner_ids          = data.get("partner_ids") or []
        opponent_ids         = data.get("opponent_ids") or []
        # The session count is the competition's, not the member's — and an edit can change
        # the competition, so it is re-resolved here rather than carried over from the slot.
        ct, double_session_req, error = _resolve_competition_sessions(
            competition_category, competition_format, data.get("double_session")
        )
        if error:
            return jsonify({"ok": False, "error": error})

        # The edit rewrites the partner and opponent rows from the form. A form
        # opened before a partner withdrew or an opponent was added would undo
        # that, so it is refused unless the players are as it saw them — the
        # roll-up branch's test, checked here before anything is changed.
        if "opened_partner_ids" in data or "opened_opponent_ids" in data:
            try:
                opened_p = {int(i) for i in (data.get("opened_partner_ids") or [])}
                opened_o = {int(i) for i in (data.get("opened_opponent_ids") or [])}
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Invalid parameters."})
            now_p = {p.member_id for p in SlotPartner.query.filter_by(slot_id=slot.id)
                     .filter(SlotPartner.withdrawn_at.is_(None)).all() if p.member_id}
            now_o = {o.member_id for o in SlotOpponent.query.filter_by(slot_id=slot.id, removed_at=None).all()
                     if o.member_id}
            if opened_p != now_p or opened_o != now_o:
                return jsonify({"ok": False, "error": COMPETITION_CHANGED})

        # Find siblings (for group mirror): the group's other provisional dates
        # still to come. A booking already played is edited on its own — it is
        # neither copied to the group's other dates nor grouped with the
        # member's other bookings for the competition.
        slot_played = _is_past_session(slot.date, slot.session_time)
        siblings = _group_dates_to_come(slot)

        # Single/double changes for a booking that is part of a provisional
        # group. The two directions are not symmetric:
        #   single -> double  is REJECTED. Mirroring it to every sibling drags
        #     in per-date last-session checks and can force rink reallocations
        #     on other dates, and can fail on one date while succeeding on
        #     another. To make a group double, cancel and rebook.
        #   double -> single  is ALLOWED (mirrored below). It is purely
        #     subtractive — each booking's second session is released, no rink
        #     is needed, no reallocation occurs, it cannot fail. But it cannot
        #     be undone in place, so it is gated behind a serious warning.
        # The siblings only survive the edit while it stays provisional;
        # confirming cancels them, leaving one booking, so neither gate applies.
        currently_double = bool(slot.is_double_session) or is_late_finish(slot.late_finish_approval)
        staying_grouped = bool(siblings) and data.get("provisional_choice") == "provisional"
        if staying_grouped and double_session_req and not currently_double:
            return jsonify({"ok": False, "error": (
                "This booking is part of a provisional group and can't be changed to "
                "a double session here — every booking in the group must match. To make "
                "the group double, cancel the group's bookings and rebook."
            )})
        if (
            staying_grouped and currently_double and not double_session_req
            and not data.get("confirm_revert_single")
        ):
            return jsonify({
                "ok": False,
                "revert_single_confirm_needed": True,
                "group_size": len(siblings) + 1,
            })

        required_partners = ct.team_size - 1
        if len(partner_ids) > required_partners:
            return jsonify({"ok": False, "error": f"{competition_format} needs {required_partners} partner(s) — too many added."})
        if len(set(partner_ids)) != len(partner_ids):
            return jsonify({"ok": False, "error": "Duplicate partners are not allowed."})

        partner_members = []
        for pid in partner_ids:
            pm = Member.query.filter_by(id=pid, active=True).first()
            if not pm:
                return jsonify({"ok": False, "error": "One or more partners could not be found."})
            if acting_member and pm.id == acting_member.id:
                return jsonify({"ok": False, "error": "You cannot add yourself as a partner."})
            partner_members.append(pm)

        # Validate opponents
        max_opp = ct.team_size
        if len(opponent_ids) > max_opp:
            return jsonify({"ok": False, "error": f"Too many opponents — maximum {max_opp}."})
        if len(set(str(oid) for oid in opponent_ids)) != len(opponent_ids):
            return jsonify({"ok": False, "error": "Duplicate opponents are not allowed."})

        partner_id_set = {pm.id for pm in partner_members}
        opponent_members = []
        seen_opponent_ids = set()
        for oid in opponent_ids:
            try:
                oid = int(oid)
            except (ValueError, TypeError):
                continue
            if oid in seen_opponent_ids:
                return jsonify({"ok": False, "error": "Duplicate opponents are not allowed."})
            seen_opponent_ids.add(oid)
            if oid in partner_id_set:
                return jsonify({"ok": False, "error": "A member cannot be both a partner and an opponent."})
            opp = Member.query.filter_by(id=oid, active=True).first()
            if not opp:
                return jsonify({"ok": False, "error": "One or more opponents could not be found."})
            if acting_member and opp.id == acting_member.id:
                return jsonify({"ok": False, "error": "You cannot add yourself as an opponent."})
            opponent_members.append(opp)

        from app.main.routes import _get_session_times

        # Same-competition provisional slots (this booking's own group siblings
        # and their continuations) must not be counted as clashes — one of them
        # will be confirmed and the rest cancelled when the group resolves. This
        # mirrors the create path; without it, editing one grouped booking flags
        # a partner/opponent against their own other bookings for this match
        # (e.g. an overlapping double-session sibling on the same day).
        _same_comp = (competition_category, competition_format)
        _comp_booker = slot.member_id

        # Partner clash check for primary slot
        for pm in partner_members:
            if _session_clash(pm.id, slot.date, slot.session_time, exclude_slot_id=slot.id, allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker):
                return jsonify({"ok": False, "error": f"{pm.name} already has a booking in this session."})
            if slot.is_double_session or double_session_req:
                pri_sts = _get_session_times(slot.date)
                pri_idx = pri_sts.index(slot.session_time) if slot.session_time in pri_sts else -1
                if pri_idx >= 0 and pri_idx + 1 < len(pri_sts):
                    second_st = pri_sts[pri_idx + 1]
                    if _session_clash(pm.id, slot.date, second_st, exclude_slot_id=slot.id, allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker, new_start=slot.session_time):
                        return jsonify({"ok": False, "error": f"{pm.name} already has a booking in the following session."})

        # A grouped double is checked in both its sessions, as add_opponent does.
        def _sib_second_st(sib):
            if not sib.is_double_session:
                return None
            sts = _get_session_times(sib.date)
            i = sts.index(sib.session_time) if sib.session_time in sts else -1
            return sts[i + 1] if 0 <= i < len(sts) - 1 else None

        # Partner clash check for siblings
        for sib in siblings:
            sib_second = _sib_second_st(sib)
            for pm in partner_members:
                if _session_clash(pm.id, sib.date, sib.session_time, exclude_slot_id=sib.id, allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker):
                    return jsonify({"ok": False, "error": f"{pm.name} has a conflicting booking on {sib.date.isoformat()}."})
                if sib_second and _session_clash(pm.id, sib.date, sib_second, exclude_slot_id=sib.id, allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker, new_start=sib.session_time):
                    return jsonify({"ok": False, "error": f"{pm.name} has a conflicting booking on {sib.date.isoformat()} (second session)."})

        # Opponent clash check for primary slot
        for om in opponent_members:
            if _session_clash(om.id, slot.date, slot.session_time, exclude_slot_id=slot.id, allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker):
                return jsonify({"ok": False, "error": f"{om.name} already has a booking in this session."})
            if slot.is_double_session or double_session_req:
                pri_sts2 = _get_session_times(slot.date)
                pri_idx2 = pri_sts2.index(slot.session_time) if slot.session_time in pri_sts2 else -1
                if pri_idx2 >= 0 and pri_idx2 + 1 < len(pri_sts2):
                    second_st2 = pri_sts2[pri_idx2 + 1]
                    if _session_clash(om.id, slot.date, second_st2, exclude_slot_id=slot.id, allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker, new_start=slot.session_time):
                        return jsonify({"ok": False, "error": f"{om.name} already has a booking in the following session."})

        # Opponent clash check for siblings
        for sib in siblings:
            sib_second = _sib_second_st(sib)
            for om in opponent_members:
                if _session_clash(om.id, sib.date, sib.session_time, exclude_slot_id=sib.id, allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker):
                    return jsonify({"ok": False, "error": f"{om.name} has a conflicting booking on {sib.date.isoformat()}."})
                if sib_second and _session_clash(om.id, sib.date, sib_second, exclude_slot_id=sib.id, allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker, new_start=sib.session_time):
                    return jsonify({"ok": False, "error": f"{om.name} has a conflicting booking on {sib.date.isoformat()} (second session)."})

        # Double session addition: validate the primary slot. A grouped booking
        # cannot change its single/double state (rejected above), so there is no
        # sibling second-session to validate here.
        pri_second_st  = None   # second session time for primary (or None)
        pri_late_finish = False
        pri_second_needs_realloc = False
        lf_allowed = current_app.config["APP_CONFIG"]["SETTINGS"].get("late_finish", {}).get("late_finish_allowed", True)

        if double_session_req and not slot.is_double_session:
            pri_sts = _get_session_times(slot.date)
            pri_idx = pri_sts.index(slot.session_time) if slot.session_time in pri_sts else -1
            if pri_idx < 0:
                return jsonify({"ok": False, "error": "Cannot determine session position for double booking."})
            if pri_idx + 1 >= len(pri_sts):
                if not lf_allowed:
                    return jsonify({"ok": False, "error": "No following session available for a double-session booking."})
                pri_late_finish = True
            else:
                pri_second_st = pri_sts[pri_idx + 1]
                # Same rule as create(): adding a second session creates a slot in
                # the following session, so the map applies to it here as well.
                if _mapped_closed_error(slot.date, pri_second_st):
                    return jsonify({"ok": False, "error": (
                        "The club is not normally open for the following session, so a "
                        "double-session booking is not possible here."
                    )})
                # The booker takes a rink in the following session too, so they are
                # checked there as create() checks them. The partner and opponent
                # checks above do not cover the booker, who is not a partner row.
                if slot.member_id and _session_clash(
                        slot.member_id, slot.date, pri_second_st, exclude_slot_id=slot.id,
                        allow_same_competition=_same_comp, same_comp_booker_id=_comp_booker,
                        new_start=slot.session_time):
                    if staff_modified_by_other:
                        _bk_name = acting_member.name if acting_member else "The booker"
                        return jsonify({"ok": False, "error": f"{_bk_name} already has a rink booked in the following session."})
                    return jsonify({"ok": False, "error": "You already have a rink booked in the following session."})
                occ2 = Slot.query.filter_by(
                    date=slot.date, session_time=pri_second_st, rink_id=slot.rink_id,
                ).filter(Slot.cancelled_at.is_(None)).first()
                if occ2:
                    if slot.booking_type_can_trigger_reallocation and occ2.booking_type_reallocation_allowed:
                        pri_second_needs_realloc = True
                    else:
                        return jsonify({"ok": False, "error": "The following session on this rink is already booked."})

        force_provisional_edit = bool(data.get("force_provisional", False))
        confirm_group_edit     = bool(data.get("confirm_group", False))
        # Staff-only, and authorised here rather than trusted from the body — see the
        # matching note in create().
        force_override_edit    = bool(data.get("force_override_rules", False)) and _current_is_staff()

        # Status follows the user's explicit choice (or preserved current status
        # when the Provisional checkbox is hidden). Missing partners no longer
        # force provisional — the INCOMPLETE state is conveyed separately.
        if data.get("provisional_choice") == "provisional":
            today = get_today()
            if not _provisional_allowed((slot.date - today).days) and not force_override_edit:
                min_db = _provisional_cfg().get("min_days_before", 7)
                if _current_is_staff():
                    # Staff may override, but are shown the same warning as on create.
                    # This route used to skip the window check entirely for staff, so a
                    # booking could be made provisional inside the window silently — and
                    # that also gave a steward a way around create()'s warning.
                    return jsonify({"ok": False,
                        "error": (
                            f"This session is within {min_db} days — outside the normal provisional booking window."
                        ),
                        "staff_override_available": True,
                    })
                return jsonify({"ok": False, "error": (
                    f"Provisional bookings cannot be made within {min_db} days of the session date."
                )})
            new_status = "provisional"
        else:
            new_status = "confirmed"

        # Confirming a provisional group member via edit: prompt then cancel siblings.
        if new_status == "confirmed" and slot.slot_group_id and slot.status == "provisional" and siblings:
            if not confirm_group_edit:
                return jsonify({
                    "ok": False,
                    "confirm_group_needed": True,
                    "sibling_count": len(siblings),
                })

        # Find all other competition bookings by the same member with the same cat+fmt.
        # Any existing bookings for the same competition must share this one's group.
        today_ec   = get_today()
        sibling_ids = {s.id for s in siblings} | {slot.id}
        existing_same_comp = [] if slot_played else Slot.query.filter(
            Slot.member_id == slot.member_id,
            Slot.competition_category == competition_category,
            Slot.competition_format == competition_format,
            Slot.status.in_(["confirmed", "provisional"]),
            Slot.cancelled_at.is_(None),
            _still_to_come(),
            Slot.id.notin_(sibling_ids),
            Slot.is_double_continuation == False,
        ).all()

        if existing_same_comp:
            # Session-type must be consistent across all bookings for the same competition.
            new_is_double = double_session_req
            for ec in existing_same_comp:
                ec_is_double = bool(ec.is_double_session) or is_late_finish(ec.late_finish_approval)
                if ec_is_double != bool(new_is_double):
                    kind = "double-session" if ec_is_double else "single-session"
                    return jsonify({"ok": False, "error": (
                        f"All bookings in a provisional group must have the same number of sessions. "
                        f"Your other bookings for this competition are {kind}. "
                        f"Please fix them first."
                    )})

            # Block members (not staff) if grouping would force an existing booking into
            # provisional when it is already within the no-provisional window.
            if not _current_is_staff():
                min_db_e = _provisional_cfg().get("min_days_before", 7)
                for ec in existing_same_comp:
                    if not _provisional_allowed((ec.date - today_ec).days):
                        return jsonify({"ok": False, "error": (
                            f"This booking would need to group with an existing booking on "
                            f"{ec.date.strftime('%d %b %Y')} that is within {min_db_e} days — "
                            f"too soon to be made provisional. Please cancel that booking first."
                        )})

            # Max slots check
            prov_cfg  = _provisional_cfg()
            max_slots = prov_cfg.get("provisional_max_slots", 3)
            total = len(existing_same_comp) + 1 + len(siblings)
            if total > max_slots:
                return jsonify({"ok": False, "error": (
                    f"This would create a group of {total} bookings for "
                    f"{competition_category} — {competition_format}, "
                    f"exceeding the maximum of {max_slots}."
                )})

            # This booking turns provisional too: the window test create applies
            # to a forced provisional booking applies to it here.
            if (slot.status != "provisional"
                    and not _provisional_allowed((slot.date - today_ec).days)
                    and not force_override_edit):
                min_db = _provisional_cfg().get("min_days_before", 7)
                if _current_is_staff():
                    return jsonify({"ok": False,
                        "error": (
                            f"This session is within {min_db} days — outside the normal provisional booking window."
                        ),
                        "staff_override_available": True,
                    })
                return jsonify({"ok": False, "error": (
                    f"This would make this booking provisional, and provisional bookings "
                    f"cannot be made within {min_db} days of the session date."
                )})

            # All bookings for the same competition must be provisional.
            if new_status == "confirmed" and not force_provisional_edit:
                return jsonify({"ok": False, "force_provisional_needed": True, "group_size": total})
            new_status = "provisional"

        # Perform reallocation for the primary second-session slot if needed
        reallocation_occurred = False
        if pri_second_needs_realloc:
            today = get_today()
            freeze_days = _reallocation_freeze_days()
            if (slot.date - today).days < freeze_days:
                return jsonify({"ok": False, "error": (
                    f"Rink reallocation is frozen for sessions within the next {freeze_days} days. "
                    "Please cancel and rebook with the double session, or choose a free rink."
                )})
            ok, err = _do_reallocation(slot.date, pri_second_st, slot.rink_id)
            if not ok:
                return jsonify({"ok": False, "error": err})
            reallocation_occurred = True

        bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(bt_key, {})
        snap   = _snapshot_bt(bt_cfg)

        # Apply edit to primary slot
        old_status = slot.status
        existing_comp_active = (
            SlotPartner.query.filter_by(slot_id=slot.id)
            .filter(SlotPartner.withdrawn_at.is_(None)).all()
        )
        old_comp_partner_ids = {p.member_id for p in existing_comp_active if p.member_id}
        new_comp_partner_id_set = set(partner_ids)
        comp_added_ids   = new_comp_partner_id_set - old_comp_partner_ids
        comp_removed_ids = old_comp_partner_ids - new_comp_partner_id_set

        for p in existing_comp_active:
            p.withdrawn_at = now
        for pm in partner_members:
            db.session.add(SlotPartner(
                slot_id=slot.id, member_id=pm.id, partner_type="member", joined_at=now,
            ))

        # Reconcile opponents for primary slot
        new_opp_id_set = {om.id for om in opponent_members}
        existing_opps_active = SlotOpponent.query.filter_by(slot_id=slot.id, removed_at=None).all()
        old_opp_ids = {o.member_id for o in existing_opps_active if o.member_id}
        opp_added_ids   = new_opp_id_set - old_opp_ids
        opp_removed_ids = old_opp_ids - new_opp_id_set
        for o in existing_opps_active:
            if o.member_id in opp_removed_ids:
                o.removed_at = now
        for om in opponent_members:
            if om.id in opp_added_ids:
                db.session.add(SlotOpponent(
                    slot_id=slot.id, member_id=om.id,
                    added_by_member_id=acting_member.id if acting_member else None,
                    added_at=now,
                ))

        old_comp_pair = (slot.competition_category, slot.competition_format)
        slot.competition_category = competition_category
        slot.competition_format   = competition_format
        slot.booking_note         = booking_note
        # A form that sends no marker field leaves the name alone; a change of
        # format away from singles clears it. Not mirrored to the group below.
        if "marker_name" in data or slot.marker_name:
            slot.marker_name = _marker_for(
                "competition", competition_category, competition_format,
                data if "marker_name" in data else {"marker_name": slot.marker_name})
        slot.status               = new_status

        # Add or remove double session on primary
        if double_session_req and not slot.is_double_session and not is_late_finish(slot.late_finish_approval):
            if pri_late_finish:
                slot.late_finish_approval = LATE_FINISH
            else:
                slot.is_double_session = True
                cont_pri = Slot(
                    rink_id=slot.rink_id,
                    session_time=pri_second_st,
                    date=slot.date,
                    member_id=slot.member_id,
                    created_by_role=slot.created_by_role,
                    created_at=now,
                    status=new_status,
                    is_double_continuation=True,
                    primary_slot_id=slot.id,
                    **snap,
                )
                db.session.add(cont_pri)
        elif not double_session_req and (slot.is_double_session or is_late_finish(slot.late_finish_approval)):
            # Member unchecked double session — cancel continuation and revert to single
            existing_cont = Slot.query.filter_by(primary_slot_id=slot.id).filter(Slot.cancelled_at.is_(None)).first()
            if existing_cont:
                existing_cont.cancelled_at = now
                existing_cont.status = "cancelled"
            slot.is_double_session = False
            slot.late_finish_approval = None

        # Keep existing continuation in sync (status) — only if not just cancelled above
        cont = Slot.query.filter_by(primary_slot_id=slot.id).filter(Slot.cancelled_at.is_(None)).first()
        if cont:
            cont.status = new_status

        # When confirming via edit: cancel siblings and close group (same as confirm-provisional).
        if confirm_group_edit and new_status == "confirmed" and slot.slot_group_id:
            group = SlotGroup.query.get(slot.slot_group_id)
            confirmed_partners = [
                p.member for p in SlotPartner.query
                    .options(joinedload(SlotPartner.member))
                    .filter_by(slot_id=slot.id)
                    .filter(SlotPartner.withdrawn_at.is_(None))
                    .all()
                if p.member
            ]
            confirmed_opponents = _active_opponent_members(slot.id)
            cancelled_slots = []
            am_id, a_role = actor_info()
            sibling_detail = f"Cancelled because {slot_position(slot.id)} was confirmed"
            for sib in siblings:
                if _is_past_session(sib.date, sib.session_time):
                    continue  # played, or about to be: left as it is
                sib.cancelled_at = now
                sib.status = "cancelled"
                for cont in Slot.query.filter_by(primary_slot_id=sib.id).filter(Slot.cancelled_at.is_(None)).all():
                    cont.cancelled_at = now
                    cont.status = "cancelled"
                cancelled_slots.append(sib)
                write_audit("cancel", sib.id, am_id, a_role,
                            subject_member_id=sib.member_id, detail=sibling_detail)
            if group:
                group.status = "confirmed"
            write_audit("edit", slot.id, am_id, a_role, subject_member_id=slot.member_id)
            write_audit("confirm", slot.id, am_id, a_role, subject_member_id=slot.member_id)
            db.session.commit()
            # The same save may have changed the players or the competition:
            # those taken off are told, as on an edit that does not confirm.
            # (Those now on it are sent the confirmation below.)
            from app import digest
            if old_comp_pair != (competition_category, competition_format):
                digest.rekey_competition(slot.member_id, *old_comp_pair,
                                         competition_category, competition_format)
            booker = acting_member or (Member.query.filter_by(id=slot.member_id, active=True).first() if slot.member_id else None)
            if booker:
                if cancelled_slots:
                    send_provisional_group_confirmed(booker, slot, cancelled_slots)
                for pm in confirmed_partners:
                    send_provisional_group_confirmed_participant(pm, booker, slot, cancelled_slots, "partner")
                for om in confirmed_opponents:
                    send_provisional_group_confirmed_participant(om, booker, slot, cancelled_slots, "opponent")
                for pid in comp_removed_ids:
                    pm = Member.query.filter_by(id=pid, active=True).first()
                    if pm:
                        send_partner_removed_notification(pm, slot, booker,
                                                          actor_name=staff_modifier_name,
                                                          actor_role=staff_modifier_role)
                for oid in opp_removed_ids:
                    om = Member.query.filter_by(id=oid, active=True).first()
                    if om:
                        send_opponent_removed_notification(om, slot, booker.name)
            if staff_modified_by_other and acting_member:
                send_booking_modified_by_staff(acting_member, slot, staff_modifier_name, staff_modifier_role)
            return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})

        # Mirror edit to all group siblings
        for sib in siblings:
            sib_active = (
                SlotPartner.query.filter_by(slot_id=sib.id)
                .filter(SlotPartner.withdrawn_at.is_(None)).all()
            )
            for p in sib_active:
                p.withdrawn_at = now
            for pm in partner_members:
                db.session.add(SlotPartner(
                    slot_id=sib.id, member_id=pm.id, partner_type="member", joined_at=now,
                ))

            # Reconcile opponents for sibling (full mirror)
            sib_opps_active = SlotOpponent.query.filter_by(slot_id=sib.id, removed_at=None).all()
            sib_old_opp_ids = {o.member_id for o in sib_opps_active if o.member_id}
            for o in sib_opps_active:
                if o.member_id not in new_opp_id_set:
                    o.removed_at = now
            for om in opponent_members:
                if om.id not in sib_old_opp_ids:
                    db.session.add(SlotOpponent(
                        slot_id=sib.id, member_id=om.id,
                        added_by_member_id=acting_member.id if acting_member else None,
                        added_at=now,
                    ))

            sib.competition_category = competition_category
            sib.competition_format   = competition_format
            # booking_note deliberately NOT mirrored — the note is per-booking,
            # the one channel for recording genuine per-date differences (e.g.
            # a substitute player for one date of the group).
            sib.status               = new_status

            # Single/double: only double -> single reaches here (single -> double
            # is rejected up front). Mirror the reversion by releasing each
            # sibling's second session — cancel its continuation, or clear a
            # late finish.
            if not double_session_req and (sib.is_double_session or is_late_finish(sib.late_finish_approval)):
                sib_cont_del = Slot.query.filter_by(primary_slot_id=sib.id).filter(Slot.cancelled_at.is_(None)).first()
                if sib_cont_del:
                    sib_cont_del.cancelled_at = now
                    sib_cont_del.status = "cancelled"
                sib.is_double_session = False
                sib.late_finish_approval = None

            sib_cont = Slot.query.filter_by(primary_slot_id=sib.id).filter(Slot.cancelled_at.is_(None)).first()
            if sib_cont:
                sib_cont.status = new_status

        # Merge all same-competition bookings (confirmed or provisional) into one group.
        #
        # Runs for EVERY provisional outcome, not only when existing_same_comp is
        # non-empty. The group is what carries the confirmation deadline, and both
        # warning emails in _run_provisional_expiry() iterate SlotGroup — so a
        # provisional slot with no group is invisible to them and is then cancelled
        # two days out having had no warning at all. Editing a lone booking to
        # provisional produced exactly that slot, because the old condition left
        # slot_group_id untouched when the member had no other booking for the
        # competition.
        if new_status == "provisional" and not (slot_played and slot.slot_group_id):
            # A played booking already in a group stays in it as it is.
            # A group with expires_at NULL is a staff proxy booking: exempt from the
            # confirmation deadline and skipped by auto-cancellation. Nothing on the
            # slot itself records that it was made by staff on a member's behalf, so
            # the group is the only place that exemption lives — which is why a merge
            # building a new group has to carry it across rather than recompute it.
            # Without this, any edit that regrouped a proxy booking silently gave it
            # a deadline it never had, and it would then be auto-cancelled.
            keeps_exemption = _merge_keeps_exemption(slot, siblings, existing_same_comp)

            # Prefer an existing open group from the found slots (they share the new
            # cat+fmt); fall back to the edited slot's current group; create if needed.
            target_group = None
            for ec in existing_same_comp:
                if ec.slot_group_id:
                    g = SlotGroup.query.get(ec.slot_group_id)
                    if g and g.status == "open":
                        target_group = g
                        break
            if not target_group and slot.slot_group_id:
                target_group = SlotGroup.query.get(slot.slot_group_id)
                if target_group and target_group.status != "open":
                    target_group = None
            if not target_group:
                # Sibling dates matter here: siblings exist only when the slot already
                # had a group, and we still reach this branch when that group is not
                # open. Omitting them would set the deadline from the wrong earliest date.
                merge_dates = ([slot.date]
                               + [s.date for s in siblings]
                               + [ec.date for ec in existing_same_comp])
                target_group = SlotGroup(
                    status="open",
                    expires_at=None if keeps_exemption else _group_deadline_at(merge_dates, get_today()),
                    created_by=slot.member_id,
                )
                db.session.add(target_group)
                db.session.flush()
            elif keeps_exemption and target_group.expires_at is not None:
                # Merging an exempt booking into a group that has a deadline would
                # end the exemption just as silently as recomputing it.
                target_group.expires_at = None
            slot.slot_group_id = target_group.id
            for sib in siblings:
                sib.slot_group_id = target_group.id
            for ec in existing_same_comp:
                if ec.status == "confirmed":
                    ec.status = "provisional"
                    ec_cont = Slot.query.filter_by(primary_slot_id=ec.id).filter(Slot.cancelled_at.is_(None)).first()
                    if ec_cont:
                        ec_cont.status = "provisional"
                ec.slot_group_id = target_group.id

        # Confirmed with no other date left in its group: the group is resolved,
        # as it is by the Confirm button. The confirm-with-siblings path above
        # closes it too; this one used to leave it open, and the 05:01 run then
        # reminded the member to confirm a booking already confirmed.
        closes_group = False
        if new_status == "confirmed" and slot.slot_group_id:
            group = SlotGroup.query.get(slot.slot_group_id)
            others_provisional = Slot.query.filter(
                Slot.slot_group_id == slot.slot_group_id,
                Slot.id != slot.id,
                Slot.status == "provisional",
                Slot.cancelled_at.is_(None),
                Slot.is_double_continuation == False,
            ).first()
            if group and group.status == "open" and not others_provisional:
                group.status = "confirmed"
                closes_group = True

        am_id, a_role = actor_info()
        write_audit("edit", slot.id, am_id, a_role, subject_member_id=slot.member_id)
        if closes_group and old_status == "provisional":
            write_audit("confirm", slot.id, am_id, a_role, subject_member_id=slot.member_id)
        db.session.commit()

        # A change of competition: notices waiting under the old one are about
        # this match, and everyone named is told it under its new name.
        from app import digest
        comp_changed = old_comp_pair != (competition_category, competition_format)
        if comp_changed:
            digest.rekey_competition(slot.member_id, *old_comp_pair,
                                     competition_category, competition_format)

        booker = acting_member or (Member.query.filter_by(id=slot.member_id, active=True).first() if slot.member_id else None)
        if booker:
            for pid in comp_added_ids:
                pm = next((m for m in partner_members if m.id == pid), None)
                if pm:
                    send_partner_added_notification(pm, slot, booker)
            for pid in comp_removed_ids:
                pm = Member.query.filter_by(id=pid, active=True).first()
                if pm:
                    send_partner_removed_notification(pm, slot, booker,
                                                      actor_name=staff_modifier_name,
                                                      actor_role=staff_modifier_role)
            added_by_name = booker.name if booker else "Staff"
            all_group_slots = [slot] + siblings
            for om in opponent_members:
                if om.id in opp_added_ids:
                    send_opponent_added_notification(om, all_group_slots, added_by_name)
            for oid in opp_removed_ids:
                om = Member.query.filter_by(id=oid, active=True).first()
                if om:
                    send_opponent_removed_notification(om, slot, added_by_name)
            # Provisional → confirmed via edit: notify retained partners and
            # opponents (newly added ones already get added-notification emails
            # that reflect the confirmed status; removed ones got removed emails).
            if old_status == "provisional" and slot.status == "confirmed":
                retained_partner_ids = old_comp_partner_ids & new_comp_partner_id_set
                for pid in retained_partner_ids:
                    pm = next((m for m in partner_members if m.id == pid), None)
                    if pm:
                        send_provisional_group_confirmed_participant(pm, booker, slot, [], "partner")
                retained_opp_ids = old_opp_ids & new_opp_id_set
                for oid in retained_opp_ids:
                    om = next((m for m in opponent_members if m.id == oid), None)
                    if om:
                        send_provisional_group_confirmed_participant(om, booker, slot, [], "opponent")
            elif (comp_added_ids or comp_removed_ids or opp_added_ids or opp_removed_ids
                  or (comp_changed and digest.should_hold(slot))):
                # Everybody else on the booking: their last email listed the
                # players and opponents as they were.
                _tell_others_named(
                    slot, staff_modifier_name or added_by_name,
                    {booker.id, slot.member_id} | set(comp_added_ids) | set(comp_removed_ids)
                    | set(opp_added_ids) | set(opp_removed_ids))

        if staff_modified_by_other and acting_member:
            send_booking_modified_by_staff(acting_member, slot, staff_modifier_name, staff_modifier_role)
        elif booker:
            send_booking_edit_confirmation(booker, slot)

        resp = {"ok": True, "grid_data": _fresh_grid(date_str)}
        if reallocation_occurred:
            resp["warning"] = "Rinks have been reallocated to accommodate your double-session booking."
        return jsonify(resp)

    # ── Reserved: partners + note ────────────────────────────────────────────
    if bt_key == "reserved":
        partner_ids   = data.get("partner_ids") or []
        visitor_count = max(0, int(data.get("visitor_count") or 0))

        if len(set(partner_ids)) != len(partner_ids):
            return jsonify({"ok": False, "error": "Duplicate partners are not allowed."})

        # The SLOT's own frozen cap, not today's rink_capacity. This is the line
        # the Snapshot Principle is about: comparing an existing booking against
        # live config means lowering rink_capacity makes every larger booking
        # already in the database un-editable, and the refusal is unsatisfiable
        # because it fires whatever the member is actually editing — a booking
        # note, a name, anything. The same reading is what let the edit panel
        # clamp a stored cap down without asking. Slots created before the cap
        # was snapshotted fall back to the club setting, which is what they were
        # created under; the migration backfills them so this should not fire.
        res_cap = slot.max_players or get_rink_capacity()
        total_res_players = 1 + len(partner_ids) + visitor_count
        if total_res_players > res_cap:
            return jsonify({"ok": False, "error": (
                f"A rink holds at most {res_cap} players — that would be {total_res_players} "
                f"(you + {len(partner_ids)} partner(s) + {visitor_count} visitor(s))."
            )})

        partner_members = []
        for pid in partner_ids:
            pm = Member.query.filter_by(id=pid, active=True).first()
            if not pm:
                return jsonify({"ok": False, "error": "One or more partners could not be found."})
            if acting_member and pm.id == acting_member.id:
                return jsonify({"ok": False, "error": "You cannot add yourself as a partner."})
            partner_members.append(pm)

        for pm in partner_members:
            if _session_clash(pm.id, slot.date, slot.session_time, exclude_slot_id=slot.id):
                return jsonify({"ok": False, "error": f"{pm.name} already has a booking in this session."})

        existing_res_active = (
            SlotPartner.query.filter_by(slot_id=slot.id)
            .filter(SlotPartner.withdrawn_at.is_(None)).all()
        )
        old_res_partner_ids = {p.member_id for p in existing_res_active if p.partner_type == "member" and p.member_id}
        new_res_partner_id_set = set(partner_ids)
        res_added_ids   = new_res_partner_id_set - old_res_partner_ids
        res_removed_ids = old_res_partner_ids - new_res_partner_id_set

        for p in existing_res_active:
            p.withdrawn_at = now
        for pm in partner_members:
            db.session.add(SlotPartner(
                slot_id=slot.id, member_id=pm.id, partner_type="member", joined_at=now,
            ))
        for _ in range(visitor_count):
            db.session.add(SlotPartner(
                slot_id=slot.id, member_id=None, partner_type="visitor",
                visitor_label="Visitor", joined_at=now,
            ))

        slot.booking_note = booking_note
        am_id, a_role = actor_info()
        write_audit("edit", slot.id, am_id, a_role, subject_member_id=slot.member_id)
        db.session.commit()

        booker = acting_member or (Member.query.filter_by(id=slot.member_id, active=True).first() if slot.member_id else None)
        if booker:
            for pid in res_added_ids:
                pm = next((m for m in partner_members if m.id == pid), None)
                if pm:
                    send_partner_added_notification(pm, slot, booker)
            for pid in res_removed_ids:
                pm = Member.query.filter_by(id=pid, active=True).first()
                if pm:
                    send_partner_removed_notification(pm, slot, booker,
                                                      actor_name=staff_modifier_name,
                                                      actor_role=staff_modifier_role)

        if staff_modified_by_other and acting_member:
            send_booking_modified_by_staff(acting_member, slot, staff_modifier_name, staff_modifier_role)
        elif booker:
            send_booking_edit_confirmation(booker, slot)

        return jsonify({"ok": True, "grid_data": _fresh_grid(date_str)})

    return jsonify({"ok": False, "error": "This booking type cannot be edited here."})
