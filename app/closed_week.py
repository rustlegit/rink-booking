"""The closed-week map: which sessions the club is normally shut for.

ONE resolver, used by every reader — the grid, the daily sheet, the snapshot PDF,
the slot filters and the booking guards — for the reason resolve_booking_horizon()
exists: if the grid derives closures one way and the server another, the grid
offers a cell the server refuses, or a steward prints a sheet reading CLOSED for a
Sunday afternoon with roll-ups booked on it.

The closures are DERIVED and never materialised as slots. A cell is shut when:

    the map in force on that date closes (weekday, session_time)
    AND no exception row opens that date and session
    AND no live slot occupies the cell        <- the caller's part, per rink

The last test is the caller's because it is per rink and the first two are per
session: a map closes all eight rinks of a session, and a real slot on one of them
(a Friendly Match, a league fixture, a batch Mixed Drive) beats the map on that
rink alone.
"""

from datetime import date, timedelta

from app.models import ClosedWeekMap, ClosedWeekCell, ClosedWeekException, Rink, SessionConfig, Slot, db


def map_in_force(for_date: date) -> ClosedWeekMap | None:
    """The map governing a date — the latest one starting on or before it.

    None before the first map begins, which is also the state the system launches
    in: no map, no derived closures, nothing changes.
    """
    return (
        ClosedWeekMap.query
        .filter(ClosedWeekMap.effective_from_date <= for_date)
        .order_by(ClosedWeekMap.effective_from_date.desc())
        .first()
    )


def closed_sessions_for_date(for_date: date) -> set[int]:
    """Session times normally shut on a date, exceptions already taken out.

    Empty set when no map is in force. Says nothing about slots: a session in
    this set can still hold real bookings on some or all of its rinks.
    """
    cw_map = map_in_force(for_date)
    if cw_map is None:
        return set()

    closed = {
        st for (st,) in
        db.session.query(ClosedWeekCell.session_time)
        .filter(
            ClosedWeekCell.map_id == cw_map.id,
            ClosedWeekCell.weekday == for_date.weekday(),
        )
        .all()
    }
    if not closed:
        return closed

    # Exceptions are consumed HERE, never at a call site — that is the whole
    # point of one resolver.
    opened = {
        st for (st,) in
        db.session.query(ClosedWeekException.session_time)
        .filter(ClosedWeekException.date == for_date)
        .all()
    }
    return closed - opened


def opened_sessions_for_date(for_date: date) -> set[int]:
    """Session times with an exception row on a date.

    Not the same question as closed_sessions_for_date: this reports the exception
    ROWS, whether or not the map in force still closes those sessions. The grid
    needs it that way round so staff see "Return to normally closed" wherever an
    exception exists — including one left stranded by a later map, which does
    nothing today but would come back to life under a map that shuts that session
    again. Resolution itself still goes through closed_sessions_for_date.
    """
    return {
        st for (st,) in
        db.session.query(ClosedWeekException.session_time)
        .filter(ClosedWeekException.date == for_date)
        .all()
    }


def closed_sessions_for_range(start: date, end: date) -> dict[date, set[int]]:
    """closed_sessions_for_date for every date from start to end inclusive, in
    a fixed number of queries — for the snapshot PDF's fortnight, the slot
    filters' date ranges and the booking guard's before/after comparison.

    Dates with nothing shut are present with an empty set, so a caller can use
    result[d] without a default and know the range was covered.
    """
    if end < start:
        return {}

    # Every map from the one in force at the start of the range onwards: a range
    # can span a season change, so the timeline has to be walked, not sampled.
    first = map_in_force(start)
    maps_q = ClosedWeekMap.query.filter(ClosedWeekMap.effective_from_date <= end)
    if first is not None:
        maps_q = maps_q.filter(ClosedWeekMap.effective_from_date >= first.effective_from_date)
    maps = maps_q.order_by(ClosedWeekMap.effective_from_date).all()

    cells_by_map: dict[int, dict[int, set[int]]] = {}
    if maps:
        map_ids = [m.id for m in maps]
        for map_id, weekday, st in (
            db.session.query(ClosedWeekCell.map_id, ClosedWeekCell.weekday, ClosedWeekCell.session_time)
            .filter(ClosedWeekCell.map_id.in_(map_ids))
            .all()
        ):
            cells_by_map.setdefault(map_id, {}).setdefault(weekday, set()).add(st)

    exceptions: dict[date, set[int]] = {}
    for ex_date, st in (
        db.session.query(ClosedWeekException.date, ClosedWeekException.session_time)
        .filter(ClosedWeekException.date >= start, ClosedWeekException.date <= end)
        .all()
    ):
        exceptions.setdefault(ex_date, set()).add(st)

    result: dict[date, set[int]] = {}
    idx = -1   # index of the map in force; -1 until the first one starts
    for offset in range((end - start).days + 1):
        d = date.fromordinal(start.toordinal() + offset)
        while idx + 1 < len(maps) and maps[idx + 1].effective_from_date <= d:
            idx += 1
        if idx < 0:
            result[d] = set()
            continue
        closed = cells_by_map.get(maps[idx].id, {}).get(d.weekday(), set())
        result[d] = closed - exceptions.get(d, set()) if closed else set()
    return result


def is_session_closed(for_date: date, session_time: int) -> bool:
    """Whether a whole session is normally shut on a date — the form the booking
    guards want. Staff exemption is the caller's concern, as with the horizon.
    """
    return session_time in closed_sessions_for_date(for_date)


# ── The booking window ───────────────────────────────────────────────────────
#
# A booking horizon counts only days on which the club is OPEN. This is the
# club's practice from the paper system: with the club shut for a maintenance
# week, the sheets that went on the wall were the ones for the week AFTER, not
# sheets for days nobody could book. So on Tue 1 Sep, with 7-13 Sep shut, the
# last roll-up day is Tue 15 Sep and not Tue 8 Sep.
#
# COMPLETELY closed is the test: every session in force on that date. A winter
# Saturday shut from 4pm is a normal day and uses up a day of the horizon like
# any other — only a day with nothing bookable on it at all is skipped.
#
# Two mechanisms shut a session and NEITHER can see the other, so both are
# tested here. A map closure is derived, so there are no slot rows at all for a
# mapped-closed session and a query over slots finds nothing on a shutdown week.
# A closed batch, or a steward blocking every rink, is the other way round: real
# slots, invisible to the map. The club uses maps today and the slot test finds
# nothing; it is here so that an admin who one day uploads a shutdown as a batch
# still gets the window extended, because a window that quietly fails to extend
# is not something anybody would notice until members complained.

# The furthest closures may push the window out. The last map on the timeline
# runs forever, so a map that shuts every session with nothing after it would
# walk to the end of time; this bounds the walk. Reaching the cap is benign: the
# days beyond it are closed anyway, so the mapped-closed guard refuses them.
MAX_CLOSED_SKIP_DAYS = 31


def session_times_for_range(start: date, end: date) -> dict[date, list[int]]:
    """Session start times in force on each date from start to end inclusive.

    The SessionConfig timeline walked the way map_in_force() walks the map
    timeline — the latest record starting on or before the date. It answers the
    same question as _get_session_times() in app/main/routes.py and must agree
    with it; it exists because asking that function 74 times is 74 queries.
    """
    rows = (
        SessionConfig.query
        .filter(SessionConfig.effective_from_date <= end)
        .order_by(SessionConfig.effective_from_date)
        .all()
    )
    parsed = [[int(t.strip()) for t in r.session_times.split(",")] for r in rows]

    result: dict[date, list[int]] = {}
    idx = -1   # index of the record in force; -1 before the first one starts
    for offset in range((end - start).days + 1):
        d = date.fromordinal(start.toordinal() + offset)
        while idx + 1 < len(rows) and rows[idx + 1].effective_from_date <= d:
            idx += 1
        result[d] = parsed[idx] if idx >= 0 else []
    return result


def slot_closed_sessions(start: date, end: date) -> dict[date, set[int]]:
    """Sessions shut by real closed SLOTS — every active rink of the session
    holding a live slot of the closed type — for each date in the range.

    The counterpart to closed_sessions_for_range(), which sees only the map.
    This sees what the map cannot: a closed batch upload, and a steward blocking
    every rink of a session by hand. One rink short is not a closure: the
    session is still bookable on the rink that is free.
    """
    rink_ids = [r.id for r in Rink.query.filter_by(active=True).all()]
    if not rink_ids:
        return {}

    rows = (
        db.session.query(
            Slot.date, Slot.session_time, db.func.count(db.distinct(Slot.rink_id))
        )
        .filter(
            Slot.date >= start,
            Slot.date <= end,
            Slot.booking_type_key == "closed",
            Slot.cancelled_at.is_(None),
            Slot.rink_id.in_(rink_ids),
        )
        .group_by(Slot.date, Slot.session_time)
        .all()
    )
    result: dict[date, set[int]] = {}
    for d, st, rinks_covered in rows:
        if rinks_covered >= len(rink_ids):
            result.setdefault(d, set()).add(st)
    return result


def fully_closed_dates(start: date, end: date) -> set[date]:
    """Dates in the range on which the club is completely closed — every session
    in force shut, by the map or by closed slots.

    These are the days a booking horizon steps over.
    """
    if end < start:
        return set()

    mapped  = closed_sessions_for_range(start, end)
    by_slot = slot_closed_sessions(start, end)

    shut = set()
    for d, session_times in session_times_for_range(start, end).items():
        closed = mapped.get(d, set()) | by_slot.get(d, set())
        # all() of an empty list is True, which is the answer wanted for a date
        # with no sessions configured at all: nothing to book there either.
        if all(st in closed for st in session_times):
            shut.add(d)
    return shut


def horizon_last_dates(today: date, horizons) -> dict[int, date]:
    """The last date each horizon reaches, counting only days the club is open.

    ONE function behind every horizon test — the server's booking and joining
    guards, the grid's type selector, the join buttons and the free card's
    "Booking opens" line all resolve through it, for the same reason
    resolve_booking_horizon() is shared: the grid must not offer a date the
    server will refuse, nor refuse one the server would take.

    Every horizon is counted separately and they are returned keyed by the
    number of days, so one walk answers for all of them.
    """
    wanted = sorted({int(h) for h in horizons})
    result: dict[int, date] = {}

    # A horizon of 0 means today and nothing beyond it. It cannot arise from
    # resolve_booking_horizon(), which reads 0 as "use the club default", but a
    # caller passing one must not fall into the walk below and be handed the
    # first open day instead.
    while wanted and wanted[0] <= 0:
        result[wanted.pop(0)] = today
    if not wanted:
        return result

    span = wanted[-1] + MAX_CLOSED_SKIP_DAYS
    shut = fully_closed_dates(today + timedelta(days=1), today + timedelta(days=span))

    open_days = 0
    pending   = list(wanted)
    for offset in range(1, span + 1):
        d = today + timedelta(days=offset)
        if d not in shut:
            open_days += 1
            while pending and open_days >= pending[0]:
                result[pending.pop(0)] = d
        if not pending:
            break
    for h in pending:      # the cap bit — every day left in the span was shut
        result[h] = today + timedelta(days=span)
    return result


def horizon_last_date(today: date, horizon: int) -> date:
    """The last date one horizon reaches. horizon_last_dates() for a single value."""
    return horizon_last_dates(today, [horizon])[int(horizon)]


def within_booking_horizon(slot_date: date, horizon: int, today: date | None = None) -> bool:
    """Whether a date is inside a booking horizon. Staff exemption is the
    caller's concern, as with resolve_booking_horizon() itself."""
    if today is None:
        from app.utils import get_today
        today = get_today()
    return slot_date <= horizon_last_date(today, horizon)


def booking_opens_date(target_date: date, horizon: int) -> date:
    """The first date from which target_date can be booked at that horizon — the
    inverse of horizon_last_date(), for the "Booking opens ..." line on a free
    cell lying beyond every member horizon.

    Walked backwards over open days, then back over the closed run that precedes
    them: with 7-13 Sep shut, a 7-day horizon reaches 20 Sep from Mon 14 Sep
    counting open days, but 14 Sep is not the answer — every day back to 7 Sep is
    shut and adds nothing to the count, so booking opened on Sun 6 Sep.
    """
    span = horizon + MAX_CLOSED_SKIP_DAYS
    shut = fully_closed_dates(target_date - timedelta(days=span), target_date)

    open_days = 0
    d = target_date
    for _ in range(span):
        if d not in shut:
            open_days += 1
            if open_days >= horizon:
                break
        d -= timedelta(days=1)

    opens = d - timedelta(days=1)
    while opens in shut and (target_date - opens).days < span:
        opens -= timedelta(days=1)
    return opens


# ── Changing the timeline ────────────────────────────────────────────────────
#
# A change to the timeline may OPEN a session; it may never CLOSE one a member
# has booked. Nothing is destroyed either way — a derived closure only ever fills
# a cell with no slot, so a booked rink keeps its booking and still renders as
# booked. The harm the guard prevents is the member who turns up to a locked
# door, which is why it counts members' own bookings and not the club's: an Other
# booking or a match on a session the club then decides to shut is the club's own
# arrangement, and the club knows.


def last_member_booking_date() -> date | None:
    """The furthest-out date holding a live member booking, or None.

    Bounds the guard's scan. Beyond it nothing can clash, however far ahead the
    timeline runs.
    """
    return (
        db.session.query(db.func.max(Slot.date))
        .filter(
            Slot.member_id.isnot(None),
            Slot.batch_id.is_(None),
            Slot.cancelled_at.is_(None),
        )
        .scalar()
    )


def member_bookings_in_cells(cells: dict[date, set[int]]) -> list[dict]:
    """Live member bookings sitting in any of the given (date, session) cells.

    Batch-uploaded slots are ignored throughout, as the design requires: a real
    slot beats the map on its own rink, so a fixture on a normally-closed session
    — and every member joined to it — is never at risk from a map change. That
    covers batch pool events, whose auto-allocated rinks carry the anchor's
    batch_id too.
    """
    if not cells:
        return []

    dates = list(cells)
    sessions = sorted({st for sts in cells.values() for st in sts})
    if not sessions:
        return []

    rows = (
        Slot.query
        .options(db.joinedload(Slot.member), db.joinedload(Slot.rink))
        .filter(
            Slot.date.in_(dates),
            Slot.session_time.in_(sessions),
            Slot.member_id.isnot(None),
            Slot.batch_id.is_(None),
            Slot.cancelled_at.is_(None),
        )
        .order_by(Slot.date, Slot.session_time)
        .all()
    )
    # The IN pair above is a superset — a date and a session that are each in the
    # set but not as the same cell would pass it. Filter to the real cells here.
    return [
        {
            "date":         s.date,
            "session_time": s.session_time,
            "rink_number":  s.rink.number if s.rink else None,
            "booking_type": s.booking_type_display_name,
            "member_name":  s.member.name if s.member else "",
        }
        for s in rows
        if s.session_time in cells.get(s.date, ())
    ]


def apply_timeline_change(mutate, affected_from: date) -> list[dict]:
    """Apply a change to the map timeline under the booking guard.

    mutate() makes the change on the session (add, edit, delete a map; later,
    delete an exception). affected_from is the earliest date whose resolution the
    change could alter — for an add or a delete the map's own effective date, for
    an edit the earlier of the old and new dates. An over-wide range is safe: past
    the point where old and new timelines agree the comparison is empty, so no
    period arithmetic is needed and there is no boundary to get wrong.

    Returns [] when the change is applied (NOT committed — the caller commits, so
    it can write its own audit or flash first), or the list of clashing member
    bookings, in which case the transaction has been rolled back and nothing
    changed.

    The mutation happens INSIDE the guard on purpose. Every caller therefore gets
    the check by construction rather than by remembering to call it, which is the
    one thing this design cannot afford to leave to five separate call sites: the
    recurring defect here is a rule applied correctly on the siblings and missing
    on one path. Delete needs it as much as add — deleting a future map hands its
    period back to the map before it, which can re-close a session that is open by
    then and booked.
    """
    end = last_member_booking_date()

    if end is None or end < affected_from:
        # No member booking can be affected. Still flush, so the caller sees any
        # integrity error here rather than at commit time.
        mutate()
        db.session.flush()
        return []

    before = closed_sessions_for_range(affected_from, end)
    mutate()
    db.session.flush()
    after = closed_sessions_for_range(affected_from, end)

    newly_closed = {
        d: after[d] - before[d]
        for d in after
        if after[d] - before[d]
    }
    clashes = member_bookings_in_cells(newly_closed)
    if clashes:
        db.session.rollback()
    return clashes
