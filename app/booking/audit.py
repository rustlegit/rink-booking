# app/booking/audit.py — helpers for writing to the booking_audit log.

import re
from datetime import datetime, timezone

# What format_slot_position writes: "Wed 16 Sep 2026, 2:00pm, Rink 3".
_OPENS_WITH_POSITION = re.compile(
    r"[A-Z][a-z]{2} \d{1,2} [A-Z][a-z]{2} \d{4}, \d{1,2}:\d{2}[ap]m, Rink \S+")


def format_slot_position(slot_date, session_time, rink_number):
    """Where a slot sits, in words: "Wed 16 Sep 2026, 2:00pm, Rink 3".

    One rendering, shared by the writer below and by the booking record that
    reads it back, so the two can never disagree — the record decides whether a
    position is already present by comparing the strings.
    """
    from app.main.routes import _format_session_time
    return "%s, %s, Rink %s" % (
        slot_date.strftime("%a %-d %b %Y"),
        _format_session_time(session_time),
        rink_number,
    )


def slot_position(slot_id):
    """The position of a slot that is still in the table, else None.

    The rink is fetched by its id rather than through slot.rink, which is the
    relationship and still holds the OLD rink until the session is flushed. A
    move assigns rink_id and writes its audit row before any flush, so reading
    the relationship there records the rink the booking has just left.
    """
    if slot_id is None:
        return None
    from app.models import db, Slot, Rink
    slot = db.session.get(Slot, slot_id)
    if slot is None or slot.rink_id is None:
        return None
    rink = db.session.get(Rink, slot.rink_id)
    if rink is None:
        return None
    return format_slot_position(slot.date, slot.session_time, rink.number)


def detail_with_position(detail, position):
    """Detail text opening with the slot's position, never repeating it.

    The position leads, so a reader scanning the Detail column down the page
    finds every entry's booking in the same place, whatever length of free text
    follows it.

    Entries written before positions were recorded carry none, and the booking
    record supplies one for as long as the slot itself survives. Entries written
    since carry their own and are returned untouched — which is what keeps a
    record readable after slot_retention_days has taken the slot away.

    An entry carries its own when it opens with ANY position, not just the one
    passed in. The record passes where the slot sits now, so after a move an
    earlier entry's position differs from it and was being shown with the new
    rink in front of the old one.
    """
    text = (detail or "").strip()
    if not position or text.startswith(position) or _OPENS_WITH_POSITION.match(text):
        return text
    return (position + " - " + text) if text else position


def write_audit(action, slot_id, actor_member_id, actor_role,
                subject_member_id=None, detail=None, timestamp=None):
    """Add a BookingAudit row to the current db session (does not commit).

    The slot's position opens the detail, written as the row is written, so the
    entry still says which slot it was about once the slot has been purged.
    Every action gets it: slot_id is not a foreign key and cannot be relied on
    to still resolve. For an action that MOVES a slot, the position recorded is
    where the slot now sits, and the caller's own detail says where it came from.
    """
    from app.models import db, BookingAudit
    detail = detail_with_position(detail, slot_position(slot_id))
    db.session.add(BookingAudit(
        timestamp=timestamp or datetime.now(timezone.utc),
        actor_member_id=actor_member_id,
        actor_role=actor_role,
        action=action,
        slot_id=slot_id,
        subject_member_id=subject_member_id,
        detail=detail,
    ))


def actor_info():
    """Return (actor_member_id, actor_role) for the current user.

    At the kiosk nobody is logged in: the member is identified by card and PIN
    and held in the session, so that is who acted. Without this every kiosk
    booking went into the Booking record as the admin's. A steward's PIN
    elevation at the kiosk is a staff identity — staff routes ask
    _staff_audit_actor() (booking/routes.py), which puts the steward first.
    """
    from flask import session
    from flask_login import current_user
    from app.models import Member, Steward
    from app.utils import SESSION_KIOSK_MEMBER_ID, SESSION_STEWARD_ID_ELEVATED
    user = current_user._get_current_object()
    if isinstance(user, Member):
        return user.id, "member"
    if isinstance(user, Steward):
        return user.member_id, "steward"
    if not user.is_authenticated:
        if session.get(SESSION_KIOSK_MEMBER_ID):
            return session[SESSION_KIOSK_MEMBER_ID], "member"
        ks = Steward.query.get(session.get(SESSION_STEWARD_ID_ELEVATED)) if session.get(SESSION_STEWARD_ID_ELEVATED) else None
        if ks:
            return ks.member_id, "steward"
    return None, "admin"
