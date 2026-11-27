# app/hours.py — playing for part of a session.
#
# A session is two hours and a slot is one rink for one session; neither changes.
# What a booking type may allow is for a PERSON on the slot to say which part of
# the session they play. The type's rule is `hour_choice` in booking_types.toml,
# snapshotted onto the slot as booking_type_hour_choice:
#
#   none          nobody is asked (every type but the two below)
#   one_hour      roll-up. A person may be marked as playing one hour only, and
#                 says which: hour 1 or hour 2. It is a label for the steward's
#                 fee and for knowing when to turn up, nothing else: the rink
#                 still holds max_players PEOPLE, so a one-hour player counts as
#                 one, and no hour has a limit of its own.
#   first_second  ladder. A session is two one-hour singles games. A joiner picks
#                 "2 games if space permits", "only 1 game in hour 1" or "only
#                 1 game in hour 2". Each hour holds half the event's places.
#                 The first two take an hour-1 place and the third an hour-2
#                 place, so everyone knows when to turn up. Hour-2 places nobody
#                 has taken go, as second games, to the "2 games" people in the
#                 order they joined — and are lost again, last joiner first, as
#                 hour-2 people join. Nobody plays twice until all play once.
#
# The choice is stored per person: SlotPartner.hours, and Slot.booker_hours for a
# roll-up's booker, who is not a SlotPartner.

from app.models import SlotPartner

NONE         = "none"
ONE_HOUR     = "one_hour"
FIRST_SECOND = "first_second"
MODES        = (NONE, ONE_HOUR, FIRST_SECOND)

ONE    = "one"       # roll-up marked one hour only before 8 Nov 2026, hour not said
FIRST  = "first"     # ladder: only one game, in hour 1. Roll-up: hour 1 only
SECOND = "second"    # ladder: only one game, in hour 2. Roll-up: hour 2 only
ROLLUP_HOURS = (ONE, FIRST, SECOND)
# A ladder participant with hours NULL asked for two games. That is also what
# anyone who joined before the choice existed is taken to want.


_ROLLUP_MARKS = {ONE: "(1h)", FIRST: "(h1)", SECOND: "(h2)"}


def suffix(slot, hours):
    """The mark printed after a name on the steward's daily sheet: 'J Smith(h1)'.

    Roll-up only: '(h1)' or '(h2)', or '(1h)' for a mark made before the hour
    was asked. A ladder prints no mark: the sheet is made early on the day and
    who has a second game can still change, so the steward reads it off the
    screen before the session.
    """
    if slot.booking_type_hour_choice != ONE_HOUR:
        return ""
    return _ROLLUP_MARKS.get(hours, "")


def parse_ladder_choice(value):
    """Return (hours, ok) for a ladder joiner's answer. 'both' stores as None.

    ok is False when no valid answer was given — the choice is required, there
    is no default.
    """
    if value == "both":
        return None, True
    if value in (FIRST, SECOND):
        return value, True
    return None, False


def per_hour_places(rinks, max_players):
    """Places in EACH hour of a ladder spread over this many rinks."""
    return rinks * (max_players // 2)


def hour_counts(anchor_id):
    """(hour 1, hour 2) — the places taken outright in each hour of a ladder.

    Hour 1 is everyone but the hour-2 people. Second games are not counted: they
    use whatever hour 2 has left and give way to anyone joining it.
    """
    rows = SlotPartner.query.filter(
        SlotPartner.slot_id == anchor_id,
        SlotPartner.withdrawn_at.is_(None),
    ).all()
    second = sum(1 for r in rows if r.hours == SECOND)
    return len(rows) - second, second


def ladder_marks(partners, rinks, max_players):
    """Map SlotPartner id -> the mark shown after the name on screen.

    '(h1)' or '(h2)' for someone playing one game, '' for someone playing two.
    A "2 games" person beyond the spare hour-2 places is playing one game in
    hour 1 as things stand, and is marked so.
    """
    spare = per_hour_places(rinks, max_players) - sum(1 for p in partners if p.hours == SECOND)
    marks = {}
    for p in sorted(partners, key=lambda p: (p.joined_at, p.id)):
        if p.hours == SECOND:
            marks[p.id] = "(h2)"
        elif p.hours == FIRST or spare <= 0:
            marks[p.id] = "(h1)"
        else:
            marks[p.id] = ""
            spare -= 1
    return marks


def ladder_joined_note(hours, mark, t1, t2, name=None):
    """What a person has just been given on joining a ladder, said on screen.

    hours is their stored choice and mark their mark as the list now stands
    (see ladder_marks); t1 and t2 are the two start times. name is given when
    staff added them, and the note is then about that member.
    """
    you  = f"{name} has" if name else "You have"
    your = f"{name}'s" if name else "Your"
    if hours == SECOND:
        return f"{your} game is in hour 2, starting at {t2}."
    if hours == FIRST:
        return f"{your} game is in hour 1, starting at {t1}."
    if mark:
        return (f"{you} one game so far, in hour 1, starting at {t1}. No second game is "
                "free at the moment. Second games, if available, go to those who joined "
                "earliest, and the list shows (h1) beside the name until there is one.")
    return (f"{you} two games as things stand: hour 1 at {t1} and hour 2 at {t2}. "
            "The second game depends on how many people join; the list shows (h1) "
            "beside the name if it is lost.")


def my_bookings_note(slot, member_id, partners, rinks, max_players, t2):
    """The few words My Bookings shows about this member's own part of a slot.

    '' when the slot asks nobody, or the member plays the whole session on a
    roll-up. partners are the slot's active SlotPartner rows; rinks and
    max_players matter only to a ladder, t2 (hour 2's start time) to both.
    """
    mode = slot.booking_type_hour_choice
    mine = next((p for p in partners if p.member_id == member_id), None)
    if mode == ONE_HOUR:
        own = slot.booker_hours if slot.member_id == member_id else (mine.hours if mine else None)
        if own == FIRST:
            return "hour 1 only"
        if own == SECOND:
            return f"hour 2 only, at {t2}"
        return "one hour only" if own == ONE else ""
    if mode != FIRST_SECOND or mine is None:
        return ""
    if mine.hours == SECOND:
        return f"1 game, in hour 2 at {t2}"
    if mine.hours == FIRST:
        return "1 game, in hour 1"
    if ladder_marks(partners, rinks, max_players).get(mine.id):
        return "1 game so far, in hour 1"
    return "2 games as things stand"
