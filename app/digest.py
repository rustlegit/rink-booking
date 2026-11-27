# app/digest.py — one email per person for the bookings members make.
#
# A member arranging a match books two or three provisional dates within a few
# minutes, then confirms one of them, and each step used to email the booker,
# every partner and every opponent: 24 emails for one triples match offered on
# three dates. A roll-up did the same to its organiser, one email per player
# joining. They are confirmations, not alarms, so they are held for a quiet
# period and combined.
#
# What is held is not the email but the FACT that a person needs telling about a
# booking: a BookingNotice row per recipient and subject. The subject is a
# competition match (booker + category + format, because the dates offered for
# one match are several bookings) or, for every other type, the one booking.
# When nothing of theirs has changed for the quiet period, each person gets one
# email written from how things stand at that moment — not from the steps that
# led there. Three dates still on offer: one email listing three. A date
# confirmed inside the quiet period: one email naming it, and the provisional
# emails are never sent. Booked and cancelled inside it: nothing at all. Four
# players joining a roll-up: one email to the organiser listing the players.
#
# Not held, and sent at once exactly as before (see should_hold):
#   - anything staff do to a member's booking — booking it, a cancellation,
#     a move or a removal;
#   - what the daily jobs send (the provisional auto-cancel warnings);
#   - all account emails, which never come this way.
#
# The interception is in app/email.py: each send function a member's own action
# can reach asks hold() first and returns if it says yes. A send function that
# does not ask simply sends at once, which is the old behaviour and harmless.

from datetime import datetime, timedelta, timezone

from flask import current_app, has_request_context

from app.models import db, BookingNotice, Member, Slot

# How long before a notice's first change an involvement must date from for the
# person to count as already told about the match. A request stamps its rows a
# moment before the notice is written; anything older than this came from an
# earlier sitting, and that sitting's email has gone.
_ALREADY_TOLD_MARGIN = timedelta(seconds=30)


def _now():
    # Naive UTC, as SQLite hands every stored DateTime back.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _setting(name, default):
    booking = current_app.config["APP_CONFIG"]["SETTINGS"].get("booking", {})
    value = booking.get(name, default)
    return value if isinstance(value, int) and value >= 0 else default


def quiet_minutes():
    """Minutes with no further change before the email goes. 0 = never hold."""
    return _setting("booking_email_quiet_minutes", 15)


def max_wait_minutes():
    """The longest a notice waits, however long the changes go on."""
    return max(_setting("booking_email_max_wait_minutes", 60), quiet_minutes())


def should_hold(slot):
    """True if an email about this slot is to be held and combined."""
    if slot is None or quiet_minutes() <= 0:
        return False
    # The daily jobs and the scheduled tasks have no request: their emails
    # (auto-cancel warnings, deactivation) are not confirmations of anything
    # the member has just done.
    if not has_request_context():
        return False
    from app.booking.routes import _current_is_staff
    return not _current_is_staff()


def _staff_told(recipient_id, slot):
    """Staff are emailing this person at once about this slot. If a notice for
    it is waiting, mark it, so the combined email does not repeat the news."""
    try:
        if slot is None or not has_request_context():
            return
        from app.booking.routes import _current_is_staff
        if not _current_is_staff():
            return
        if slot.is_double_continuation and slot.primary_slot_id:
            slot = Slot.query.get(slot.primary_slot_id) or slot
        notice = BookingNotice.query.filter_by(**_key_for(recipient_id, slot)).first()
        if notice is not None:
            notice.staff_told_at = _now()
            db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Booking notice not marked as told by staff: {e}")


def _key_for(recipient_id, slot):
    if slot.booking_type_key == "competition" and slot.member_id:
        return dict(recipient_id=recipient_id, booker_id=slot.member_id,
                    category=slot.competition_category or "",
                    fmt=slot.competition_format or "", slot_id=0)
    return dict(recipient_id=recipient_id, booker_id=0, category="", fmt="", slot_id=slot.id)


def _key_of(notice):
    return dict(recipient_id=notice.recipient_id, booker_id=notice.booker_id,
                category=notice.category, fmt=notice.fmt, slot_id=notice.slot_id)


def hold(recipient, slot, note=None, since=None, changed=False):
    """Note that `recipient` needs telling about this slot.

    since: when this person came onto the booking, for the one case where the
    booking no longer shows it — an organiser who has just handed a roll-up on.
    changed: this email is about the players or opponents changing, so whoever
    is doing it is recorded for the "Changed by" line.

    Returns True when the notice is taken and the caller must not send its own
    email, False when the email is to go at once as it always did. Never raises:
    a notice that cannot be written falls back to the immediate email.
    """
    recipient_id = getattr(recipient, "id", None)
    if recipient_id is None:
        return False
    if not should_hold(slot):
        _staff_told(recipient_id, slot)
        return False
    try:
        if slot.is_double_continuation and slot.primary_slot_id:
            slot = Slot.query.get(slot.primary_slot_id) or slot
        from app.booking.routes import _get_member
        actor = _get_member()
        by_self = actor is not None and actor.id == recipient_id
        now = _now()
        key = _key_for(recipient_id, slot)
        on_it = any(_role(s, recipient_id) for s in _subject_slots(key, live_only=True))
        notice = BookingNotice.query.filter_by(**key).first()
        if notice is None:
            notice = BookingNotice(
                first_at=now,
                already_told=(_involved_before(recipient_id, key, now - _ALREADY_TOLD_MARGIN)
                              or (since is not None and _naive(since) < now - _ALREADY_TOLD_MARGIN)),
                self_acted=False, gone_by_other=False, **key)
            db.session.add(notice)
        notice.last_at = now
        notice.note = note
        if changed:
            notice.changed_by_id = None if by_self or actor is None else actor.id
        if on_it:
            notice.gone_by_other = False
            if by_self:
                notice.self_acted = True
        elif not by_self:
            notice.gone_by_other = True
        db.session.commit()
        return True
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Booking notice not written, emailing at once instead: {e}")
        return False


def rekey_competition(booker_id, old_cat, old_fmt, new_cat, new_fmt):
    """An edit has changed a match's competition. Notices waiting under the old
    category and format are about the same match: they move to the new pair, or
    merge into a notice already waiting there. Never raises."""
    old_cat, old_fmt = old_cat or "", old_fmt or ""
    new_cat, new_fmt = new_cat or "", new_fmt or ""
    if not booker_id or (old_cat, old_fmt) == (new_cat, new_fmt):
        return
    try:
        for n in BookingNotice.query.filter_by(booker_id=booker_id, category=old_cat,
                                               fmt=old_fmt, slot_id=0).all():
            there = BookingNotice.query.filter_by(
                recipient_id=n.recipient_id, booker_id=booker_id,
                category=new_cat, fmt=new_fmt, slot_id=0).first()
            if there is None:
                n.category, n.fmt = new_cat, new_fmt
                continue
            there.first_at = min(there.first_at, n.first_at)
            there.last_at = max(there.last_at, n.last_at)
            there.already_told = there.already_told or n.already_told
            there.self_acted = there.self_acted or n.self_acted
            if there.changed_by_id is None:
                there.changed_by_id = n.changed_by_id
            db.session.delete(n)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Booking notices not moved to the new competition: {e}")


def _subject_slots(key, live_only):
    """The bookings a notice is about: every date of the match, or the one booking."""
    if key["slot_id"]:
        slot = Slot.query.get(key["slot_id"])
        slots = [slot] if slot is not None else []
    else:
        q = Slot.query.filter(
            Slot.booking_type_key == "competition",
            Slot.member_id == key["booker_id"],
            Slot.is_double_continuation == False,
        )
        slots = [s for s in q.all()
                 if (s.competition_category or "") == key["category"]
                 and (s.competition_format or "") == key["fmt"]]
    if live_only:
        if key["slot_id"]:
            from app.utils import get_today
            today = get_today()
            slots = [s for s in slots if s.cancelled_at is None and s.date >= today]
        else:
            slots = [s for s in slots if s.cancelled_at is None and _not_started(s)]
    return slots


def _not_started(slot):
    """Has this date of a match still to start, by the club's clock?

    A date that has started is never part of a match booked after it: a team
    often books the next round straight after a game, under the same
    competition, and the finished game is a different round.
    """
    from app.utils import session_started
    return not session_started(slot.date, slot.session_time)


def _naive(when):
    return when.replace(tzinfo=None) if when is not None and when.tzinfo else when


def _involved_before(recipient_id, key, before):
    """Was this person on the booking when this sitting began, at `before`?

    On it then, whatever has happened since: that is the person who has had an
    email saying so and is owed one if it has gone. Somebody who had already
    left, or whose booking had already been cancelled, was told at the time.

    Bookings still to start only. The same pair meet again in the next round or
    next season's competition, and a game already started is not something they
    are waiting to hear the end of.
    """
    from app.utils import get_today
    today = get_today()

    for s in _subject_slots(key, live_only=False):
        still_to_come = s.date >= today if key["slot_id"] else _not_started(s)
        if not still_to_come or (s.cancelled_at is not None and _naive(s.cancelled_at) < before):
            continue
        if _on_slot_at(s, recipient_id, before):
            return True
    return False


def _on_slot_at(slot, recipient_id, before):
    """Was this person on this one booking at `before`, whatever has happened since?"""
    def spans(began, ended):
        began, ended = _naive(began), _naive(ended)
        return began is not None and began < before and (ended is None or ended >= before)

    if slot.member_id == recipient_id and spans(slot.created_at, None):
        return True
    if any(p.member_id == recipient_id and spans(p.joined_at, p.withdrawn_at) for p in slot.partners):
        return True
    return any(o.member_id == recipient_id and spans(o.added_at, o.removed_at) for o in slot.opponents)


def _role(slot, recipient_id):
    if slot.member_id == recipient_id:
        return "booker"
    if any(p.member_id == recipient_id and p.withdrawn_at is None for p in slot.partners):
        return "partner"
    if any(o.member_id == recipient_id and o.removed_at is None for o in slot.opponents):
        return "opponent"
    return None


def _staff_covered(notice, when):
    """Did staff email this person at once, after the thing that happened at `when`?"""
    return (notice.staff_told_at is not None and when is not None
            and _naive(when) <= notice.staff_told_at)


def _left_at(slots, recipient_id):
    """When this person last came off any of these bookings, or None."""
    times = [_naive(p.withdrawn_at) for s in slots for p in s.partners
             if p.member_id == recipient_id and p.withdrawn_at is not None]
    times += [_naive(o.removed_at) for s in slots for o in s.opponents
              if o.member_id == recipient_id and o.removed_at is not None]
    return max(times) if times else None


def _tell_when_gone(notice):
    """Is a booking this person is no longer on worth an email to them?

    Yes if they had been emailed about it, or if they put themselves on it in
    this sitting and somebody else has since taken them off. No if they never
    heard of it, or undid their own doing.
    """
    return notice.already_told or (notice.self_acted and notice.gone_by_other)


# The email is a list of the bookings that have changed, each as it now stands,
# in the compact layout decided on 10 Oct 2026: a heading line for the
# booking, its players once, then one line per date.

def _names(names):
    return ", ".join(names)


def _when(slot):
    """One date line: '    15 Oct  6:15pm Rink 5 (LATE FINISH)'."""
    from app.email import _is_pool_slot
    from app.main.routes import _format_session_time
    line = f"    {slot.date.day:>2} {slot.date.strftime('%b')} {_format_session_time(slot.session_time):>7}"
    # A pool event names no rink: its rinks are re-drawn as people join and leave.
    if not _is_pool_slot(slot) and slot.rink:
        line += f" Rink {slot.rink.number}"
    if slot.late_finish_approval:
        line += " (LATE FINISH)"
    elif slot.is_double_session:
        line += " (double session)"
    return line


def _hours_words(slot, hours):
    """The hour this person plays, in a few words, or '' when the slot asks nobody."""
    from app import hours as hours_mod
    mode = slot.booking_type_hour_choice
    if mode == hours_mod.ONE_HOUR:
        return {hours_mod.ONE: "1 hour only", hours_mod.FIRST: "hour 1 only",
                hours_mod.SECOND: "hour 2 only"}.get(hours, "")
    if mode != hours_mod.FIRST_SECOND:
        return ""
    if hours == hours_mod.FIRST:
        return "1 game, in hour 1"
    if hours == hours_mod.SECOND:
        return "1 game, in hour 2"
    return "1 game, second game if possible"


def _slot_section(notice, recipient):
    """(subject, lines) for one booking that is not a competition match."""
    from app.email import _PARTICIPANT_BOOKING_TYPES, _slot_player_names
    from app.main.routes import _format_session_time
    from app.utils import get_today
    slot = Slot.query.get(notice.slot_id)
    if slot is None or slot.date < get_today():
        return "", ""
    type_lbl = slot.booking_type_display_name
    subject = (f"{type_lbl}, {slot.date.day} {slot.date.strftime('%b')} "
               f"{_format_session_time(slot.session_time)}")
    role = _role(slot, recipient.id) if slot.cancelled_at is None else None

    if role is None:
        if not _tell_when_gone(notice):
            return subject, ""
        if slot.cancelled_at is not None:
            if _staff_covered(notice, slot.cancelled_at):
                return subject, ""
            return subject, f"{type_lbl}: CANCELLED\n{_when(slot)}\n\n"
        if _staff_covered(notice, _left_at([slot], recipient.id)):
            return subject, ""
        out = f"{type_lbl}: YOU ARE NO LONGER ON THIS BOOKING\n{_when(slot)}\n"
        if notice.note:
            out += f"  {notice.note}\n"
        return subject, out + "\n"

    if role == "booker":
        hours = slot.booker_hours
    else:
        hours = next((p.hours for p in slot.partners
                      if p.member_id == recipient.id and p.withdrawn_at is None), None)
    out = f"{type_lbl}:\n"
    if slot.booking_type_key in _PARTICIPANT_BOOKING_TYPES:
        out += f"  Players:   {_names(_slot_player_names(slot))}\n"
    words = _hours_words(slot, hours)
    out += _when(slot) + (f" - {words}" if words else "") + "\n\n"
    return subject, out


def _section(notice, recipient):
    """(subject, lines) for one notice; the lines are '' when there is nothing
    to tell."""
    if notice.slot_id:
        return _slot_section(notice, recipient)
    from app.email import _slot_opponent_names, _slot_player_names
    key = _key_of(notice)
    label = f"{notice.category} {notice.fmt}".strip() or "Competition"
    head = f"Competition: {label}"

    began = notice.first_at - _ALREADY_TOLD_MARGIN
    every = sorted([s for s in _subject_slots(key, live_only=False) if _not_started(s)],
                   key=lambda s: (s.date, s.session_time))
    if not every:
        # No booking under this key at all: the match is under another name
        # now, or long past. Nothing to say.
        return label, ""
    live = [s for s in every if s.cancelled_at is None]
    slots = [s for s in live if _role(s, recipient.id)]
    # Dates still on offer that this person was named on when the sitting began
    # and is not named on now — a player who cannot make one of three dates.
    dropped = [s for s in live if not _role(s, recipient.id) and _on_slot_at(s, recipient.id, began)]

    def mark(status):
        return "PROVISIONAL" if status == "provisional" else "CONFIRMED"

    # Who changed the people on the match. Left off a new booking the booker
    # has just made, where the players line already says whose it is.
    by = ""
    if notice.changed_by_id and (notice.already_told or notice.changed_by_id != notice.booker_id):
        changer = Member.query.get(notice.changed_by_id)
        if changer:
            by = f"  Changed by {changer.display_name}\n"

    def teams(slot):
        opponents = _slot_opponent_names(slot)
        return (f"  Players:   {_names(_slot_player_names(slot))}\n"
                + (f"  Opponents: {_names(opponents)}\n" if opponents else ""))

    if not slots:
        if not _tell_when_gone(notice):
            return label, ""   # booked and withdrawn inside the quiet period
        if live:
            if _staff_covered(notice, _left_at(live, recipient.id)):
                return label, ""
            # Off the match, which goes on without them: show it as it now is.
            shown = dropped or live
            return label, (f"{head} - YOU ARE NO LONGER NAMED ON THIS MATCH\n" + teams(shown[0])
                           + "".join(_when(s) + "\n" for s in shown) + by + "\n")
        # Nothing of the match is left. The dates are those cancelled in this
        # sitting that the person was on.
        gone = [s for s in every if s.cancelled_at is not None
                and _naive(s.cancelled_at) >= began and _on_slot_at(s, recipient.id, began)
                and not _staff_covered(notice, s.cancelled_at)]
        if not gone and notice.staff_told_at is not None:
            return label, ""
        return label, (f"{head} - CANCELLED\n" + (teams(gone[0]) if gone else "")
                       + "".join(_when(s) + "\n" for s in gone) + "\n")

    mixed = len({s.status for s in slots}) > 1
    # The players are set out once, as most of the dates have them (the earliest
    # of those dates on a tie); a date that differs is flagged below. Who is on
    # each side, not the order: a copied booking can store the same people in
    # another order.
    def team_of(slot):
        return (sorted(_slot_player_names(slot)), sorted(_slot_opponent_names(slot)))
    usual = max(slots, key=lambda s: sum(team_of(o) == team_of(s) for o in slots))
    first = team_of(usual)
    out = head + ("" if mixed else f" - {mark(slots[0].status)}") + "\n" + teams(usual)
    for s in sorted(slots + dropped, key=lambda s: (s.date, s.session_time)):
        line = _when(s)
        if s in dropped:
            line += " - YOU ARE NO LONGER NAMED ON THIS DATE"
        else:
            if mixed:
                line += f" - {mark(s.status)}"
            # A date with a substitute. Rare, so it is flagged rather than set out.
            if team_of(s) != first:
                line += " - NOTE YOUR PLAYERS ARE DIFFERENT"
            # Singles: the marker is arranged for one date, so it sits on the
            # date's line. The booker is reminded once the date is confirmed.
            if s.marker_name:
                line += f" - Marker: {s.marker_name}"
            elif (s.status == "confirmed" and recipient.id == notice.booker_id
                  and len(_slot_player_names(s)) == 1 and _is_singles(notice)):
                line += " - MARKER STILL TO BE ARRANGED"
        out += line + "\n"
    return label, out + by + "\n"


def _is_singles(notice):
    from app.models import CompetitionType
    ct = CompetitionType.query.filter_by(category=notice.category, format=notice.fmt).first()
    return bool(ct and ct.team_size == 1)


def _compose(recipient, notices):
    """(subject, body) for one person, or None when no notice has anything to say."""
    from app.email import _booking_url
    found = [(subject, text) for subject, text in (_section(n, recipient) for n in notices) if text]
    if not found:
        return None
    short = current_app.config["APP_CONFIG"].get("CLUB_SHORT_NAME", "")
    yours = f"Your {short} bookings" if short else "Your bookings"
    subject = (f"Booking update — {found[0][0]}" if len(found) == 1
               else f"Booking update — {len(found)} bookings")
    body = (
        f"Hello {recipient.name},\n\n"
        f"{yours} as follows have been updated:\n\n"
        + "".join(text for _subject, text in found)
        + f'For a full schedule of your bookings see "My Bookings" at {_booking_url()}\n'
        "or on the kiosk at the club.\n"
    )
    return subject, body


def flush_due(limit=None, everything=False):
    """Send the combined email for every person whose quiet period has passed.

    All of a person's notices go together, and are due when none of them has
    changed for the quiet period, or the oldest has waited the maximum.
    everything=True sends whatever is waiting regardless (the daily job's
    backstop). Returns the number of emails sent.

    The notices are deleted and committed BEFORE the email goes, so two workers
    polling at once cannot both send it. The delete claims only rows exactly as
    they were read for the email: a row another worker has taken, or one a new
    change has touched since (hold() moves last_at), makes the claim short, and
    then nothing is deleted and that person waits for the next flush with the
    change included. Each person is read afresh, and one person's failure is
    logged and the rest still go; the daily run then raises at the end so its
    failure email names it.
    """
    from app.email import send_email
    now = _now()
    quiet = timedelta(minutes=quiet_minutes())
    longest = timedelta(minutes=max_wait_minutes())

    def due(notices):
        last = max(n.last_at for n in notices)
        first = min(n.first_at for n in notices)
        return everything or now - last >= quiet or now - first >= longest

    order = []
    for (rid,) in (db.session.query(BookingNotice.recipient_id)
                   .order_by(BookingNotice.first_at).all()):
        if rid not in order:
            order.append(rid)

    sent = 0
    failed = []
    for recipient_id in order:
        if limit is not None and sent >= limit:
            break
        try:
            notices = (BookingNotice.query.filter_by(recipient_id=recipient_id)
                       .order_by(BookingNotice.first_at).all())
            if not notices or not due(notices):
                continue
            recipient = Member.query.get(recipient_id)
            message = None
            if recipient and recipient.active and recipient.email:
                message = _compose(recipient, notices)
            read = [(n.id, n.last_at) for n in notices]
            claimed = sum(
                BookingNotice.query.filter(BookingNotice.id == nid,
                                           BookingNotice.last_at == last)
                .delete(synchronize_session=False)
                for nid, last in read)
            if claimed != len(read):
                db.session.rollback()   # taken or changed meanwhile: the next flush
                continue
            db.session.commit()
            if message is None:
                continue                # nothing to say
            send_email(recipient.email, message[0], message[1])
            sent += 1
        except Exception as e:
            db.session.rollback()
            failed.append(recipient_id)
            current_app.logger.error(
                f"Held booking email for member {recipient_id} not sent: {e}")
    if failed and everything:
        raise RuntimeError(f"held booking emails failed for {len(failed)} member(s): "
                           + ", ".join(str(i) for i in failed))
    return sent


# A worker looks for due notices at most this often, however many polls it serves.
_CHECK_EVERY_SECONDS = 60
_last_check = None


def flush_on_poll():
    """Called from the grid poll: send what is due, cheaply and never raising.

    The kiosk and every open page poll every 30 seconds, which is what stands in
    for a scheduler. Six emails at most per call (one triples match), so a poll is not held long;
    the rest go on the next one.
    """
    global _last_check
    try:
        now = _now()
        if _last_check is not None and (now - _last_check).total_seconds() < _CHECK_EVERY_SECONDS:
            return
        _last_check = now
        if BookingNotice.query.first() is None:
            return
        flush_due(limit=6)
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Held booking email flush failed: {e}")
