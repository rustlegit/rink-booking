# app/rollup_budget.py — the roll-up reduction budget.
#
# A roll-up's maximum defaults to the baseline (6). Raising it is always free.
# Lowering it withholds places no other member can take, and the places
# withheld below the baseline are drawn from a per-session budget:
#
#   cost of a roll-up  = baseline - max_players        (never below 0)
#   free rinks         = active rinks - rinks held by anything that is not a
#                        roll-up (league, competition, match, pool events,
#                        Other, Closed, ...)
#   session budget     = reduction_budget[free rinks - 1]   (0 when none free)
#   budget left        = session budget - cost of every roll-up already there
#
# Roll-ups are left out of "free rinks" because they are what the budget
# governs: counting them would shrink the allowance with every ordinary roll-up
# booked, so it would reward booking early rather than measure how busy the
# session is with club fixtures.
#
# The rule acts only when a maximum is set or LOWERED. A maximum already on a
# slot is never re-judged: fixtures booked later can leave a session over
# budget, and that is not a reason to refuse a note edit or a raise.

from app.models import Rink, Slot

MIN_ROLLUP_MAX = 2


def _settings():
    from flask import current_app
    cfg = current_app.config["APP_CONFIG"]["SETTINGS"]["rollup"]
    return cfg["reduction_baseline"], cfg["reduction_budget"]


def baseline() -> int:
    return _settings()[0]


def reduction_cost(max_players, base=None) -> int:
    """Places a roll-up capped at max_players withholds below the baseline."""
    base = baseline() if base is None else base
    return max(0, base - (max_players or base))


def budget_left_from_slots(slots, active_rink_ids, exclude_slot_id=None) -> int:
    """Budget left in ONE session, given every live slot in it.

    exclude_slot_id leaves one roll-up's own cost out, which is what an edit
    needs: the question there is what that booking may be changed to, given
    everyone else. May be negative when later fixtures shrank the session.
    """
    base, row = _settings()
    live = [s for s in slots if s.cancelled_at is None and s.rink_id in active_rink_ids]
    held = {s.rink_id for s in live if s.booking_type_key != "rollup"}
    free = len(active_rink_ids) - len(held)
    budget = row[min(free, len(row)) - 1] if free >= 1 else 0
    spent = sum(reduction_cost(s.max_players, base) for s in live
                if s.booking_type_key == "rollup" and s.id != exclude_slot_id)
    return budget - spent


def budget_left(slot_date, session_time, exclude_slot_id=None) -> int:
    """Budget left in a session, read from the database."""
    active = {r.id for r in Rink.query.filter_by(active=True).all()}
    slots = Slot.query.filter(
        Slot.date == slot_date,
        Slot.session_time == session_time,
        Slot.cancelled_at.is_(None),
    ).all()
    return budget_left_from_slots(slots, active, exclude_slot_id)


def within_budget(max_players, left) -> bool:
    # A maximum that withholds nothing is never refused, even where roll-ups
    # already there have left the session over budget (left < 0).
    cost = reduction_cost(max_players)
    return cost == 0 or cost <= left


BUDGET_REFUSAL = "That maximum is no longer available for this session — please choose again."
