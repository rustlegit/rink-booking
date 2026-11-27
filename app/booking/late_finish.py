"""Late finishes: a double session that starts in the last session of the day.

A late finish is booked like any other booking. The grid card carries an
hourglass so staff can see it.

The slot is stored with is_double_session False and late_finish_approval set; any
value there marks a late finish (the column name is historical).

The chief steward is emailed when an evening starts or stops finishing late, and
only when it is fewer than [late_finish] chief_steward_notice_days away. That is
decided here, by session events on every commit, not by the routes — so booking,
edit, cancel, staff move, batch upload, member deactivation and the daily jobs
are all covered without each one calling it.
"""

from flask import current_app, has_app_context
from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session

LATE_FINISH = "approved"

# session.info keys: {date: rinks running late at the start of the transaction},
# and the notices waiting for the commit to succeed.
_BEFORE = "late_finish_before"
_PENDING = "late_finish_pending"


def is_late_finish(value):
    """True when a slot's late_finish_approval marks it as running late."""
    return value is not None


def mark_batch_late_finishes(batch, sc_cache=None):
    """Set the late-finish state of every live slot in a batch. Does not commit.

    Run after apply_diff. A row asking for more sessions than the day has left
    gets no continuation (apply_diff stops at the last session); the upload route
    only lets that through when it overruns by exactly one, so such a row is a
    late finish. It is stored as the member path stores one: a single slot with
    is_double_session False and a late_finish_approval, keeping num_sessions as
    the file gave it so a re-upload of the same file reads as unchanged.

    A row that no longer overruns has its late finish cleared.

    Returns the slots that have just become late finishes.
    """
    from app.models import Slot
    from app.staff.batch_upload import _continuation_times

    sc_cache = {} if sc_cache is None else sc_cache
    newly_marked = []
    slots = Slot.query.filter(
        Slot.batch_id == batch.id,
        Slot.cancelled_at.is_(None),
        Slot.is_double_continuation == False,   # noqa: E712 — SQL, not Python
    ).all()
    for slot in slots:
        n = slot.num_sessions or 1
        overruns = n > 1 and len(_continuation_times(slot.date, slot.session_time, n, sc_cache)) < n - 1
        if not overruns:
            if slot.late_finish_approval is not None:
                slot.late_finish_approval = None
            continue
        # A row of 3+ sessions that overruns by one still has a live
        # continuation for the sessions that fit; it stays a double.
        slot.is_double_session = Slot.query.filter(
            Slot.primary_slot_id == slot.id, Slot.cancelled_at.is_(None)
        ).first() is not None
        if is_late_finish(slot.late_finish_approval):
            continue
        slot.late_finish_approval = LATE_FINISH
        newly_marked.append(slot)
    return newly_marked


def _late_state(session, day):
    """(rinks running late, their session time) on one date, as the database holds it."""
    from app.models import Slot
    with session.no_autoflush:
        return session.execute(
            select(func.count(Slot.id), func.max(Slot.session_time)).where(
                Slot.date == day,
                Slot.late_finish_approval.is_not(None),
                Slot.status != "cancelled",
            )
        ).one()


def _before_flush(session, flush_context, instances):
    """Record each touched date's late-finish count before this flush writes.

    A date is recorded the first time a late finish on it is touched in the
    transaction. No earlier flush changed a late finish on that date, so the
    count is the one the transaction started with.
    """
    if not has_app_context():
        return
    from app.models import Slot
    before = session.info.setdefault(_BEFORE, {})
    with session.no_autoflush:
        slots = [o for o in list(session.new) + list(session.dirty) + list(session.deleted)
                 if isinstance(o, Slot)]
        if not slots:
            return
        # Where each existing slot sits in the database now. Attribute history can't
        # say: a slot changed after a commit has no old values loaded.
        ids = [inspect(o).identity[0] for o in slots if inspect(o).identity is not None]
        stored = {}
        for i in range(0, len(ids), 500):
            for sid, day, lf in session.execute(
                    select(Slot.id, Slot.date, Slot.late_finish_approval)
                    .where(Slot.id.in_(ids[i:i + 500]))):
                stored[sid] = (day, lf)
        days = set()
        for obj in slots:
            if obj.late_finish_approval is not None:
                days.add(obj.date)
            identity = inspect(obj).identity
            old_day, old_lf = stored.get(identity[0], (None, None)) if identity else (None, None)
            if old_lf is not None:
                days.add(old_day)
        for day in days:
            if day is not None and day not in before:
                before[day] = _late_state(session, day)


def _before_commit(session):
    """Compare each recorded date with its count now; queue a notice for each change."""
    # This event fires before the commit's own flush, so flush here: the changes
    # not yet written are recorded by before_flush and counted below.
    session.flush()
    before = session.info.pop(_BEFORE, {})
    if not before:
        return
    notice_days = current_app.config["APP_CONFIG"]["SETTINGS"]["late_finish"]["chief_steward_notice_days"]
    from app.utils import get_today
    today = get_today()
    pending = session.info.setdefault(_PENDING, [])
    for day, (rinks_before, st_before) in sorted(before.items()):
        if not 0 <= (day - today).days < notice_days:
            continue
        rinks_after, st_after = _late_state(session, day)
        if bool(rinks_before) != bool(rinks_after):
            pending.append((day, st_after or st_before, rinks_after, notice_days))


def _after_commit(session):
    for day, session_time, rinks, notice_days in session.info.pop(_PENDING, []):
        try:
            from app.email import send_late_finish_evening_notice
            current_app.logger.info(
                f"Late finish notice: {day} {session_time} now {rinks} rink(s) late")
            send_late_finish_evening_notice(day, session_time, rinks, notice_days)
        except Exception:
            current_app.logger.exception(f"Late finish notice for {day} failed")


def _after_rollback(session):
    session.info.pop(_BEFORE, None)
    session.info.pop(_PENDING, None)


def register_late_finish_notices():
    """Attach the chief steward's late-finish notices to every session. Idempotent."""
    for name, fn in (("before_flush", _before_flush), ("before_commit", _before_commit),
                     ("after_commit", _after_commit), ("after_rollback", _after_rollback)):
        if not event.contains(Session, name, fn):
            event.listen(Session, name, fn)
