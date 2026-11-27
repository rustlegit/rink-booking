# app/pool.py — shared pool-event helpers.
#
# A pool event (Ladder, Mixed Drive, Friendly Match) is ONE entity spread across
# one or more rink slots that share (batch_id, booking_type_key, date,
# session_time). Two facts follow from that and every helper here encodes them:
#
#   1. Participants all live on the ANCHOR slot — the lowest-id non-auto slot of
#      the event (falling back to the lowest-id slot if, exceptionally, every
#      surviving slot is auto-allocated). A pool rink's own slot record therefore
#      usually carries no partners; only the anchor does.
#   2. The rink set is ELASTIC. The system grows it (auto-allocated slots) as
#      members join and shrinks it as they leave; those auto rinks are not part of
#      the uploaded batch record.
#
# These helpers are the single implementation shared by the staff cancel routes,
# the member pool join/leave routes, and the batch upload pipeline, so all three
# agree on what a pool event is and how its capacity works.

from app import hours
from app.models import Slot, SlotPartner


def pool_slots(batch_id, bt_key, slot_date, session_time):
    """All active (non-cancelled, non-continuation) slots of one pool event,
    ordered by id."""
    return (
        Slot.query
        .filter_by(batch_id=batch_id, booking_type_key=bt_key,
                   date=slot_date, session_time=session_time)
        .filter(Slot.cancelled_at.is_(None),
                Slot.is_double_continuation == False)
        .order_by(Slot.id)
        .all()
    )


def pool_anchor(slots):
    """The slot the participants hang off: lowest-id non-auto slot, falling back
    to lowest-id overall. Returns None for an empty list."""
    if not slots:
        return None
    non_auto = [s for s in slots if not s.auto_allocated]
    return min(non_auto, key=lambda s: s.id) if non_auto else min(slots, key=lambda s: s.id)


def pool_member_count(slots):
    """Return (active participant count, anchor slot) for a pool given its slots."""
    anchor = pool_anchor(slots)
    if anchor is None:
        return 0, None
    count = SlotPartner.query.filter(
        SlotPartner.slot_id == anchor.id,
        SlotPartner.withdrawn_at.is_(None),
    ).count()
    return count, anchor


def pool_reassign_anchor(slots, cancelled_ids, anchor):
    """If the anchor (which holds the participants) is among cancelled_ids, move
    its active participants to the lowest-id surviving slot so they are not
    orphaned. Does not commit. Returns the slot the participants now sit on
    (the new anchor, or the unchanged anchor if no move was needed)."""
    if anchor and anchor.id in cancelled_ids:
        survivors = [s for s in slots if s.id not in cancelled_ids]
        if survivors:
            # Move to the slot pool_anchor() will resolve to (lowest-id non-auto,
            # else lowest-id), not merely the lowest-id survivor — otherwise a
            # reshape that adds high-id non-auto rinks could leave participants on
            # an auto slot while pool_anchor points at a different one.
            new_anchor = pool_anchor(survivors)
            SlotPartner.query.filter(
                SlotPartner.slot_id == anchor.id,
                SlotPartner.withdrawn_at.is_(None),
            ).update({SlotPartner.slot_id: new_anchor.id}, synchronize_session=False)
            # A held booking email is keyed on the anchor (app/digest.py), so a
            # waiting one moves with the players; left behind, it would describe
            # the cancelled rink.
            from app.models import BookingNotice
            for n in BookingNotice.query.filter_by(slot_id=anchor.id, booker_id=0).all():
                if not BookingNotice.query.filter_by(recipient_id=n.recipient_id, booker_id=0,
                                                     category="", fmt="",
                                                     slot_id=new_anchor.id).first():
                    n.slot_id = new_anchor.id
            return new_anchor
    return anchor


def pool_auto_deallocate(anchor, slots, max_players, now):
    """Cancel the most recently auto-allocated rink if the pool would still fit in
    one fewer rink. May run repeatedly (call in a loop). Returns True if a slot was
    cancelled (not yet committed)."""
    allocated_count = len(slots)
    if allocated_count <= 1:
        return False
    count = SlotPartner.query.filter(
        SlotPartner.slot_id == anchor.id,
        SlotPartner.withdrawn_at.is_(None),
    ).count()
    if count > (allocated_count - 1) * max_players:
        return False
    # A ladder's first and second hour are firm choices and each holds half the
    # places, so a rink is only surplus if both hours still fit without it.
    if anchor.booking_type_hour_choice == hours.FIRST_SECOND:
        if max(hours.hour_counts(anchor.id)) > hours.per_hour_places(allocated_count - 1, max_players):
            return False
    auto_slots = sorted(
        [s for s in slots if s.auto_allocated],
        key=lambda s: s.id, reverse=True,
    )
    if not auto_slots:
        return False
    to_cancel = auto_slots[0]
    to_cancel.cancelled_at = now
    to_cancel.status = "cancelled"
    return True
