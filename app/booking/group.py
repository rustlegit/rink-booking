"""Provisional group bookkeeping when a slot leaves the group.

One helper, called from every path that cancels a slot. A provisional group is a
member's set of alternative dates for one competition; cancelling one of them has
to answer two questions that no cancellation path used to ask:

  Is anything left?  If not the group is dissolved, and the member has to be told
  that they no longer hold a booking for that competition at all — which is the
  half of a late-finish decline they are most likely to miss.

  Does the deadline still make sense?  `expires_at` is two days before the
  earliest date in the group, so cancelling the earliest date leaves the survivors
  measured against a date nobody holds any more.
"""

from datetime import datetime, timedelta, timezone, time as dt_time


def group_after_slot_departure(slot):
    """Update the group a just-cancelled slot belonged to. Does not commit.

    Returns None if there is no open group to act on, ("continues", survivors)
    if live slots remain, or ("dissolved", []) if that was the last one.
    """
    from app.models import Slot

    group = slot.slot_group
    if group is None or group.status != "open":
        return None

    survivors = (
        Slot.query
        .filter(
            Slot.slot_group_id == group.id,
            Slot.id != slot.id,
            Slot.cancelled_at.is_(None),
            Slot.is_double_continuation == False,   # noqa: E712 — SQL, not Python
        )
        .order_by(Slot.date, Slot.session_time)
        .all()
    )

    if not survivors:
        group.status = "dissolved"
        return ("dissolved", [])

    _loosen_deadline(group, survivors)
    return ("continues", survivors)


def reminder_deadline(group, window_days):
    """The date a group's first reminder falls due, as a datetime at midnight UTC.

    Normally the stored expires_at. A group with none — a staff proxy booking,
    or one staff have put a hold on — has no deadline to read, so one is worked
    out the way it would have been set: for each live date,
    min(day booked + window_days, date - 2), and the earliest of those. Only the
    early-morning run with auto-cancel switched off asks for that, when such a
    group is reminded like any other. None if the group has no live date.
    """
    if group.expires_at is not None:
        return group.expires_at
    deadlines = [
        min(s.created_at.date() + timedelta(days=window_days), s.date - timedelta(days=2))
        for s in group.slots
        if s.cancelled_at is None and not s.is_double_continuation
    ]
    if not deadlines:
        return None
    return datetime.combine(min(deadlines), dt_time(0, 0, 0))


def _loosen_deadline(group, survivors):
    """Push expires_at out to two days before the earliest surviving date.

    LOOSENING ONLY, and anchored to the dates the member still holds rather than
    recomputed from today. A fresh confirmation window on every cancellation would
    be more than the policy intends and something the member could bring about
    themselves; a deadline fixed by the surviving dates cannot be worked that way,
    because buying time costs them an entry option.

    A staff proxy group (expires_at None) is exempt from expiry altogether and is
    left alone.
    """
    if group.expires_at is None:
        return

    stored = group.expires_at
    if stored.tzinfo is None:
        stored = stored.replace(tzinfo=timezone.utc)

    earliest = min(s.date for s in survivors)
    new_dl = datetime.combine(
        earliest - timedelta(days=2), dt_time(0, 0, 0), tzinfo=timezone.utc
    )

    if new_dl > stored:
        group.expires_at = new_dl
        # The member may have had their warnings against a deadline that has now
        # moved, possibly by weeks. Without clearing these they reach the new one
        # with no fresh warning at all.
        group.warnings_sent = None


def participants_losing_entry(slot, survivors):
    """Active partners and opponents of `slot` whom no surviving sibling still names.

    A declined slot takes its named players down with it, and no decline path told
    them anything (requirements §9.5 requires it). Where the group continues, most
    of them are named on a surviving date too and have lost nothing — so this
    filters those out rather than emailing everybody a cancellation that is not
    theirs. Somebody named only on the declined date is a real loss whether the
    group survives or not, which is why the test is per person and not per group.

    The booker is excluded: they get the decision email, not a participant one.
    """
    from sqlalchemy.orm import joinedload
    from app.models import SlotPartner
    from app.booking.routes import _active_opponent_members

    people = {}
    for sp in (SlotPartner.query
               .options(joinedload(SlotPartner.member))
               .filter(SlotPartner.slot_id == slot.id,
                       SlotPartner.withdrawn_at.is_(None))
               .all()):
        if sp.member:
            people[sp.member.id] = sp.member
    for om in _active_opponent_members(slot.id):
        people.setdefault(om.id, om)

    if slot.member_id:
        people.pop(slot.member_id, None)

    for sib in survivors or []:
        for sp in SlotPartner.query.filter(
                SlotPartner.slot_id == sib.id,
                SlotPartner.withdrawn_at.is_(None)).all():
            if sp.member_id:
                people.pop(sp.member_id, None)
        for om in _active_opponent_members(sib.id):
            people.pop(om.id, None)

    return list(people.values())
