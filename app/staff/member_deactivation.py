# app/staff/member_deactivation.py — member deactivation orchestration.
#
# Unlike member_sync.py (which is deliberately framework-free for testability),
# this module is route-level logic: it touches the database, pool helpers, and
# email senders. It is responsible for the destructive side of a membership
# sync — cancelling a deactivated member's future bookings, withdrawing their
# partner/pool/rollup participation, removing opponent entries, scrubbing their
# personal data, and notifying affected co-participants.
#
# Three public entry points:
#   gather_member_slots(member, today)  — read-only; full detail of every future
#                                          slot the member touches, in any
#                                          capacity. Used for the pre-commit
#                                          review list and the download record.
#   deactivate_member(member, reason, now, email_jobs)
#                                        — mutate the DB and queue notification
#                                          emails (caller commits, then runs the
#                                          queued jobs). Returns a consequences
#                                          dict for the confirmation summary.
#   build_report_html(report, generated_at)
#                                        — render the downloadable HTML record.
#   report_dir(app)                      — where those records are kept.

import os
from datetime import datetime
from html import escape


# ---------------------------------------------------------------------------
# Where the downloadable records live
# ---------------------------------------------------------------------------

REPORT_DIRNAME = os.path.join("db", "deactivation-reports")


def report_dir(app):
    """Directory holding the downloadable deactivation records.

    A real directory beside the database rather than the system temp directory.
    The record is the only account of bookings that have just been cancelled, so
    it has to survive a restart, be readable by whichever worker serves the
    download, and be deletable on a timer by a job that can only ever see this
    one folder. Gitignored, because it holds members' names and their bookings
    and being committed is the only route off this machine (see the nightly code
    archive).
    """
    return os.path.join(os.path.dirname(app.root_path), REPORT_DIRNAME)


# ---------------------------------------------------------------------------
# Read-only gathering of a member's future slots (all capacities)
# ---------------------------------------------------------------------------

def _session_label(session_time):
    """Mirror app.main.routes._format_session_time without importing the blueprint."""
    h, m = divmod(session_time, 100)
    period = "am" if h < 12 else "pm"
    if h > 12:
        h -= 12
    if h == 0:
        h = 12
    return f"{h}:{m:02d}{period}"


def _partner_names(slot):
    names = []
    for p in slot.partners:
        if p.withdrawn_at:
            continue
        if p.partner_type == "visitor":
            names.append(p.visitor_label or "Visitor")
        elif p.member:
            names.append(p.member.name or f"(member {p.member_id})")
    return names


def _opponent_names(slot):
    return [
        (o.member.name if o.member else "") or f"(member {o.member_id})"
        for o in slot.opponents
        if not o.removed_at
    ]


def _fmt_slot_line(date_iso, session_label, rink_number, is_double, is_provisional):
    """Compose a single-line slot descriptor, e.g.
    '2026-06-03 9:30am Rink 4 (double, provisional)'."""
    flags = []
    if is_double:
        flags.append("double")
    if is_provisional:
        flags.append("provisional")
    suffix = f" ({', '.join(flags)})" if flags else ""
    return f"{date_iso} {session_label} Rink {rink_number}{suffix}"


def _slot_detail(slot, role):
    """Build a JSON-serialisable, display-ready detail dict for one slot.

    Compact layout agreed with the club:
      slot_line          — '2026-06-03 9:30am Rink 4 (double, provisional)'
      booking_line       — 'Competition - National Mens O60 Pairs' / 'Roll-up' / …
      status_line        — 'provisional, late finish' / 'confirmed'
      booker             — booker name (blank for ownerless pool events)
      other_players      — named partners / joined players (excludes the booker)
      opponents          — competition only
      provisional_others — sibling slots in the provisional group, one line each
    """
    is_prov = slot.status == "provisional"

    slot_line = _fmt_slot_line(
        slot.date.isoformat(), _session_label(slot.session_time),
        slot.rink.number if slot.rink else "",
        bool(slot.is_double_session), is_prov,
    )

    if slot.booking_type_key == "competition":
        booking_line = "Competition - " + " ".join(
            x for x in (slot.competition_category, slot.competition_format) if x
        ).strip()
        booking_line = booking_line.rstrip(" -").strip() or "Competition"
        if slot.competition_details:
            booking_line += f" — {slot.competition_details}"
    else:
        booking_line = slot.booking_type_display_name
        note = slot.booking_note or " ".join(x for x in (slot.line1, slot.line2, slot.line3) if x)
        if note:
            booking_line += f" — {note}"

    status_parts = []
    if is_prov:
        status_parts.append("provisional")
    from app.booking.late_finish import is_late_finish
    if is_late_finish(slot.late_finish_approval):
        status_parts.append("late finish")
    status_line = ", ".join(status_parts) if status_parts else "confirmed"

    provisional_others = []
    if slot.slot_group_id and slot.slot_group:
        for s in slot.slot_group.slots:
            if s.id == slot.id or s.cancelled_at is not None or s.is_double_continuation:
                continue
            provisional_others.append(_fmt_slot_line(
                s.date.isoformat(), _session_label(s.session_time),
                s.rink.number if s.rink else "",
                bool(s.is_double_session), s.status == "provisional",
            ))

    return {
        "role":               role,
        "slot_line":          slot_line,
        "booking_line":       booking_line,
        "status_line":        status_line,
        "booker":             slot.member.name if slot.member else "",
        "other_players":      _partner_names(slot),
        "opponents":          _opponent_names(slot) if slot.booking_type_key == "competition" else [],
        "provisional_others": provisional_others,
    }


def gather_member_slots(member, today):
    """Return a list of slot-detail dicts for every future slot the member is in.

    Capacities, in priority order (a slot appears once, at its highest role):
    booker > player/pool > opponent. Future means date >= today. Continuation
    records are excluded (their detail lives on the primary slot).
    """
    from sqlalchemy.orm import joinedload
    from app.models import db, Slot, SlotPartner, SlotOpponent

    opts = [
        joinedload(Slot.rink),
        joinedload(Slot.member),
        joinedload(Slot.batch),
        joinedload(Slot.slot_group),
        joinedload(Slot.partners).joinedload(SlotPartner.member),
        joinedload(Slot.opponents).joinedload(SlotOpponent.member),
    ]
    base = [
        Slot.is_double_continuation == False,
        Slot.cancelled_at.is_(None),
        Slot.date >= today,
    ]

    booker_slots = Slot.query.options(*opts).filter(Slot.member_id == member.id, *base).all()

    player_sids = db.session.query(SlotPartner.slot_id).filter(
        SlotPartner.member_id == member.id,
        SlotPartner.withdrawn_at.is_(None),
    ).scalar_subquery()
    player_slots = Slot.query.options(*opts).filter(Slot.id.in_(player_sids), *base).all()

    opp_sids = db.session.query(SlotOpponent.slot_id).filter(
        SlotOpponent.member_id == member.id,
        SlotOpponent.removed_at.is_(None),
    ).scalar_subquery()
    opp_slots = Slot.query.options(*opts).filter(Slot.id.in_(opp_sids), *base).all()

    by_id = {}
    for s in opp_slots:
        by_id[s.id] = (s, "opponent")
    for s in player_slots:
        # Pool participation and named-partner both surface here; label per type.
        if s.id not in by_id or by_id[s.id][1] == "opponent":
            role = "pool" if _is_pool_slot(s) else "player"
            by_id[s.id] = (s, role)
    for s in booker_slots:
        by_id[s.id] = (s, "booker")

    merged = sorted(by_id.values(), key=lambda x: (x[0].date, x[0].session_time, x[0].rink_id))
    return [_slot_detail(s, role) for s, role in merged if not _past(s)]


def _is_pool_slot(slot):
    from flask import current_app
    bt = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
    return bool(bt.get("pool_booking"))


# ---------------------------------------------------------------------------
# Destructive deactivation
# ---------------------------------------------------------------------------

def deactivate_member(member, reason, now, email_jobs, email_member=True):
    """Remove a member's active participation and scrub their personal data.

    reason     — 'cancelled', 'deceased', or 'cannot_book'. Controls emails:
                 co-participants are always notified; the member receives an
                 advisory unless deceased or they never used the system.
    now        — UTC timestamp to stamp cancellations with.
    email_member — False sends the member no advisory (a move to PENDING).
    email_jobs — list the function appends zero-arg callables to. The caller
                 commits the transaction first, then runs the jobs. Each closure
                 captures any name strings it needs at append time, so it remains
                 correct after the member's identity is scrubbed below.

    Does not commit. Returns a consequences dict for the confirmation summary.
    """
    from flask import current_app
    from app.models import db, Slot, SlotPartner, SlotOpponent
    from app.booking.routes import _pool_get_slots, _pool_auto_deallocate
    from app.pool import pool_anchor
    from app.booking.audit import write_audit, actor_info
    from app.email import (
        send_slot_cancelled_to_participant,
        send_partner_removed_to_booker,
        send_partner_left_to_booker,
        send_account_deactivated,
    )

    admin_email = current_app.config["APP_CONFIG"].get("EMAIL_FROM")
    actor_id, actor_role = actor_info()
    audit_detail = f"Member deactivated ({reason})"
    member_name = member.name
    member_email = member.email

    cons = {
        "name":              member_name,
        "reason":            reason,
        "slots_cancelled":   0,
        "partners_removed":  0,
        "opponents_removed": 0,
        "pools_left":        0,
        "notes":             [],
    }

    # --- 1. Booker slots → cancel (future only), notify co-participants ---
    booker_slots = Slot.query.filter(
        Slot.member_id == member.id,
        Slot.is_double_continuation == False,
        Slot.cancelled_at.is_(None),
        Slot.date >= _today(),
    ).all()
    # By session, as the member paths judge it: a game already played today
    # (or about to start) is left as it is.
    booker_slots = [s for s in booker_slots if not _past(s)]

    for slot in booker_slots:
        slot.cancelled_at = now
        slot.status = "cancelled"
        for cont in Slot.query.filter_by(primary_slot_id=slot.id).filter(
            Slot.cancelled_at.is_(None)
        ).all():
            cont.cancelled_at = now
            cont.status = "cancelled"
        write_audit("cancel", slot.id, actor_id, actor_role,
                    subject_member_id=member.id,
                    detail=f"{audit_detail} — booking cancelled")
        cons["slots_cancelled"] += 1

        # Notify other named participants / opponents (members only) of the cancellation.
        for p in slot.partners:
            if p.withdrawn_at is None and p.partner_type == "member" and p.member \
                    and p.member.active and p.member.email:
                email_jobs.append(
                    (lambda cp=p.member, sl=slot:
                     send_slot_cancelled_to_participant(cp, sl, "Admin", "Admin", admin_email))
                )
        for o in slot.opponents:
            if o.removed_at is None and o.member and o.member.active and o.member.email:
                email_jobs.append(
                    (lambda cp=o.member, sl=slot:
                     send_slot_cancelled_to_participant(cp, sl, "Admin", "Admin", admin_email))
                )

    # --- 2. Partner / pool participation → withdraw ---
    partner_recs = SlotPartner.query.filter(
        SlotPartner.member_id == member.id,
        SlotPartner.withdrawn_at.is_(None),
    ).all()

    pools_to_rebalance = {}  # anchor_slot_id -> anchor slot

    for pr in partner_recs:
        slot = Slot.query.get(pr.slot_id)
        if slot is None or _past(slot):
            continue
        pr.withdrawn_at = now
        # A booking already cancelled (step 1 above, or earlier) is withdrawn
        # from too, so a later reinstate cannot bring a former member back onto
        # it; there is nobody to tell and nothing to rebalance.
        if slot.cancelled_at is not None:
            continue
        write_audit("leave", slot.id, actor_id, actor_role,
                    subject_member_id=member.id,
                    detail=f"{audit_detail} — removed from booking")

        if _is_pool_slot(slot):
            cons["pools_left"] += 1
            pools_to_rebalance[slot.id] = slot
        elif slot.booking_type_key == "rollup":
            cons["partners_removed"] += 1
            if slot.member and slot.member.active and slot.member.email:
                email_jobs.append(
                    (lambda bk=slot.member, ln=member_name, sl=slot:
                     send_partner_left_to_booker(bk, _Named(ln), sl))
                )
            cons["notes"].append(
                f"Roll-up on {slot.date.isoformat()} {_session_label(slot.session_time)} "
                f"may now have spaces."
            )
        else:
            # Competition / reserved named partner.
            cons["partners_removed"] += 1
            incomplete = slot.booking_type_key == "competition"
            if slot.member and slot.member.active and slot.member.email:
                email_jobs.append(
                    (lambda bk=slot.member, ln=member_name, sl=slot, inc=incomplete:
                     send_partner_removed_to_booker(bk, ln, sl, incomplete=inc))
                )
            if incomplete:
                cons["notes"].append(
                    f"Competition booking on {slot.date.isoformat()} "
                    f"{_session_label(slot.session_time)} is now incomplete."
                )

    db.session.flush()

    # Pool rebalance: deallocate spare rinks now the member has left.
    for anchor in pools_to_rebalance.values():
        bt = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(anchor.booking_type_key, {})
        max_players = bt.get("max_players", 4)
        pool_slots = _pool_get_slots(anchor.batch_id, anchor.booking_type_key,
                                     anchor.date, anchor.session_time)
        # The players hang off the event's anchor, which is not always the
        # lowest id (a re-upload can leave an auto rink below it).
        live_anchor = pool_anchor(pool_slots) or anchor
        current_pool = list(pool_slots)
        freed = 0
        while _pool_auto_deallocate(live_anchor, current_pool, max_players, now):
            db.session.flush()
            current_pool = [s for s in current_pool if not s.cancelled_at]
            freed += 1
        # Audit each rink the rebalance released (a cancelled slot).
        for s in pool_slots:
            if s.cancelled_at == now:
                write_audit("cancel", s.id, actor_id, actor_role,
                            subject_member_id=member.id,
                            detail=f"{audit_detail} — pool rink released")
        if freed:
            cons["notes"].append(
                f"Pool event on {anchor.date.isoformat()} {_session_label(anchor.session_time)}: "
                f"{freed} rink{'s' if freed != 1 else ''} released."
            )

    # --- 3. Opponent entries → remove (all competition slots) ---
    # Opponent names are supplementary information, so removing the deactivated
    # member from other members' competition slots is not logged. (Opponents on
    # THIS member's own cancelled bookings are emailed in step 1 above.)
    opp_recs = SlotOpponent.query.filter_by(member_id=member.id, removed_at=None).all()
    for o in opp_recs:
        o.removed_at = now
        cons["opponents_removed"] += 1

    # --- 4. Member advisory email (not for deceased) — queue before scrub ---
    # Only to a member who has used the booking system: one who activated their
    # account, or who has ever booked or been named in a booking (a member can
    # book at the kiosk on a card number alone, without ever activating). A
    # member who has done neither has no account they know of.
    has_used = bool(
        member.first_login_complete
        or member.password_hash
        or Slot.query.filter_by(member_id=member.id).first()
        or SlotPartner.query.filter_by(member_id=member.id).first()
    )
    if reason != "deceased" and email_member and member_email and has_used:
        email_jobs.append(
            (lambda nm=member_name, em=member_email, r=reason:
             send_account_deactivated(nm, em, r))
        )

    # --- 5. Scrub personal data (historical slots reference member_id only) ---
    member.active = False
    member.deactivation_reason = "deceased" if reason == "deceased" else "cancelled"
    member.name = None
    member.email = None
    member.card_number = ""
    member.password_hash = None
    member.kiosk_pin_hash = None
    member.auth_token_hash = None
    member.auth_token_expires_at = None

    return cons


class _Named:
    """Tiny stand-in exposing .name and .email for email senders that read a
    member-like object, used when the real member's name has been captured as a
    string before scrubbing."""
    def __init__(self, name):
        self.name = name
        self.email = None


def _today():
    from app.utils import get_today
    return get_today()


def _past(slot):
    from app.booking.routes import _is_past_session
    return _is_past_session(slot.date, slot.session_time)


# ---------------------------------------------------------------------------
# Downloadable HTML record
# ---------------------------------------------------------------------------

def build_report_html(report, generated_at):
    """Render the downloadable record of all deactivated members' future bookings.

    report — list of {"name", "reason", "slots": [detail dicts]} (slots gathered
             before deactivation). generated_at — local datetime for the header.
    """
    e = escape
    if isinstance(generated_at, datetime):
        ts = generated_at.strftime("%d %b %Y at %H:%M")
    else:
        ts = str(generated_at)

    def row(label, value):
        return f"<tr><th>{e(label)}</th><td>{e(str(value))}</td></tr>"

    parts = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
        "<title>Member deactivation record</title>",
        "<style>",
        "body{font-family:Arial,Helvetica,sans-serif;color:#222;margin:24px;font-size:14px;}",
        "h1{font-size:20px;} h2{font-size:16px;margin:24px 0 6px;border-bottom:2px solid #888;padding-bottom:3px;}",
        ".meta{color:#666;font-size:12px;margin-bottom:18px;}",
        ".reason{color:#a00;font-weight:bold;}",
        ".slot-box{border:2px solid #333;border-radius:6px;max-width:680px;margin:6px 0 12px;overflow:hidden;}",
        "table{border-collapse:collapse;width:100%;margin:0;}",
        "th,td{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:top;font-size:13px;}",
        "th{background:#f2f2f2;width:140px;white-space:nowrap;}",
        ".cancelled{color:#c00;font-weight:700;}",
        ".none{color:#777;font-style:italic;}",
        "@media print{body{margin:6mm;}}",
        "</style></head><body>",
        "<h1>Member deactivation record</h1>",
        f"<p class='meta'>Generated {e(ts)}. "
        "This is the only record from which these bookings can be manually recreated "
        "if the deactivation was made in error. Save or print it now.</p>",
    ]

    if not report:
        parts.append("<p class='none'>No members were deactivated.</p>")

    for entry in report:
        name = entry.get("name") or "(name unavailable)"
        card = entry.get("card_number")
        reason = entry.get("reason", "")
        slots = entry.get("slots", [])
        card_part = f" ({e(str(card))})" if card else ""
        parts.append(f"<h2>{e(name)}{card_part} <span class='reason'>— {e(reason)}</span></h2>")
        if not slots:
            parts.append("<p class='none'>No future bookings.</p>")
            continue
        for s in slots:
            # Thick outer border groups each slot's rows; SLOT CANCELLED marks the
            # booker slots (the ones that were cancelled and may need recreating).
            parts.append("<div class='slot-box'><table>")
            slot_val = e(s.get("slot_line", ""))
            if s.get("role") == "booker":
                slot_val += " <span class='cancelled'>— SLOT CANCELLED</span>"
            parts.append(f"<tr><th>Slot</th><td>{slot_val}</td></tr>")
            parts.append(row("Booking", s.get("booking_line", "")))
            parts.append(row("Status", s.get("status_line", "")))
            if s.get("booker"):
                parts.append(row("Booker", s["booker"]))
            if s.get("other_players"):
                parts.append(row("Other players", ", ".join(s["other_players"])))
            if s.get("opponents"):
                parts.append(row("Opponents", ", ".join(s["opponents"])))
            if s.get("provisional_others"):
                parts.append(row("Provisional others", "; ".join(s["provisional_others"])))
            parts.append("</table></div>")

    parts.append("</body></html>")
    return "".join(parts)
