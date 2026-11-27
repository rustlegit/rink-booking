import hmac
import ipaddress
import json
from datetime import date, datetime, timedelta, timezone

from flask import abort, current_app, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, logout_user
from sqlalchemy import func
from sqlalchemy.orm import joinedload

from app.main import bp
from app import hours as hours_mod
from app.models import db, Member, Steward, Rink, SessionConfig, Slot, SlotOpponent, SlotPartner, CompetitionType, KioskPinAttempt
from app.closed_week import closed_sessions_for_date, opened_sessions_for_date, horizon_last_dates, booking_opens_date
from app.utils import get_today, surname_sort_key, clash_labels, BUILD_ID, resolve_booking_horizon, get_rink_capacity, steward_elevation_remaining_ms, get_staff_pin_grace_minutes, clear_steward_elevation, get_client_ip, get_kiosk_pin_max_failures, get_kiosk_pin_cooldown_minutes, get_kiosk_pin_max_failures_per_ip, get_kiosk_card_probe_max_per_ip, SESSION_KIOSK_MEMBER_ID, SESSION_STEWARD_PIN_VERIFIED_AT, SESSION_STEWARD_ID_ELEVATED


def _get_session_times(for_date: date) -> list[int]:
    """Return the list of session start times applying on a given date."""
    config = (
        SessionConfig.query
        .filter(SessionConfig.effective_from_date <= for_date)
        .order_by(SessionConfig.effective_from_date.desc())
        .first()
    )
    if not config:
        return []
    return [int(t.strip()) for t in config.session_times.split(",")]


def _format_session_time(t: int) -> str:
    """Convert a numeric session time to a human-readable string.

    Examples: 930 -> '9:30am', 1400 -> '2:00pm'
    """
    h, m = divmod(t, 100)
    period = "am" if h < 12 else "pm"
    if h > 12:
        h -= 12
    if h == 0:
        h = 12
    return f"{h}:{m:02d}{period}"


def _format_last_updated(dt, today: date) -> str:
    """Format a datetime as 'H:MMxm today' or 'H:MMxm D Mon'."""
    h, m = dt.hour, dt.minute
    period = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    time_str = f"{h12}:{m:02d}{period}"
    if dt.date() == today:
        return f"{time_str} today"
    return f"{time_str} {dt.day} {dt.strftime('%b')}"


def _date_strip(today: date, display_date: date) -> list[dict]:
    """Return 8 date dicts from today through today+7, active cell marks display_date."""
    result = []
    for offset in range(0, 8):
        d = today + timedelta(days=offset)
        result.append({
            "date": d.isoformat(),
            "day": d.strftime("%a"),
            "day_long": d.strftime("%A"),
            "num": d.day,
            "month": d.strftime("%b"),
            "active": d == display_date,
        })
    return result


def _resolve_card_lines(slot, slots_by_id: dict, pool_line2: str | None = None) -> tuple:
    """Return (line1, line2, line3) for a slot, mirroring the Jinja grid template.

    Lines are driven by the booking-type snapshot stored on the slot
    (booking_type_lineN_source), not by the current booking_types.toml.

    pool_line2 — precomputed "N joined / M places" string for pool_count source slots.
    """
    if slot.is_double_continuation:
        primary = slots_by_id.get(slot.primary_slot_id)
        if primary:
            return _resolve_card_lines(primary, slots_by_id, pool_line2)
        return (slot.booking_type_display_name, None, None)

    raw_line = (slot.line1, slot.line2, slot.line3)
    sources  = (
        slot.booking_type_line1_source,
        slot.booking_type_line2_source,
        slot.booking_type_line3_source,
    )
    booker = slot.member.display_name if slot.member else ""
    out = []
    for i, src in enumerate(sources):
        if src == "type_name":
            v = slot.booking_type_display_name
        elif src == "text":
            v = raw_line[i]
        elif src == "category":
            v = slot.competition_category or slot.booking_type_display_name
        elif src == "format":
            v = slot.competition_format or ""
        elif src == "booker_name":
            v = booker
        elif src == "booking_note":
            v = slot.booking_note or ""
        elif src == "pool_count":
            v = pool_line2 or ""
        else:  # "none" or unknown
            v = ""
        out.append(v)
    return out[0], out[1], out[2]


def _bt_class(slot) -> str:
    key = slot.booking_type_key
    return "bt-mixed-drive" if key == "mixed_drive" else f"bt-{key}"


def _line_css(style_str: str, size_str: str) -> str:
    """Build an inline CSS style string from booking type line style/size config."""
    parts = []
    if size_str:
        parts.append(f"font-size:{size_str}")
    for word in (style_str or "").lower().split():
        if word == "bold":        parts.append("font-weight:bold")
        elif word == "italic":    parts.append("font-style:italic")
        elif word == "underline": parts.append("text-decoration:underline")
        elif word == "uppercase": parts.append("text-transform:uppercase")
    return ";".join(parts)


def _closed_card_appearance() -> dict:
    """Appearance of a DERIVED closed card, for cells the closed-week map shuts
    and no slot occupies.

    Read live from booking_types.toml rather than snapshotted, because a derived
    closure has no slot to snapshot onto — that is the one place the snapshot
    principle cannot apply. Built from the same fields _build_grid_data copies off
    a real closed slot so the two are indistinguishable on the grid.
    """
    cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get("closed", {})
    return {
        "line1":        cfg.get("display_name", "Closed"),
        "line1_css":    _line_css(cfg.get("line1_style", ""), cfg.get("line1_size", "")),
        "bg_color":     cfg.get("background_colour", "#9c9c9c"),
        "border_color": cfg.get("border_colour", "#6e6e6e"),
        "text_color":   cfg.get("text_colour", "black"),
        "light_bg":     cfg.get("text_colour", "black") == "black",
    }


def _build_grid_data(display_date: date, today: date) -> dict:
    """Build the grid JSON payload for a given date (shared by page load and AJAX endpoint)."""
    session_times = _get_session_times(display_date)
    rinks = Rink.query.filter_by(active=True).order_by(Rink.number).all()
    slots = (
        Slot.query
        .options(joinedload(Slot.member), joinedload(Slot.batch))
        .filter(Slot.date == display_date, Slot.status != "cancelled")
        .all()
    )
    slot_lookup = {(s.session_time, s.rink_id): s for s in slots}
    slots_by_id = {s.id: s for s in slots}
    session_labels = {t: _format_session_time(t) for t in session_times}

    # Preload active partners for all slots on this date
    slot_ids = [s.id for s in slots]
    partners_by_slot: dict[int, list] = {}
    if slot_ids:
        all_partners = (
            SlotPartner.query
            .options(joinedload(SlotPartner.member))
            .filter(
                SlotPartner.slot_id.in_(slot_ids),
                SlotPartner.withdrawn_at.is_(None),
            )
            .all()
        )
        for p in all_partners:
            partners_by_slot.setdefault(p.slot_id, []).append(p)

    # Preload active opponents for competition slots on this date
    comp_slot_ids = [s.id for s in slots if s.booking_type_key == "competition"]
    opponents_by_slot: dict[int, list] = {}
    if comp_slot_ids:
        all_opponents = (
            SlotOpponent.query
            .options(joinedload(SlotOpponent.member))
            .filter(
                SlotOpponent.slot_id.in_(comp_slot_ids),
                SlotOpponent.removed_at.is_(None),
            )
            .all()
        )
        for o in all_opponents:
            opponents_by_slot.setdefault(o.slot_id, []).append(o)

    # Build team_size lookup: (category, format) -> team_size
    comp_type_sizes = {(ct.category, ct.format): ct.team_size for ct in CompetitionType.query.all()}

    # For provisional group slots, compute how many siblings each slot has
    group_ids = list({s.slot_group_id for s in slots if s.slot_group_id})
    sibling_counts: dict[int, int] = {}
    if group_ids:
        counts = (
            db.session.query(Slot.slot_group_id, func.count(Slot.id))
            .filter(Slot.slot_group_id.in_(group_ids), Slot.cancelled_at.is_(None))
            .group_by(Slot.slot_group_id)
            .all()
        )
        sibling_counts = {gid: cnt - 1 for gid, cnt in counts}

    booking_types_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"]

    # Identify pool types and compute pool-level data for this date.
    # Pool = all non-cancelled slots sharing (batch_id, booking_type_key, session_time).
    # All SlotPartner records for a pool are stored on the anchor slot — the
    # lowest-id NON-auto slot (see app.pool.pool_anchor); plain lowest-id diverges
    # from the join/leave routes once a reshape adds high-id non-auto rinks.
    pool_types = {k for k, v in booking_types_cfg.items() if v.get("pool_booking")}

    # Group pool slots: key = (batch_id, booking_type_key, session_time)
    pool_groups: dict[tuple, list] = {}
    for s in slots:
        if s.booking_type_key in pool_types and s.batch_id is not None:
            key = (s.batch_id, s.booking_type_key, s.session_time)
            pool_groups.setdefault(key, []).append(s)

    # Compute pool data per group
    from app.pool import pool_anchor
    pool_data: dict[tuple, dict] = {}
    for key, pslots in pool_groups.items():
        sorted_pslots = sorted(pslots, key=lambda s: s.id)
        anchor        = pool_anchor(sorted_pslots)
        bt_key        = anchor.booking_type_key
        bt_cfg_p      = booking_types_cfg.get(bt_key, {})
        max_players   = bt_cfg_p.get("max_players", 4)
        pool_mj       = bt_cfg_p.get("pool_member_joining", False)
        pool_guests   = bt_cfg_p.get("pool_member_guests", False)
        pool_partners = partners_by_slot.get(anchor.id, [])
        count         = len(pool_partners)
        capacity      = max_players * len(sorted_pslots)
        # Ladder hours: each hour holds half the places, and each name carries
        # (h1) or (h2) unless that person has two games (see app/hours.py).
        hour_mode     = anchor.booking_type_hour_choice == hours_mod.FIRST_SECOND
        marks         = (hours_mod.ladder_marks(pool_partners, len(sorted_pslots), max_players)
                         if hour_mode else {})
        if hour_mode:
            # Joining order, not the alphabetical order every other list uses:
            # second games go to the earliest joiners, so the order is what
            # explains why one name has two games and the next has one.
            pool_partners = sorted(pool_partners, key=lambda p: (p.joined_at, p.id))
        hour2         = sum(1 for p in pool_partners if p.hours == hours_mod.SECOND)
        pool_names    = clash_labels(p.member for p in pool_partners)
        pool_data[key] = {
            "anchor_id":           anchor.id,
            "count":               count,
            "capacity":            capacity,
            "pool_member_joining": pool_mj,
            "pool_member_guests":  pool_guests,
            "hour_mode":           hour_mode,
            "hour1":               count - hour2,
            "hour2":               hour2,
            "hour_places":         hours_mod.per_hour_places(len(sorted_pslots), max_players),
            "participants": [
                {
                    "name":       pool_names[p.member_id] if p.member else (p.visitor_label or "Visitor"),
                    "member_id":  p.member_id,
                    "sp_id":      p.id,
                    "is_visitor": p.partner_type == "visitor",
                    "mark":       marks.get(p.id, ""),
                }
                for p in pool_partners
            ],
        }

    slots_json: dict[str, dict] = {}
    for st in session_times:
        st_dict = {}
        for rink in rinks:
            slot = slot_lookup.get((st, rink.id))
            if slot:
                # Pool data for this slot (if applicable)
                is_pool   = slot.booking_type_key in pool_types and slot.batch_id is not None
                pool_key  = (slot.batch_id, slot.booking_type_key, st) if is_pool else None
                pd        = pool_data.get(pool_key) if pool_key else None

                pool_line2 = None
                if pd and slot.booking_type_line2_source == "pool_count":
                    pool_line2 = f"{pd['count']} joined / {pd['capacity']} places"

                line1, line2, line3 = _resolve_card_lines(slot, slots_by_id, pool_line2)
                if pd and pd["hour_mode"] and pool_line2 and not line3:
                    line3 = (f"Hour 1: {pd['hour1']}/{pd['hour_places']} · "
                             f"Hour 2: {pd['hour2']}/{pd['hour_places']}")

                # Continuation slots inherit group membership, partners, and opponents from their primary
                if slot.is_double_continuation and slot.primary_slot_id:
                    primary           = slots_by_id.get(slot.primary_slot_id)
                    active_partners   = partners_by_slot.get(slot.primary_slot_id, [])
                    active_opponents  = opponents_by_slot.get(slot.primary_slot_id, [])
                    eff_group_id      = primary.slot_group_id if primary else None
                    eff_sibling_count = sibling_counts.get(eff_group_id, 0) if eff_group_id else 0
                    eff_cat  = primary.competition_category if primary else slot.competition_category
                    eff_fmt  = primary.competition_format   if primary else slot.competition_format
                else:
                    active_partners   = partners_by_slot.get(slot.id, [])
                    active_opponents  = opponents_by_slot.get(slot.id, [])
                    eff_group_id      = slot.slot_group_id
                    eff_sibling_count = sibling_counts.get(eff_group_id, 0) if eff_group_id else 0
                    eff_cat  = slot.competition_category
                    eff_fmt  = slot.competition_format
                team_size = comp_type_sizes.get((eff_cat, eff_fmt), 4) if slot.booking_type_key == "competition" else 0
                # partners_missing_count: how many member partners are still needed
                # to complete a competition team. Booker counts as 1 of team_size.
                if slot.booking_type_key == "competition" and team_size > 0:
                    partners_missing_count = max(0, (team_size - 1) - len(active_partners))
                else:
                    partners_missing_count = 0
                partners_complete = partners_missing_count == 0
                # Singles needs a marker. The reminder shows once the date is
                # confirmed — a marker is not arranged for dates only on offer.
                marker_slot   = (slots_by_id.get(slot.primary_slot_id) or slot) if slot.is_double_continuation else slot
                marker_name   = (marker_slot.marker_name or "") if slot.booking_type_key == "competition" else ""
                marker_needed = (slot.booking_type_key == "competition" and team_size == 1
                                 and slot.status == "confirmed" and not marker_name
                                 and display_date >= today)
                # Booker, partners and opponents are one list of names in the panel.
                slot_names = clash_labels(
                    [slot.member] + [p.member for p in active_partners]
                    + [o.member for o in active_opponents])

                st_dict[str(rink.id)] = {
                    "slot_id":                slot.id,
                    "booking_type_key":       slot.booking_type_key,
                    "bt_class":               _bt_class(slot),
                    "line1":                  line1 or "",
                    "line2":                  line2 or "",
                    "line3":                  line3 or "",
                    # The staff Edit panel of an Other booking shows these.
                    "on_calendar":            bool(slot.on_calendar),
                    "calendar_time":          slot.calendar_time,
                    "line1_css":              _line_css(slot.booking_type_line1_style, slot.booking_type_line1_size),
                    "line2_css":              _line_css(slot.booking_type_line2_style, slot.booking_type_line2_size),
                    "line3_css":              _line_css(slot.booking_type_line3_style, slot.booking_type_line3_size),
                    "bg_color":               slot.booking_type_background_colour,
                    "border_color":           slot.booking_type_border_colour,
                    "text_color":             slot.booking_type_text_colour,
                    "light_bg":               slot.booking_type_text_colour == "black",
                    "is_double_primary":      bool(slot.is_double_session and not slot.is_double_continuation),
                    "is_double_continuation": bool(slot.is_double_continuation),
                    "status":                 slot.status,
                    "member_id":              slot.member_id,
                    "player_count":           len(active_partners),
                    "max_players":            slot.max_players,
                    "manually_closed":        bool(slot.manually_closed),
                    "booking_note":           slot.booking_note or "",
                    "competition_category":   slot.competition_category,
                    "competition_format":     slot.competition_format,
                    "joining_allowed":        bool(slot.booking_type_joining_allowed),
                    "booking_horizon_days":   resolve_booking_horizon(booking_types_cfg.get(slot.booking_type_key, {})),
                    "has_owner":              bool(slot.booking_type_has_owner),
                    "reallocation_allowed":   bool(slot.booking_type_reallocation_allowed),
                    "slot_group_id":          eff_group_id,
                    "group_sibling_count":    eff_sibling_count,
                    "late_finish_approval":   slot.late_finish_approval,
                    "is_pool":                is_pool,
                    "pool_member_joining":    pd["pool_member_joining"] if pd else False,
                    "pool_member_guests":     pd["pool_member_guests"] if pd else False,
                    "pool_count":             pd["count"] if pd else 0,
                    "pool_capacity":          pd["capacity"] if pd else 0,
                    "pool_participants":      pd["participants"] if pd else [],
                    "pool_hour_mode":         pd["hour_mode"] if pd else False,
                    "pool_hour1":             pd["hour1"] if pd else 0,
                    "pool_hour2":             pd["hour2"] if pd else 0,
                    "pool_hour_places":       pd["hour_places"] if pd else 0,
                    "hour_choice":            slot.booking_type_hour_choice,
                    "booker_hours":           slot.booker_hours,
                    "member_name":            slot.member.display_name if slot.member else "",
                    "booker_label":           slot_names[slot.member_id] if slot.member else "",
                    "batch_id":               slot.batch_id,
                    "batch_name":             slot.batch.batch_id if slot.batch_id else None,
                    "admin_modified":         slot.modified_at is not None,
                    "auto_allocated":         bool(slot.auto_allocated),
                    "partners":               [
                        {
                            "sp_id":      p.id,
                            "name":       slot_names[p.member_id] if p.member else (p.visitor_label or "Visitor"),
                            "member_id":  p.member_id,
                            "is_visitor": p.partner_type == "visitor",
                            "hours":      p.hours,
                        }
                        for p in active_partners
                    ],
                    "opponents":              [
                        {
                            "id":        o.id,
                            "name":      slot_names[o.member_id] if o.member else "",
                            "member_id": o.member_id,
                        }
                        for o in active_opponents
                    ],
                    "team_size":              team_size,
                    "partners_complete":      partners_complete,
                    "partners_missing_count": partners_missing_count,
                    "marker_name":            marker_name,
                    "marker_needed":          marker_needed,
                }
        slots_json[str(st)] = st_dict

    # Roll-up reduction budget left in each session, so the booking form can
    # offer only the maxima the session can afford. Worked out from the slots
    # already loaded — no extra queries on a payload the grid polls. The server
    # checks again on save; this is what the form offers, not the authority.
    from app.rollup_budget import budget_left_from_slots
    active_rink_ids = {r.id for r in rinks}
    slots_by_session: dict[int, list] = {}
    for s in slots:
        slots_by_session.setdefault(s.session_time, []).append(s)
    rollup_budget_left = {
        str(st): budget_left_from_slots(slots_by_session.get(st, []), active_rink_ids)
        for st in session_times
    }

    # Sessions the closed-week map shuts on this date. Derived, so there are no
    # slot rows: the client draws a Closed card in every cell of these sessions
    # that has no slot, and a real slot in one of them simply wins on its rink.
    closed_sessions = closed_sessions_for_date(display_date)
    # Sessions a dated exception has opened. Only staff act on these — the button
    # that puts one back is in the staff side of the booking panel — but the list
    # rides in the same payload because the grid is built once for everyone and a
    # session time is not a secret.
    opened_sessions = opened_sessions_for_date(display_date)

    # The booking window, resolved server-side and sent as DATES. A horizon
    # counts open days, so the client cannot work it out by adding days to today
    # — and should not have to: it compares the date it is showing against these
    # and is then incapable of offering a cell the server would refuse. Keyed by
    # the horizon in days, one entry per distinct value across all booking types,
    # so a create check, a join check and a copy check all look up their own.
    horizons = {resolve_booking_horizon(bt) for bt in booking_types_cfg.values()}
    last_dates = horizon_last_dates(today, horizons)

    # Only for a date beyond every member horizon, where the free cell says when
    # booking opens instead of "Free". Computed here rather than in the browser
    # because it means walking back over the closures, and skipped entirely on
    # the ordinary dates that are inside the window.
    member_horizons = {
        resolve_booking_horizon(bt) for bt in booking_types_cfg.values()
        if bt.get("member_create_allowed") and not bt.get("staff_only")
    }
    opens = None
    if member_horizons and display_date > max(last_dates[h] for h in member_horizons):
        opens = booking_opens_date(display_date, max(member_horizons))

    # For each horizon the displayed date lies beyond, the first day on which it
    # comes inside — what "opens for joining on ..." shows on an event that
    # cannot be joined yet. Empty on the ordinary dates inside every window.
    opens_by_horizon = {
        h: booking_opens_date(display_date, h)
        for h in horizons if display_date > last_dates[h]
    }

    # Inside the freeze nothing is moved to another rink, so the page does not
    # offer a booking that depends on it. The booking routes apply the rule.
    from app.booking.routes import _reallocation_freeze_days

    freeze_days = _reallocation_freeze_days()

    return {
        "date":            display_date.isoformat(),
        "today":           today.isoformat(),
        "reallocation_freeze_days": freeze_days,
        "reallocation_frozen":      (display_date - today).days < freeze_days,
        "session_times":   session_times,
        "session_labels":  {str(t): session_labels[t] for t in session_times},
        "rinks":           [{"id": r.id, "number": r.number} for r in rinks],
        "slots":           slots_json,
        "closed_sessions": sorted(closed_sessions),
        "opened_sessions": sorted(opened_sessions),
        "closed_card":     _closed_card_appearance(),
        "rollup_budget_left": rollup_budget_left,
        "horizon_last_date": {str(h): d.isoformat() for h, d in last_dates.items()},
        "booking_opens":   opens.isoformat() if opens else None,
        "horizon_opens_date": {str(h): d.isoformat() for h, d in opens_by_horizon.items()},
        # The server's own steward elevation clock, in milliseconds, so the
        # browser never has to keep a second copy of it. Every response that
        # carries a grid payload carries this, and so does each poll — which is
        # what makes the countdown in the header decay honestly while the
        # steward is reading rather than clicking. 0 for everyone else.
        "steward_elevation_ms": steward_elevation_remaining_ms(),
        # The commit this server is running. A page compares each poll's value
        # with the one it was drawn with and reloads itself when they differ, so
        # a page left open across a deploy does not go on running the old script
        # against the new server (see gReloadIfStale in grid.html).
        "build": BUILD_ID,
    }



def _is_local_path(url):
    """A path on this site, safe to put in an href or redirect to: one leading
    slash, not two (//host is another site), no backslash, double quote, angle
    bracket, whitespace or control character. An apostrophe is allowed: url_for
    leaves one unencoded in a member filter (O'Brien), and every place the value
    is written is a double-quoted, escaped attribute or tojson."""
    if not url or not url.startswith("/") or url.startswith("//"):
        return False
    return not any(c in url for c in '\\"<> ') and all(32 < ord(c) < 127 for c in url)

@bp.route("/grid-data")
@login_required
def grid_data_endpoint():
    date_param = request.args.get("date")
    try:
        display_date = date.fromisoformat(date_param) if date_param else get_today()
    except ValueError:
        display_date = get_today()
    today = get_today()
    # The polls stand in for a scheduler: held booking emails whose quiet
    # period has passed go out on one of them (app/digest.py).
    from app import digest
    digest.flush_on_poll()
    return jsonify(_build_grid_data(display_date, today))


@bp.route("/keepalive", methods=["POST"])
@login_required
def keepalive():
    """Confirms the session is still alive. The before_request hook updates
    last_activity automatically; this just returns ok for the client overlay."""
    return jsonify(ok=True)


@bp.route("/kiosk/grid-data")
def kiosk_grid_data():
    if not _kiosk_access_allowed():
        abort(404)
    date_param = request.args.get("date")
    try:
        display_date = date.fromisoformat(date_param) if date_param else get_today()
    except ValueError:
        display_date = get_today()
    today = get_today()
    # The polls stand in for a scheduler: held booking emails whose quiet
    # period has passed go out on one of them (app/digest.py).
    from app import digest
    digest.flush_on_poll()
    return jsonify(_build_grid_data(display_date, today))


def _render_grid(is_kiosk=False, force_desktop=False,
                 preselected_slot_id=None, return_url="",
                 reinstate_slot_id=None):
    """Build and render the grid page. Shared between / and /kiosk."""
    date_param = request.args.get("date")
    try:
        display_date = date.fromisoformat(date_param) if date_param else get_today()
    except ValueError:
        display_date = get_today()

    if not is_kiosk:
        if not force_desktop:
            force_desktop = request.args.get("layout") == "desktop"
        if preselected_slot_id is None:
            preselected_slot_id = request.args.get("slot_id", type=int)
        if not return_url:
            return_url = request.args.get("return_url", "")
            if not _is_local_path(return_url):
                return_url = ""
        if reinstate_slot_id is None:
            reinstate_slot_id = request.args.get("reinstate_slot_id", type=int)
        # Reinstate is a staff action: a member's page is never handed a
        # cancelled booking's booker and type.
        if reinstate_slot_id:
            from app.booking.routes import _current_is_staff
            if not (current_user.is_authenticated and _current_is_staff()):
                reinstate_slot_id = None

    reinstate_slot = None
    if reinstate_slot_id:
        _rs = (Slot.query
               .options(joinedload(Slot.rink), joinedload(Slot.member))
               .filter_by(id=reinstate_slot_id)
               .first())
        if _rs and _rs.cancelled_at:
            reinstate_slot = {
                "slot_id":       _rs.id,
                "booking_type":  _rs.booking_type_display_name or _rs.booking_type_key,
                "member_name":   _rs.member.display_name if _rs.member else None,
            }

    today = get_today()

    grid_data = _build_grid_data(display_date, today)
    session_times  = grid_data["session_times"]
    session_labels = {int(k): v for k, v in grid_data["session_labels"].items()}
    rinks          = Rink.query.filter_by(active=True).order_by(Rink.number).all()

    prev_date  = display_date - timedelta(days=1)
    next_date  = display_date + timedelta(days=1)
    date_strip = _date_strip(today, display_date)

    slot_lookup = {}
    slots_by_id = {}
    if session_times:
        slots = (
            Slot.query
            .filter(Slot.date == display_date, Slot.status != "cancelled")
            .all()
        )
        slot_lookup = {(s.session_time, s.rink_id): s for s in slots}
        slots_by_id = {s.id: s for s in slots}

    cfg = current_app.config["APP_CONFIG"]
    display_cfg = cfg["SETTINGS"].get("display", {})
    card_tap_hold_ms         = display_cfg.get("card_tap_hold_ms", 1000)
    card_tap_fill_ms         = display_cfg.get("card_tap_fill_ms", 600)
    session_advance_ms       = display_cfg.get("session_advance_ms", 150)
    card_advance_ms          = display_cfg.get("card_advance_ms", 400)
    booking_confirm_close_ms = display_cfg.get("booking_confirm_close_ms", 2000)
    poll_interval_ms         = display_cfg.get("availability_poll_seconds", 30) * 1000
    kiosk_inactivity_ms      = cfg["SETTINGS"].get("kiosk", {}).get("kiosk_inactivity_seconds", 60) * 1000
    kiosk_browse_reset_ms    = cfg["SETTINGS"].get("kiosk", {}).get("kiosk_browse_reset_seconds", 0) * 1000

    current_user_is_steward = False
    kiosk_stewards          = []

    current_member_name = None
    if is_kiosk:
        # Kiosk is a shared device — ignore browser login state entirely.
        # Member identity comes only from the kiosk card+PIN flow.
        kiosk_id = session.get(SESSION_KIOSK_MEMBER_ID)
        current_member_id = kiosk_id if kiosk_id else None
        if kiosk_id:
            _kiosk_member = Member.query.get(kiosk_id)
            if _kiosk_member and _kiosk_member.active:
                current_member_name = _kiosk_member.name
            else:
                current_member_id = None
                session.pop(SESSION_KIOSK_MEMBER_ID, None)
        # By surname. The name is one string, so ordering it in SQL orders by
        # forename — which is not how anybody looks for their own name in a list.
        steward_list = sorted(
            Steward.query.filter_by(active=True).all(),
            key=lambda s: surname_sort_key(s.name),
        )
        kiosk_stewards = [{"id": s.id, "name": s.name} for s in steward_list]
    else:
        _user = current_user._get_current_object()
        current_member_id = _user.id if isinstance(_user, Member) and _user.active else None
        if isinstance(_user, Member) and _user.active:
            current_member_name = _user.name
            current_user_is_steward = Steward.query.filter_by(
                member_id=_user.id, active=True
            ).count() > 0

    steward_elevation_ms = steward_elevation_remaining_ms()
    if is_kiosk:
        current_is_staff = steward_elevation_ms > 0
    else:
        current_is_staff = bool(current_user.is_staff) or steward_elevation_ms > 0

    kiosk_elevated_steward_name = None
    if is_kiosk and steward_elevation_ms > 0:
        elevated_id = session.get(SESSION_STEWARD_ID_ELEVATED)
        if elevated_id:
            elevated_steward = Steward.query.get(elevated_id)
            if elevated_steward:
                kiosk_elevated_steward_name = elevated_steward.name
    steward_grace_ms     = get_staff_pin_grace_minutes() * 60000

    booking_cutoff_minutes = cfg["SETTINGS"].get("booking", {}).get("booking_cutoff_minutes", 60)
    rink_capacity          = get_rink_capacity()

    _order = {"rollup": 0, "reserved": 1, "competition": 2}
    member_booking_types = sorted(
        [
            {
                "key":                     bt["key"],
                "display_name":            bt["display_name"],
                "horizon_days":            resolve_booking_horizon(bt),
                "double_session_allowed":  bool(bt.get("double_session_allowed", False)),
                "member_sets_max_players": bool(bt.get("member_sets_max_players", False)),
                "has_note":                bt.get("line3_source") == "booking_note",
                "partner_entry":           bt.get("partner_entry", "none"),
                "hour_choice":             bt.get("hour_choice", "none"),
                "can_trigger_reallocation": bool(bt.get("can_trigger_reallocation", False)),
            }
            for bt in cfg["BOOKING_TYPES"].values()
            if bt.get("member_create_allowed") and not bt.get("staff_only")
        ],
        key=lambda b: _order.get(b["key"], 99),
    )

    comp_types = CompetitionType.query.filter_by(active=True).order_by(
        CompetitionType.category, CompetitionType.format
    ).all()
    _by_cat: dict[str, list] = {}
    for ct in comp_types:
        _by_cat.setdefault(ct.category, []).append({
            "name":              ct.format,
            "team_size":         ct.team_size,
            "sessions_required": ct.sessions_required,   # 0 = member chooses, 1, or 2
            "note":              ct.note or "",
        })
    for _cat in _by_cat:
        _by_cat[_cat].sort(key=lambda x: x["name"])
    competition_types = {"by_category": dict(sorted(_by_cat.items()))}

    grid_url      = "main.kiosk"      if is_kiosk else "main.index"
    grid_data_url = "main.kiosk_grid_data" if is_kiosk else "main.grid_data_endpoint"

    from flask import url_for
    return render_template(
        "main/grid.html",
        display_date=display_date,
        session_times=session_times,
        session_labels=session_labels,
        rinks=rinks,
        slot_lookup=slot_lookup,
        slots_by_id=slots_by_id,
        prev_date=prev_date,
        next_date=next_date,
        today=today,
        date_strip=date_strip,
        # Passed as Python objects, NOT pre-serialised strings: the template
        # renders them with | tojson, which escapes < > & ' so a member-supplied
        # value cannot close the enclosing <script> element. json.dumps does not
        # escape those, and with | safe a booking note containing "</script>"
        # ended the script tag and everything after it parsed as markup.
        grid_data_json=grid_data,
        card_tap_hold_ms=card_tap_hold_ms,
        card_tap_fill_ms=card_tap_fill_ms,
        session_advance_ms=session_advance_ms,
        card_advance_ms=card_advance_ms,
        booking_confirm_close_ms=booking_confirm_close_ms,
        poll_interval_ms=poll_interval_ms,
        force_desktop=force_desktop,
        is_kiosk=is_kiosk,
        kiosk_inactivity_ms=kiosk_inactivity_ms,
        kiosk_browse_reset_ms=kiosk_browse_reset_ms,
        grid_url=grid_url,
        grid_data_url=grid_data_url,
        current_member_id=current_member_id,
        current_member_name=current_member_name,
        current_is_staff=current_is_staff,
        current_user_is_steward=current_user_is_steward,
        steward_grace_ms=steward_grace_ms,
        steward_elevation_ms=steward_elevation_ms,
        kiosk_stewards_json=kiosk_stewards,
        kiosk_elevated_steward_name=kiosk_elevated_steward_name,
        booking_cutoff_minutes=booking_cutoff_minutes,
        rink_capacity=rink_capacity,
        member_booking_types_json=member_booking_types,
        competition_types_json=competition_types,
        preselected_slot_id=preselected_slot_id,
        return_url=return_url,
        reinstate_slot_json=reinstate_slot,
        reinstate_slot_id=reinstate_slot_id,
    )


@bp.route("/")
@login_required
def index():
    return _render_grid()


@bp.route("/help")
def help_guide():
    """Brief member-facing booking guide. Open to all (incl. kiosk)."""
    return render_template("main/help.html", active_page="guide")


@bp.route("/help/faq")
def help_faq():
    """Member-facing FAQ with more detail. Open to all (incl. kiosk)."""
    return render_template("main/faq.html", active_page="faq")


@bp.route("/calendar.js")
def club_calendar_js():
    """The matches table for the Calendar page of the club website, which loads
    this script from its own page. Open to all: it holds only what the club
    publishes, the bookings marked On calendar. See app/calendar.py."""
    from app.calendar import script
    resp = current_app.response_class(script(get_today()),
                                      mimetype="application/javascript")
    # A visitor's browser asks again after five minutes at most.
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp


KIOSK_COOLDOWN_MESSAGE = ("Too many incorrect attempts. Please try again in "
                          "{minutes} minutes, or ask the steward to book for you.")

# Deliberately NOT the cooldown message above. Nobody who trips the lookup gate
# has got anything wrong, so telling them they made too many incorrect attempts
# would be both untrue and confusing on the one occasion an honest member ever
# sees it.
KIOSK_BUSY_MESSAGE = ("The kiosk is not accepting card numbers just now. Please "
                      "ask the steward to book for you.")


# Name is deliberately dull: it must not advertise what it holds if anyone reads
# the browser's cookie list at the kiosk.
KIOSK_TOKEN_COOKIE = "kiosk_device"
# Ten years. The kiosk is a fixed appliance; a cookie that expires is a kiosk that
# goes dark on a date nobody has written down. Re-presented on every boot anyway.
KIOSK_TOKEN_COOKIE_MAX_AGE = 10 * 365 * 24 * 60 * 60


def _kiosk_configured_token():
    """The device token from secrets.toml, or "" if none is configured."""
    return current_app.config["APP_CONFIG"].get("KIOSK_DEVICE_TOKEN", "")


def _token_matches(presented, token):
    """Constant-time compare, tolerant of a non-ASCII or oversized value."""
    if not presented or not token:
        return False
    try:
        return hmac.compare_digest(presented.encode("utf-8"), token.encode("utf-8"))
    except (AttributeError, UnicodeError):
        return False


def _kiosk_ip_allowed():
    """Return True if the request comes from an allowed IP for the kiosk."""
    allowed = current_app.config["APP_CONFIG"].get("KIOSK_ALLOWED_IP", "0.0.0.0/0")
    try:
        network = ipaddress.ip_network(allowed, strict=False)
        if network.num_addresses == 2 ** 32:  # 0.0.0.0/0 — allow all
            return True
        # The client IP is the LAST X-Forwarded-For entry — the one PA's nginx
        # appends. Entries to its left are supplied by the caller: reading the
        # first one let anyone reach /kiosk from anywhere with a single forged
        # header, which is the whole lock defeated. See get_client_ip().
        client_str = get_client_ip() or ""
        return ipaddress.ip_address(client_str) in network
    except ValueError:
        return False


def _kiosk_access_allowed():
    """The gate on every kiosk route.

    Token configured -> the token is REQUIRED and the IP is not consulted.
    Token absent      -> fall back to the IP allow-list.

    Deliberately NOT "token OR allowed IP": defeating the weaker of two
    alternatives is still a way in, so an either/or gate is no stronger than the
    IP lock alone and buys nothing for the work. Requiring the token means the
    control no longer depends on PythonAnywhere appending exactly one proxy hop
    (see get_client_ip()) and survives a move to another host.

    The fallback direction matters too: a token that is lost, blanked or never
    set degrades to the club /32 rather than to an open kiosk. That also leaves
    a local or private-LAN instance with no token in its own secrets.toml
    working untouched.
    """
    if _kiosk_configured_token():
        return _token_matches(request.cookies.get(KIOSK_TOKEN_COOKIE), _kiosk_configured_token())
    return _kiosk_ip_allowed()


@bp.route("/kiosk")
def kiosk():
    # The Pi presents the token as ?k=... on every boot; exchange it for a
    # persistent cookie and redirect to the bare URL. The redirect is what keeps
    # the token out of PA's access log Referer field on every subsequent
    # grid-data poll -- without it the secret would be logged all day, every day.
    token = _kiosk_configured_token()
    if token and _token_matches(request.args.get("k"), token):
        response = redirect(url_for("main.kiosk"))
        response.set_cookie(
            KIOSK_TOKEN_COOKIE, token,
            max_age=KIOSK_TOKEN_COOKIE_MAX_AGE,
            httponly=True,
            # One source for every cookie's Secure flag — see create_app(). Not
            # request.is_secure: there is no ProxyFix in the tree, so behind a
            # proxy that value reflects what the WSGI layer was told rather than
            # what the browser did, and guessing wrong drops the flag silently.
            secure=not current_app.config["APP_CONFIG"]["INSECURE_COOKIES"],
            samesite="Lax",
        )
        return response

    if not _kiosk_access_allowed():
        abort(404)
    if current_user.is_authenticated:
        logout_user()
    session.pop(SESSION_KIOSK_MEMBER_ID, None)
    clear_steward_elevation()
    return _render_grid(is_kiosk=True, force_desktop=True)


def _record_kiosk_attempt(member_id, ip, success):
    """Write one row to kiosk_pin_attempt. Committed immediately: a failure must
    be counted even though the request goes on to return an error."""
    db.session.add(KioskPinAttempt(
        member_id=member_id,
        ip=ip,
        created_at=datetime.now(timezone.utc),
        success=success,
    ))
    db.session.commit()


def _kiosk_pin_failures_since(cutoff, member_id=None, ip=None):
    """Count failed PIN attempts since cutoff, for a member or from an IP.

    A PIN failure is a failure attached to a MEMBER. A card number that matched
    nobody never reached the PIN check -- there was no member to check one
    against -- so it is not counted here; it is a card probe, and
    _kiosk_card_probes_since() is what bounds those. Keeping the two apart is the
    point: one counter answering two unrelated questions is what let the step-1
    lookup go uncounted for months while everyone assumed this gate covered it.
    """
    q = KioskPinAttempt.query.filter(
        KioskPinAttempt.member_id.isnot(None),
        KioskPinAttempt.success.is_(False),
        KioskPinAttempt.created_at >= cutoff,
    )
    if member_id is not None:
        q = q.filter(KioskPinAttempt.member_id == member_id)
    if ip is not None:
        q = q.filter(KioskPinAttempt.ip == ip)
    return q.count()


def _record_kiosk_probe(ip):
    """Write one row for a card number that resolved to a member without a PIN.

    Stored as member_id NULL with success True. Its sibling -- a card number that
    matched nobody -- is already written as member_id NULL with success False by
    _record_kiosk_attempt(). Both are card probes and both are counted by
    _kiosk_card_probes_since(); the null member id is what marks them, so no
    migration and no new row shape was needed.

    Not recorded as a member failure, deliberately: that would put a member into
    cooldown when somebody merely typed their card number.
    """
    db.session.add(KioskPinAttempt(
        member_id=None,
        ip=ip,
        created_at=datetime.now(timezone.utc),
        success=True,
    ))
    db.session.commit()


def _kiosk_card_probes_since(cutoff, ip):
    """Count card numbers tried from one IP since cutoff, hit or miss.

    Both outcomes are counted because both are informative to somebody walking a
    range: a miss says the number is unused, a hit returns the member's name.
    They are two stages of one attack -- find the valid numbers, then harvest the
    names -- so they share one budget.
    """
    return KioskPinAttempt.query.filter(
        KioskPinAttempt.member_id.is_(None),
        KioskPinAttempt.ip == ip,
        KioskPinAttempt.created_at >= cutoff,
    ).count()


@bp.route("/kiosk/identify", methods=["POST"])
def kiosk_identify():
    """Identify a member at the kiosk from card number and, if they have set one,
    a 6-digit PIN.

    Unauthenticated by design — the card number and PIN *are* the credential.
    Failures are therefore counted in kiosk_pin_attempt and throttled the same
    way steward PINs are; see the [kiosk] block in system_settings.toml for why
    these are cooldowns rather than lockouts. The per-member cooldown is what
    actually stops PIN guessing: it does not depend on the source IP, which
    get_client_ip() warns is only advisory.

    Card numbers are counted separately from PINs, because they are a separate
    attack: walking a range finds which numbers are in use and returns the
    member's name for each, which would otherwise harvest the membership list at
    no cost and leave no trace. Both outcomes — a miss and a name — count against
    kiosk_card_probe_max_per_ip. Like the gate above it is IP-keyed and so no
    stronger than the header it trusts, and everything reaching these routes is
    inside the club's own address anyway: it makes a sweep slow and visible
    rather than instant and free. It does not close the path.
    """
    if not _kiosk_access_allowed():
        abort(404)
    data        = request.get_json(silent=True) or {}
    card_number = str(data.get("card_number", "")).strip()
    pin         = str(data.get("pin", "")).strip() if data.get("pin") is not None else None
    confirmed   = bool(data.get("confirmed"))

    if not card_number:
        return jsonify(ok=False, error="Card number required.")

    ip       = get_client_ip()
    cooldown = get_kiosk_pin_cooldown_minutes()
    cutoff   = datetime.now(timezone.utc) - timedelta(minutes=cooldown)

    # Per-IP gate first: it needs no member lookup, so somebody walking through
    # card numbers from one machine is stopped before any query runs.
    if ip and _kiosk_pin_failures_since(cutoff, ip=ip) >= get_kiosk_pin_max_failures_per_ip():
        current_app.logger.warning(
            f"Kiosk identify throttle: IP {ip} refused (per-IP failure limit reached)"
        )
        return jsonify(ok=False, error=KIOSK_COOLDOWN_MESSAGE.format(minutes=cooldown))

    # Second gate: how many card numbers this IP has tried, as opposed to how
    # many PINs it has got wrong.
    #
    # ⚠ Deliberately unconditional -- every identify request submits a card
    # number, so every one of them is a probe. An earlier version ran this only
    # when no PIN was supplied, which left a hole once unknown card numbers
    # stopped counting as PIN failures: an attacker sending a junk PIN with every
    # guess would have written rows that NEITHER gate counted. Numbers that do
    # exist answer "Incorrect PIN" and are caught by the gate above; numbers that
    # do not are caught here.
    if ip and _kiosk_card_probes_since(cutoff, ip) >= get_kiosk_card_probe_max_per_ip():
        current_app.logger.warning(
            f"Kiosk probe throttle: IP {ip} refused (per-IP card number limit reached)"
        )
        return jsonify(ok=False, error=KIOSK_BUSY_MESSAGE)

    member = Member.query.filter_by(card_number=card_number, active=True).first()
    if not member:
        _record_kiosk_attempt(None, ip, success=False)
        current_app.logger.warning(
            f"Kiosk identify failure: unknown or inactive card number from IP {ip}"
        )
        return jsonify(ok=False, error="Member not found with that number — please check and try again.")

    if pin is None:
        # Counted before the branch, so both no-PIN paths are treated alike: the
        # step-1 lookup and the no-PIN confirm. A request that DID supply a PIN
        # is not recorded here -- it is a PIN attempt and is counted as one.
        _record_kiosk_probe(ip)

    if pin is None and not confirmed:
        # Step 1: card lookup — return name and whether PIN is required; session not set yet
        return jsonify(ok=True, has_pin=bool(member.kiosk_pin_hash), member_name=member.name)

    if pin is not None:
        # Step 3: PIN verification — set session on success.
        # Per-member cooldown, checked only here: failures can only exist for a
        # member who has set a PIN, and a member without one must not be turned
        # away because somebody guessed at their card number.
        if _kiosk_pin_failures_since(cutoff, member_id=member.id) >= get_kiosk_pin_max_failures():
            current_app.logger.warning(
                f"Kiosk identify throttle: member {member.id} in cooldown, attempt from IP {ip}"
            )
            return jsonify(ok=False, error=KIOSK_COOLDOWN_MESSAGE.format(minutes=cooldown))
        if not member.check_kiosk_pin(pin):
            _record_kiosk_attempt(member.id, ip, success=False)
            current_app.logger.warning(
                f"Kiosk identify failure: wrong PIN for member {member.id} from IP {ip}"
            )
            return jsonify(ok=False, error="Incorrect PIN — try again.")
        # Success clears this member's recent failures, so somebody who mistyped
        # three times and then got it right is not left one slip from a cooldown.
        KioskPinAttempt.query.filter(
            KioskPinAttempt.member_id == member.id,
            KioskPinAttempt.success.is_(False),
        ).delete(synchronize_session=False)
        _record_kiosk_attempt(member.id, ip, success=True)
        # A member identifying is by definition not the steward — end any live
        # steward elevation so it cannot be inherited by whoever walks up (K1).
        clear_steward_elevation()
        session[SESSION_KIOSK_MEMBER_ID] = member.id
        session.modified = True
        return jsonify(ok=True, member_id=member.id)

    # Step 2: identity confirmed, no PIN — set session
    if member.kiosk_pin_hash:
        return jsonify(ok=False, error="PIN required.")
    _record_kiosk_attempt(member.id, ip, success=True)
    # A member identifying is by definition not the steward — end any live
    # steward elevation so it cannot be inherited by whoever walks up (K1).
    clear_steward_elevation()
    session[SESSION_KIOSK_MEMBER_ID] = member.id
    session.modified = True
    return jsonify(ok=True, member_id=member.id)


@bp.route("/kiosk/abandon", methods=["POST"])
def kiosk_abandon():
    if not _kiosk_access_allowed():
        abort(404)
    session.pop(SESSION_KIOSK_MEMBER_ID, None)
    # The person has left the kiosk — end any steward elevation too, so it can't
    # be inherited by the next person to walk up (K1). Covers both the explicit
    # abandon button and the inactivity auto-abandon that posts here.
    clear_steward_elevation()
    session.modified = True
    return jsonify(ok=True)
