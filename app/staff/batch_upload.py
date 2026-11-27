# app/staff/batch_upload.py — the batch diff engine.
#
# Compares a batch's incoming rows with the bookings it holds, checks the result
# against the rest of the grid, and applies it. The rows come from a sheet of a
# batch workbook (workbook.py); the league upload has its own reader and diff
# (league_upload.py) and shares the conflict check and apply.
#
# Dates are stored as ISO strings throughout to keep the diff JSON-serialisable.

from datetime import datetime, timezone, date as date_type


# Maximum stored length for card text lines. Content beyond this is truncated
# and reported as an anomaly — the row is not skipped.
_MAX_LINE_LEN = 100

# ---------------------------------------------------------------------------
# Diff engine
# ---------------------------------------------------------------------------

def build_diff(incoming_rows, existing_slots, today=None, booking_type_key=None):
    """Compare incoming rows against active slots in the existing batch.

    incoming_rows     — list of row dicts, one per rink (workbook.read_workbook).
    existing_slots    — list of active Slot ORM objects (cancelled_at is None).
    today             — date object; rows dated before this are excluded from new additions
                        and existing slots dated before this are excluded from cancellations.
                        Pass None to skip past-date filtering.
    booking_type_key  — if supplied, slots whose stored booking_type_key differs are treated
                        as modified so the snapshot fields get corrected on apply.

    Returns a diff dict (all data JSON-serialisable):
        {
            'new_slots':          [...],  rows to create
            'removed_slots':      [...],  slots to cancel
            'modified_slots':     [...],  slots with changed content
            'admin_modified_ids': [...],  IDs of slots manually edited since upload
            'no_change':          int,
        }
    """
    # Build key maps, splitting existing slots into past (frozen) and future.
    existing_future = {}
    past_no_change  = 0
    for slot in existing_slots:
        key = (slot.date.isoformat(), slot.session_time, slot.rink.number)
        if today is not None and slot.date < today:
            past_no_change += 1
        else:
            existing_future[key] = slot

    # Only consider incoming rows on or after today for diff purposes.
    incoming_by_key = {}
    for r in incoming_rows:
        if today is not None and date_type.fromisoformat(r["date"]) < today:
            continue
        key = (r["date"], r["session"], r["rink_number"])
        incoming_by_key[key] = r

    new_slots          = []
    removed_slots      = []
    modified_slots     = []
    admin_modified_ids = []
    no_change          = past_no_change

    for key, row in incoming_by_key.items():
        if key not in existing_future:
            new_slots.append(row)
        else:
            slot = existing_future[key]
            if slot.modified_at is not None:
                admin_modified_ids.append(slot.id)

            cont_type_mismatch = False
            if booking_type_key is not None and slot.booking_type_key == booking_type_key:
                from app.models import Slot as SlotModel
                cont_type_mismatch = SlotModel.query.filter(
                    SlotModel.primary_slot_id == slot.id,
                    SlotModel.cancelled_at.is_(None),
                    SlotModel.booking_type_key != booking_type_key,
                ).first() is not None
            type_changed = (
                booking_type_key is not None and
                (slot.booking_type_key != booking_type_key or cont_type_mismatch)
            )
            # The calendar columns are compared only for a row that carries
            # them (a workbook of a type in calendar.CALENDAR_TYPES).
            cal_changed = "on_calendar" in row and (
                bool(slot.on_calendar) != row["on_calendar"] or
                slot.calendar_time != row["calendar_time"]
            )
            changed = (
                type_changed or cal_changed or
                slot.line1 != row["line1"] or
                slot.line2 != row["line2"] or
                slot.line3 != row["line3"] or
                (slot.num_sessions or 1) != row["num_sessions"]
            )
            if changed:
                modified_slots.append({
                    "slot_id":     slot.id,
                    "date":        key[0],
                    "session":     key[1],
                    "rink_number": key[2],
                    "type_changed": type_changed,
                    "old": {
                        "line1":        slot.line1,
                        "line2":        slot.line2,
                        "line3":        slot.line3,
                        "num_sessions": slot.num_sessions or 1,
                        "on_calendar":  bool(slot.on_calendar),
                        "calendar_time": slot.calendar_time,
                    },
                    "new": {
                        "line1":        row["line1"],
                        "line2":        row["line2"],
                        "line3":        row["line3"],
                        "num_sessions": row["num_sessions"],
                        "on_calendar":  row.get("on_calendar", bool(slot.on_calendar)),
                        "calendar_time": row.get("calendar_time", slot.calendar_time),
                    },
                })
            else:
                no_change += 1

    for key, slot in existing_future.items():
        if key not in incoming_by_key:
            removed_slots.append({
                "slot_id":        slot.id,
                "date":           key[0],
                "session":        key[1],
                "rink_number":    key[2],
                "line1":          slot.line1,
                "line2":          slot.line2,
                "line3":          slot.line3,
                "num_sessions":   slot.num_sessions or 1,
                "admin_modified": slot.modified_at is not None,
            })

    return {
        "new_slots":          new_slots,
        "removed_slots":      removed_slots,
        "modified_slots":     modified_slots,
        "admin_modified_ids": admin_modified_ids,
        "no_change":          no_change,
    }


def diff_is_empty(diff):
    return (
        not diff["new_slots"] and
        not diff["removed_slots"] and
        not diff["modified_slots"]
    )


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _get_session_times(d, cache):
    """Return ordered session times for date d, using caller-supplied cache dict."""
    if d not in cache:
        from app.models import SessionConfig
        sc = (SessionConfig.query
              .filter(SessionConfig.effective_from_date <= d)
              .order_by(SessionConfig.effective_from_date.desc())
              .first())
        cache[d] = [int(t.strip()) for t in sc.session_times.split(",")] if sc else []
    return cache[d]


def _next_session_time(d, session_time, cache):
    """Return the session time that follows session_time on date d, or None."""
    times = _get_session_times(d, cache)
    try:
        idx = times.index(session_time)
        return times[idx + 1] if idx + 1 < len(times) else None
    except ValueError:
        return None


def _continuation_times(d, start_session_time, num_sessions, cache):
    """Return a list of continuation session times for a multi-session row."""
    result = []
    current = start_session_time
    for _ in range(num_sessions - 1):
        nxt = _next_session_time(d, current, cache)
        if nxt is None:
            break
        result.append(nxt)
        current = nxt
    return result


# ---------------------------------------------------------------------------
# Commit
# ---------------------------------------------------------------------------

def _make_snapshot(bt):
    """Build the booking type snapshot fields for a Slot from a booking type config dict."""
    return {
        "booking_type_key":                      bt["key"],
        "booking_type_display_name":             bt["display_name"],
        "booking_type_background_colour":        bt["background_colour"],
        "booking_type_border_colour":            bt["border_colour"],
        "booking_type_text_colour":              bt["text_colour"],
        "booking_type_partner_entry":            bt["partner_entry"],
        "booking_type_provisional_allowed":      bt["provisional_allowed"],
        "booking_type_joining_allowed":          bt["joining_allowed"],
        "booking_type_has_owner":                bt["has_owner"],
        "booking_type_member_create_allowed":    bt["member_create_allowed"],
        "booking_type_member_create_only_when_full": bt["member_create_only_when_full"],
        "booking_type_can_trigger_reallocation": bt["can_trigger_reallocation"],
        "booking_type_reallocation_allowed":     bt["reallocation_allowed"],
        "booking_type_hour_choice":              bt.get("hour_choice", "none"),
        "booking_type_line1_source":             bt.get("line1_source", "none"),
        "booking_type_line2_source":             bt.get("line2_source", "none"),
        "booking_type_line3_source":             bt.get("line3_source", "none"),
        "booking_type_line1_style":              bt.get("line1_style", ""),
        "booking_type_line2_style":              bt.get("line2_style", ""),
        "booking_type_line3_style":              bt.get("line3_style", ""),
        "booking_type_line1_size":               bt.get("line1_size", ""),
        "booking_type_line2_size":               bt.get("line2_size", ""),
        "booking_type_line3_size":               bt.get("line3_size", ""),
    }


def batch_may_reallocate(booking_type_cfg):
    """True when an upload of this type moves reallocation-allowed slots out of
    its way instead of treating them as conflicts.

    The type must trigger reallocation and must not itself be reallocation-allowed:
    League triggers and is movable, so a league upload would shuffle its own
    fixtures. League keeps its own rule (free rinks only, league_upload.py).
    """
    return (bool(booking_type_cfg.get("can_trigger_reallocation"))
            and not booking_type_cfg.get("reallocation_allowed"))


def check_conflicts(diff, rinks_by_number, batch_db_id=None, is_pool=False,
                    may_reallocate=False, extra_removed_ids=()):
    """Validate new_slots against actual DB state and check removed_slots still exist.

    Mutates diff in place, adding:
        'conflict_slots'  — new slots that clash with an existing active booking
        'missing_slots'   — removed slots whose DB record is already cancelled
        'has_conflicts'   — True if any conflict_slots exist (blocks confirm)
        'reallocations'   — sessions whose reallocation-allowed slots apply_diff
                            moves to free the rinks this upload claims

    Multi-session rows are fully checked: both the primary session time and all
    continuation session times are tested against existing active slots. A
    modified slot whose session count GROWS is checked over the sessions it newly
    claims, for the same reason.

    Called once at upload time (so conflicts show in the diff review) and again
    at confirm time (in case DB state changed while the review was pending).

    extra_removed_ids — slots another part of the same upload cancels first (a
    workbook's deleted sheets, applied before its other sheets), treated as
    cleared just as this diff's own removals are.

    A conflict is waived when THIS diff itself resolves it:

      * the occupying slot (or its primary) is in removed_slots — apply_diff
        cancels those and flushes before creating anything, so the cell is free by
        the time the new slot lands. Keyed on slot id, not cell, so it stays right
        across the review window: a foreign booking that appears on the freed rink
        has a different id and still blocks, while a removed slot staff have since
        moved elsewhere is still waived.
      * batch_db_id / is_pool — for pool re-uploads: a new slot that lands on an
        auto-allocated rink of THIS batch's same pool event is not a conflict, it is
        an adoption (the file now claims a rink the system grew). apply_diff flips
        that auto rink to permanent rather than creating a duplicate.

    With may_reallocate (batch_may_reallocate()), a row landing on a
    reallocation-allowed slot is not a conflict, provided the session is outside
    the reallocation freeze and has at least as many free rinks as the upload
    claims there. The moved slots vacate the rinks the upload needs, so they need
    no rink counted for them. Each session is judged on its own; a session that
    fails turns every such row in it into a conflict, which blocks the whole upload.
    """
    from app.models import Slot
    from datetime import date as date_type

    sc_cache: dict = {}
    conflicts = []
    removed_ids = {e["slot_id"] for e in diff["removed_slots"]} | set(extra_removed_ids)
    claims: dict = {}        # (iso date, session) -> rink numbers this upload fills
    to_move: dict = {}       # (iso date, session) -> [(rink number, occupying slot)]

    def _claim(iso, st, rink_number):
        claims.setdefault((iso, st), set()).add(rink_number)

    def _movable(existing):
        return may_reallocate and existing.booking_type_reallocation_allowed

    def _resolved_by_this_diff(existing, row, st):
        """True when the occupying slot is one this diff itself clears."""
        if existing.id in removed_ids or existing.primary_slot_id in removed_ids:
            return True
        if (is_pool and batch_db_id is not None
                and existing.auto_allocated
                and existing.batch_id == batch_db_id
                and st == row["session"]):
            return True
        return False

    for row in diff["new_slots"]:
        rink = rinks_by_number.get(row["rink_number"])
        if rink is None:
            continue
        d = date_type.fromisoformat(row["date"])
        n = row.get("num_sessions", 1) or 1
        times_to_check = [row["session"]] + _continuation_times(d, row["session"], n, sc_cache)
        for st in times_to_check:
            _claim(row["date"], st, row["rink_number"])
            existing = (Slot.query
                        .filter(
                            Slot.date == d,
                            Slot.session_time == st,
                            Slot.rink_id == rink.id,
                            Slot.cancelled_at == None,
                        )
                        .first())
            if existing:
                if _resolved_by_this_diff(existing, row, st):
                    continue
                if _movable(existing):
                    to_move.setdefault((row["date"], st), []).append(
                        (row["rink_number"], existing))
                    continue
                conflicts.append({
                    "date":           row["date"],
                    "session":        st,
                    "rink_number":    row["rink_number"],
                    "conflict_type":  existing.booking_type_display_name,
                    "conflict_batch": existing.batch.batch_id if existing.batch_id else None,
                })

    # A modified slot that GROWS claims further sessions on its own rink. Without
    # this the diff builds, the review looks clean, and confirm dies at commit on
    # uq_active_slot — rolled back safely, but reported as a bare IntegrityError
    # with nothing to say which row caused it. Report it as a conflict instead.
    for entry in diff.get("modified_slots", []):
        old_n = entry["old"]["num_sessions"]
        new_n = entry["new"]["num_sessions"]
        if new_n <= old_n:
            continue
        # Cancelled on the grid since the upload: apply_diff skips it (the
        # missing loop below), so it claims nothing.
        live = Slot.query.filter_by(id=entry["slot_id"]).first()
        if live is None or live.cancelled_at is not None:
            continue
        rink = rinks_by_number.get(entry["rink_number"])
        if rink is None:
            continue
        d = date_type.fromisoformat(entry["date"])
        for st in _continuation_times(d, entry["session"], new_n, sc_cache):
            _claim(entry["date"], st, entry["rink_number"])
            existing = (Slot.query
                        .filter(
                            Slot.date == d,
                            Slot.session_time == st,
                            Slot.rink_id == rink.id,
                            Slot.cancelled_at == None,
                        )
                        .first())
            if existing is None:
                continue
            # The slot's own continuations are cancelled and recreated by apply
            # step 2, so they never stand in its way.
            if (existing.id == entry["slot_id"]
                    or existing.primary_slot_id == entry["slot_id"]
                    or existing.id in removed_ids
                    or existing.primary_slot_id in removed_ids):
                continue
            if _movable(existing):
                to_move.setdefault((entry["date"], st), []).append(
                    (entry["rink_number"], existing))
                continue
            conflicts.append({
                "date":           entry["date"],
                "session":        st,
                "rink_number":    entry["rink_number"],
                "conflict_type":  existing.booking_type_display_name,
                "conflict_batch": existing.batch.batch_id if existing.batch_id else None,
            })

    reallocations = []
    if to_move:
        from app.booking.routes import _reallocation_freeze_days
        from app.utils import get_today
        today       = get_today()
        freeze_days = _reallocation_freeze_days()
        active_rink_ids = {r.id for r in rinks_by_number.values()}
        for (iso, st), cells in sorted(to_move.items()):
            d = date_type.fromisoformat(iso)
            if (d - today).days < freeze_days:
                reason = (f"rinks are not moved within {freeze_days} days "
                          "of the session")
            else:
                # Free = held by nothing, or by a slot this diff itself cancels.
                held = {s.rink_id for s in Slot.query.filter(
                            Slot.date == d,
                            Slot.session_time == st,
                            Slot.cancelled_at == None,
                        ).all()
                        if not (s.id in removed_ids
                                or s.primary_slot_id in removed_ids)}
                free = len(active_rink_ids - held)
                need = len(claims[(iso, st)])
                if free >= need:
                    reallocations.append({
                        "date":    iso,
                        "session": st,
                        "rink_numbers": sorted(claims[(iso, st)]),
                        "moved": [{
                            "rink_number": rn,
                            "type":  ex.booking_type_display_name,
                            "batch": ex.batch.batch_id if ex.batch_id else None,
                        } for rn, ex in sorted(cells, key=lambda c: c[0])],
                    })
                    continue
                reason = (f"this upload needs {need} free "
                          f"rink{'s' if need != 1 else ''} in the session "
                          f"and {free} {'is' if free == 1 else 'are'} free")
            for rn, ex in cells:
                conflicts.append({
                    "date":           iso,
                    "session":        st,
                    "rink_number":    rn,
                    "conflict_type":  ex.booking_type_display_name,
                    "conflict_batch": ex.batch.batch_id if ex.batch_id else None,
                    "reason":         f"cannot be moved: {reason}",
                })

    # An upload never cancels a pool event. A re-upload whose file leaves an event
    # no rinks is a conflict: admin cancels the event in Slot Management (which
    # emails its players), then uploads again. Every event, empty or not.
    if is_pool and batch_db_id is not None and diff["removed_slots"]:
        first = Slot.query.filter_by(id=diff["removed_slots"][0]["slot_id"]).first()
        if first is not None:
            for e in _classify_pool_events(diff, batch_db_id, first.booking_type_key):
                if not e["gone"]:
                    continue
                n = e["participant_count"]
                players = (f"{n} player{'s' if n != 1 else ''} signed up" if n
                           else "nobody signed up")
                conflicts.append({
                    "date":           e["date_iso"],
                    "session":        e["session"],
                    "rink_number":    ", ".join(str(r) for r in e["all_rinks"]),
                    "conflict_type":  e["display"],
                    "conflict_batch": first.batch.batch_id if first.batch_id else None,
                    "reason":         (f"the workbook has no rinks left for this event ({players}). "
                                       "Cancel the event in Slot Management, then upload again"),
                })

    missing = []
    for entry in diff["removed_slots"]:
        existing = Slot.query.filter_by(id=entry["slot_id"]).first()
        if existing is None or existing.cancelled_at is not None:
            missing.append({
                "kind":        "removed",
                "date":        entry["date"],
                "session":     entry["session"],
                "rink_number": entry["rink_number"],
            })
    # A modified slot cancelled on the grid since the upload is skipped by
    # apply_diff, as a removal already gone is.
    for entry in diff.get("modified_slots", []):
        existing = Slot.query.filter_by(id=entry["slot_id"]).first()
        if existing is None or existing.cancelled_at is not None:
            missing.append({
                "kind":        "modified",
                "date":        entry.get("date"),
                "session":     entry.get("session"),
                "rink_number": entry.get("rink_number"),
            })

    diff["conflict_slots"] = conflicts
    diff["missing_slots"]  = missing
    diff["has_conflicts"]  = bool(conflicts)
    diff["reallocations"]  = reallocations


def _fmt_session_time(t):
    """Format a numeric session start time (e.g. 1400) as '2:00pm'."""
    h, m = divmod(int(t), 100)
    ap = "am" if h < 12 else "pm"
    hh = h % 12 or 12
    return f"{hh}:{m:02d}{ap}"


def _pool_events_from_diff(diff):
    """Group the diff's removed + new entries by (date, session) = one pool event."""
    events = {}
    for r in diff["removed_slots"]:
        events.setdefault((r["date"], r["session"]), {"removed": [], "new": []})["removed"].append(r)
    for r in diff["new_slots"]:
        events.setdefault((r["date"], r["session"]), {"removed": [], "new": []})["new"].append(r)
    return events


def _classify_pool_events(diff, batch_db_id, bt_key):
    """What a pool re-upload does to each pool event it touches. Read-only.

    Returns one dict per event that still has active slots:
        date_iso, session, display — the event
        gone              — the file leaves it no rinks: confirming would cancel it
        participant_count — active members signed up
        from_rinks / to_rinks — rink numbers before/after
    """
    from app.pool import pool_slots, pool_member_count
    result = []
    for (date_iso, session), ev in _pool_events_from_diff(diff).items():
        d = date_type.fromisoformat(date_iso)
        active = pool_slots(batch_db_id, bt_key, d, session)
        if not active:
            continue
        original_non_auto = [s for s in active if not s.auto_allocated]
        auto_rinks = {s.rink.number for s in active if s.auto_allocated}
        adopted    = sum(1 for e in ev["new"] if e["rink_number"] in auto_rinks)
        remaining_new = [e for e in ev["new"] if e["rink_number"] not in auto_rinks]
        removed_ids   = {r["slot_id"] for r in ev["removed"]}
        member_count, _anchor = pool_member_count(active)
        gone = (
            len(remaining_new) == 0 and adopted == 0 and bool(original_non_auto)
            and all(s.id in removed_ids for s in original_non_auto)
        )
        kept = [s.rink.number for s in original_non_auto if s.id not in removed_ids]
        result.append({
            "date_iso":          date_iso,
            "session":           session,
            "display":           active[0].booking_type_display_name,
            "gone":              gone,
            "participant_count": member_count,
            "from_rinks":        sorted(s.rink.number for s in original_non_auto),
            "all_rinks":         sorted(s.rink.number for s in active),
            "to_rinks":          sorted(set(kept) | {e["rink_number"] for e in ev["new"]}),
        })
    return result


def summarize_pool_events(diff, batch_db_id, booking_type_cfg):
    """Read-only summary of what a pool re-upload will do to each affected event,
    for the review screen. Returns a list of dicts (empty for non-pool types or a
    brand-new batch). Does NOT mutate the diff or the database.

    Each entry:
        label             — human "Ladder on Tue 14 Jul, 2:00pm"
        classification    — "gone" (no rinks left in the file; check_conflicts
                            blocks the upload) or "reshaped" (same date+session,
                            different rink set)
        participant_count — active members signed up (as at review time)
        from_rinks / to_rinks — rink numbers before/after
    """
    if not booking_type_cfg.get("pool_booking") or batch_db_id is None:
        return []
    display = booking_type_cfg["display_name"]
    return [{
        "label":             f"{display} on {date_type.fromisoformat(e['date_iso']).strftime('%a %-d %b')}, "
                             f"{_fmt_session_time(e['session'])}",
        "classification":    "gone" if e["gone"] else "reshaped",
        "participant_count": e["participant_count"],
        "from_rinks":        e["from_rinks"],
        "to_rinks":          e["to_rinks"],
    } for e in _classify_pool_events(diff, batch_db_id, booking_type_cfg["key"])]


def _apply_pool_pre(diff, batch, booking_type_cfg, rinks_by_number, now, actor):
    """Pool-event pass, run BEFORE the generic cancel/create steps.

    For each affected pool event: adopt auto rinks the file now claims; refuse an
    event the file leaves no rinks (an upload never cancels an event — see
    check_conflicts); enforce the capacity guard (aborting the whole upload if the
    surviving rinks can't hold the participants) and record the anchor-reassignment
    and shrink to run afterwards.

    Prunes adopted rows out of diff['new_slots'] so the generic create step does not
    duplicate them. Returns (reassign_after, shrink_after):
        reassign_after — [(old_anchor_id, date, session)]
        shrink_after   — [(date, session)]
    """
    from app.pool import pool_slots, pool_member_count

    bt_key      = booking_type_cfg["key"]
    display     = booking_type_cfg["display_name"]
    max_players = booking_type_cfg.get("max_players", 0) or 0

    reassign_after = []
    shrink_after   = []
    adopted_keys   = set()

    for (date_iso, session), ev in _pool_events_from_diff(diff).items():
        d = date_type.fromisoformat(date_iso)
        active = pool_slots(batch.id, bt_key, d, session)
        if not active:
            continue
        original_non_auto = [s for s in active if not s.auto_allocated]
        auto_by_rink = {s.rink.number: s for s in active if s.auto_allocated}
        # Before adoption: adopting an automatic rink can change which rink
        # pool_anchor names, and the players are on the anchor as it is now.
        # Read after, the "old anchor" handed to _apply_pool_post would already
        # be the new one, and the players would be left where they were.
        member_count, anchor = pool_member_count(active)

        # ── Adoption: a new row on an auto rink of this event becomes permanent ──
        adopted = 0
        for entry in ev["new"]:
            auto = auto_by_rink.get(entry["rink_number"])
            if auto is not None:
                auto.auto_allocated = False
                # Created by the pool code, so it has none of the row's calendar
                # setting until now.
                if "on_calendar" in entry:
                    auto.on_calendar   = entry["on_calendar"]
                    auto.calendar_time = entry["calendar_time"]
                adopted += 1
                adopted_keys.add((entry["date"], entry["session"], entry["rink_number"]))
        remaining_new = [e for e in ev["new"] if e["rink_number"] not in auto_by_rink]

        removed_ids           = {r["slot_id"] for r in ev["removed"]}

        gone = (
            len(remaining_new) == 0 and adopted == 0 and bool(original_non_auto)
            and all(s.id in removed_ids for s in original_non_auto)
        )

        if gone:
            # check_conflicts refuses this in the same request; reaching here means
            # the grid changed between that check and now. Roll the upload back.
            raise ValueError(
                f"{display} on {d.strftime('%-d %b')}, {_fmt_session_time(session)}: "
                f"the workbook has no rinks left for this event. Cancel the event in "
                f"Slot Management, then upload again."
            )
        # Reshaped: surviving rinks = kept (active minus removed) + rinks to
        # create. Adopted rinks stay in `active`, so they are already counted.
        # Count only removals that STILL apply (a rink staff cancelled during
        # the review window has already left `active` — subtracting it again
        # would under-count and false-abort) and only new rinks that will
        # ACTUALLY be created (the create step silently skips a deactivated
        # rink absent from rinks_by_number, which would otherwise let the guard
        # pass and then strand members on a rink that never materialises).
        active_ids         = {s.id for s in active}
        removed_from_active = removed_ids & active_ids
        creatable_new       = [e for e in remaining_new
                               if e["rink_number"] in rinks_by_number]
        surviving = len(active) - len(removed_from_active) + len(creatable_new)
        if max_players and member_count > surviving * max_players:
            raise ValueError(
                f"{display} on {d.strftime('%-d %b')}, {_fmt_session_time(session)}: "
                f"this upload would leave {surviving} rink"
                f"{'s' if surviving != 1 else ''}, not enough for {member_count} "
                f"pool member{'s' if member_count != 1 else ''}. Remove some members "
                f"first, or cancel the whole event."
            )
        # Recorded for every reshaped event, not only when the anchor is removed:
        # players parked on an automatic rink (every uploaded rink cancelled by
        # hand) must follow a new uploaded rink, which becomes the anchor. Left
        # behind, the shrink below saw an empty anchor and cancelled the automatic
        # rink holding them. _apply_pool_post moves nobody when the anchor holds.
        if anchor:
            reassign_after.append((anchor.id, d, session))
        shrink_after.append((d, session))

    if adopted_keys:
        diff["new_slots"] = [
            r for r in diff["new_slots"]
            if (r["date"], r["session"], r["rink_number"]) not in adopted_keys
        ]

    return reassign_after, shrink_after


def _apply_pool_post(batch, booking_type_cfg, reassign_after, shrink_after, db, now):
    """Pool-event pass, run AFTER the generic create/cancel steps.

    Moves each reshaped event's participants onto the anchor as it now stands
    (the removed slots are now cancelled and the new ones created), then trims any
    now-surplus auto rinks with the same rule the member leave route applies."""
    from app.models import SlotPartner
    from app.pool import pool_slots, pool_anchor, pool_auto_deallocate

    bt_key      = booking_type_cfg["key"]
    max_players = booking_type_cfg.get("max_players", 0) or 0

    for (old_anchor_id, d, session) in reassign_after:
        active = pool_slots(batch.id, bt_key, d, session)
        new_anchor = pool_anchor(active)
        if new_anchor and new_anchor.id != old_anchor_id:
            SlotPartner.query.filter(
                SlotPartner.slot_id == old_anchor_id,
                SlotPartner.withdrawn_at.is_(None),
            ).update({SlotPartner.slot_id: new_anchor.id}, synchronize_session=False)
    db.session.flush()

    if not max_players:
        return
    for (d, session) in shrink_after:
        current = pool_slots(batch.id, bt_key, d, session)
        anchor  = pool_anchor(current)
        if not anchor:
            continue
        while pool_auto_deallocate(anchor, current, max_players, now):
            db.session.flush()
            current = pool_slots(batch.id, bt_key, d, session)


def apply_diff(diff, batch, booking_type_cfg, rinks_by_number, db, actor=(None, "system")):
    """Apply a confirmed diff to the database.

    batch             — Batch ORM object (already flushed, id populated).
    booking_type_cfg  — booking type dict from BOOKING_TYPES config.
    rinks_by_number   — dict mapping rink_number (int) → Rink ORM object.
    db                — SQLAlchemy db instance.
    actor             — (member_id, role) from actor_info(), for the audit rows.
                        Defaults to the system actor so a non-request caller still
                        writes a complete record.

    Writes booking_audit rows for what this upload DESTROYS — slots it cancels —
    and for nothing it creates. The Booking record exists to answer "what happened
    to this member's booking"; auditing creates as well would bury it. It never
    cancels a whole pool event, so it withdraws nobody and emails nobody.

    Does not commit — caller is responsible for db.session.commit().
    """
    from app.models import Slot
    from app.booking.audit import write_audit

    aid, arole = actor
    now      = datetime.now(timezone.utc).replace(tzinfo=None)
    snapshot = _make_snapshot(booking_type_cfg)
    sc_cache: dict = {}

    is_pool        = bool(booking_type_cfg.get("pool_booking"))
    reassign_after = []
    shrink_after   = []
    if is_pool:
        # Runs before the generic steps: may raise ValueError (capacity guard, or
        # an event left no rinks) to abort the whole upload, mutates auto rinks,
        # and prunes adopted new rows.
        reassign_after, shrink_after = _apply_pool_pre(
            diff, batch, booking_type_cfg, rinks_by_number, now, actor
        )

    # ── 1. Cancel removed slots (and their continuations) ──────────────────────
    removed_ids = {r["slot_id"] for r in diff["removed_slots"]}
    if removed_ids:
        for slot in Slot.query.filter(
            Slot.id.in_(removed_ids), Slot.cancelled_at == None
        ).all():
            slot.cancelled_at = now
            slot.status = "cancelled"
            # One row for the primary, none for its continuations — the same rule
            # the staff bulk-cancel path uses, so the Booking record reads the same
            # whichever way a slot was cancelled.
            write_audit("cancel", slot.id, aid, arole,
                        subject_member_id=slot.member_id,
                        detail=f"Removed by batch upload ({batch.batch_id})")
            for cont in Slot.query.filter_by(
                primary_slot_id=slot.id, cancelled_at=None
            ).all():
                cont.cancelled_at = now
                cont.status = "cancelled"

    # ── 2. Update modified slots (and their continuations) ──────────────────────
    new_continuations = []  # (primary_slot, new_n) — built after flush below

    for entry in diff["modified_slots"]:
        slot = db.session.get(Slot, entry["slot_id"])
        # Cancelled on the grid while the review waited: left cancelled, and
        # given no continuation (check_conflicts lists it as already gone).
        if slot and slot.cancelled_at is None:
            old_n = entry["old"]["num_sessions"]
            new_n = entry["new"]["num_sessions"]
            slot.line1             = entry["new"]["line1"]
            slot.line2             = entry["new"]["line2"]
            slot.line3             = entry["new"]["line3"]
            if "on_calendar" in entry["new"]:
                slot.on_calendar   = entry["new"]["on_calendar"]
                slot.calendar_time = entry["new"]["calendar_time"]
            slot.num_sessions      = new_n
            slot.is_double_session = new_n > 1
            # The booking type rules are copied afresh only when the type itself
            # changed; a text, calendar or session-count change keeps the slot's
            # own snapshot (the snapshot principle), and so do its continuations.
            if entry.get("type_changed"):
                for k, v in snapshot.items():
                    setattr(slot, k, v)
            slot_snap = {k: getattr(slot, k) for k in snapshot}
            if old_n != new_n:
                for cont in Slot.query.filter_by(
                    primary_slot_id=slot.id, cancelled_at=None
                ).all():
                    cont.cancelled_at = now
                    cont.status = "cancelled"
                    # Audited per continuation here, unlike the cascade above: the
                    # primary survives the edit, so there is no cancel row on it to
                    # imply that a whole session has gone.
                    write_audit("cancel", cont.id, aid, arole,
                                subject_member_id=cont.member_id,
                                detail=f"Session count reduced from {old_n} to "
                                       f"{new_n} by batch upload ({batch.batch_id})")
                if new_n > 1:
                    new_continuations.append((slot, new_n, slot_snap))
            else:
                # Same session count — continuations follow the primary.
                for cont in Slot.query.filter_by(
                    primary_slot_id=slot.id, cancelled_at=None
                ).all():
                    for k, v in slot_snap.items():
                        setattr(cont, k, v)

    # ── 3. Flush cancellations/updates before creating new slots ────────────────
    # Load-bearing: check_conflicts waives a clash whose occupant is in
    # removed_slots, so step 4 may well create a slot on a cell step 1 just freed.
    # uq_active_slot only excludes cancelled rows once they have been flushed.
    # Do not reorder steps 1, 3 and 4.
    db.session.flush()

    # ── 3a. Move reallocation-allowed slots off the rinks this upload claims ────
    # After step 3, so rinks freed by removals count as free; before step 4, so
    # the claimed rinks are empty when the new slots land. check_conflicts ran in
    # this same request and found room, so a failure here means the grid changed
    # underneath — raise, and the caller rolls the whole upload back.
    if diff.get("reallocations"):
        from app.booking.routes import _do_reallocation
        for r in diff["reallocations"]:
            ids = {rinks_by_number[n].id for n in r["rink_numbers"]
                   if n in rinks_by_number}
            ok, err = _do_reallocation(date_type.fromisoformat(r["date"]),
                                       r["session"], ids)
            if not ok:
                raise ValueError(f"{r['date']} {_fmt_session_time(r['session'])}: {err}")
            db.session.flush()

    # ── 4. Create new primary slots ─────────────────────────────────────────────
    for row in diff["new_slots"]:
        rink = rinks_by_number.get(row["rink_number"])
        if rink is None:
            continue
        d = date_type.fromisoformat(row["date"])
        n = row["num_sessions"]
        primary = Slot(
            rink_id                = rink.id,
            session_time           = row["session"],
            date                   = d,
            **snapshot,
            created_by_role        = "staff",
            created_at             = now,
            line1                  = row["line1"],
            line2                  = row["line2"],
            line3                  = row["line3"],
            on_calendar            = row.get("on_calendar", False),
            calendar_time          = row.get("calendar_time"),
            is_double_session      = n > 1,
            num_sessions           = n,
            is_double_continuation = False,
            status                 = "confirmed",
            batch_id               = batch.id,
        )
        db.session.add(primary)
        if n > 1:
            db.session.flush()
            current_time = row["session"]
            for _ in range(n - 1):
                next_time = _next_session_time(d, current_time, sc_cache)
                if next_time is None:
                    break
                db.session.add(Slot(
                    rink_id                = rink.id,
                    session_time           = next_time,
                    date                   = d,
                    **snapshot,
                    created_by_role        = "staff",
                    created_at             = now,
                    line1                  = None,
                    line2                  = None,
                    line3                  = None,
                    is_double_session      = False,
                    is_double_continuation = True,
                    primary_slot_id        = primary.id,
                    status                 = "confirmed",
                    batch_id               = batch.id,
                ))
                current_time = next_time

    # ── 5. Re-create continuations for modified slots whose count changed ────────
    for slot, new_n, slot_snap in new_continuations:
        current_time = slot.session_time
        for _ in range(new_n - 1):
            next_time = _next_session_time(slot.date, current_time, sc_cache)
            if next_time is None:
                break
            db.session.add(Slot(
                rink_id                = slot.rink_id,
                session_time           = next_time,
                date                   = slot.date,
                **slot_snap,
                created_by_role        = "staff",
                created_at             = now,
                line1                  = None,
                line2                  = None,
                line3                  = None,
                is_double_session      = False,
                is_double_continuation = True,
                primary_slot_id        = slot.id,
                status                 = "confirmed",
                batch_id               = slot.batch_id,
            ))
            current_time = next_time

    # ── 6. Pool-event post pass: reassign stranded anchors, trim surplus autos ──
    if is_pool:
        _apply_pool_post(batch, booking_type_cfg, reassign_after, shrink_after, db, now)
