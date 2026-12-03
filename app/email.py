# app/email.py — outbound email via the configured provider.
#
# All email goes through send_email(). Provider is selected by EMAIL_PROVIDER
# in secrets.toml: "sendgrid", "brevo", "postmark", or "debug".
# The debug provider prints to the terminal and sends nothing — used in development.
# Switching provider requires only a secrets.toml change and restart; no code changes.
#
# Higher-level helpers (send_booking_confirmation etc.) compose message bodies
# and call send_email(). Email failures are logged but never abort a booking action.

import requests
from flask import current_app


def _club_name():
    return current_app.config["APP_CONFIG"]["CLUB_NAME"]


def _booking_url():
    return current_app.config["APP_CONFIG"]["BOOKING_URL"]


def _proxy_line(slot):
    """Return a 'Booked by' footer line for staff-created bookings, or ''."""
    if slot.created_by_role != "staff":
        return ""
    if slot.created_by_steward_id:
        from app.models import Steward
        steward = Steward.query.get(slot.created_by_steward_id)
        if steward:
            email_part = f" <{steward.email}>" if steward.email else ""
            return f"Booked by steward: {steward.name}{email_part}"
    cfg = current_app.config["APP_CONFIG"]
    name  = cfg.get("ADMIN_NAME", "")
    email = cfg.get("EMAIL_FROM", "")
    email_part = f" <{email}>" if email else ""
    return f"Booked by admin: {name}{email_part}" if name else "Booked by admin"


def alert_recipient(cfg):
    """Where operational alerts go: ALERT_EMAIL if set, else ADMIN_EMAIL.

    ADMIN_EMAIL answers "who is the admin" — it is the login identity checked at
    the sign-in screen. Alerting is a different question: "who should be told when
    something breaks". (Member-facing contact lines are a third question again,
    and always show EMAIL_FROM — the one address members are told to whitelist.) They were the same value until deliverability forced them
    apart, and conflating them meant the only way to redirect alerts was to change
    the admin's login — a credential written into the break-glass documents and
    the club's offline copy.

    Kept separate so the alert address can be pointed at whatever actually
    receives reliably, without touching anything anyone signs in with.
    """
    return (cfg.get("ALERT_EMAIL") or "").strip() or cfg.get("ADMIN_EMAIL", "")


def mask_address(address):
    """Reduce an email address to something safe to write into a log file.

         member@example.com  ->  m***@example.com

    The log is a TimedRotatingFileHandler keeping thirty days, so logging
    recipients in full meant thirty days of the membership's email addresses
    sitting in plain files on the server -- a copy of personal data that nothing
    in the retention design accounts for and that no member consented to.

    Not reduced to nothing, because the log has a job. Keeping the domain is
    what makes "every address at one provider stopped arriving" visible, which
    is a real failure mode here: the club's forwarding refuses senders on a
    blocklist and Postmark sends from shared rotating IPs. Keeping the first
    character is enough to confirm which of two members a line refers to while
    investigating one report. Both together do not identify anyone from the log
    alone, which is the property that matters.
    """
    address = (address or "").strip()
    if not address:
        return "(no address)"
    local, at, domain = address.partition("@")
    if not at:
        return f"{local[:1]}***"        # not an address; do not echo it back
    return f"{local[:1]}***@{domain}"


def send_email(to_address, subject, body_text):
    """Send a plain-text email via the configured provider.

    Silently skips if to_address is empty or None (e.g. deceased members).
    Logs and swallows errors so a failing email never aborts a booking action.
    """
    if not to_address:
        return

    cfg = current_app.config["APP_CONFIG"]
    provider  = cfg["EMAIL_PROVIDER"]
    from_addr = cfg.get("EMAIL_FROM", "")
    from_name = cfg.get("EMAIL_FROM_NAME", "")
    # RFC-5322 friendly form: 'Display Name <address@example.com>'
    from_display = f"{from_name} <{from_addr}>" if from_name and from_addr else from_addr

    if provider == "debug":
        print(f"\n--- DEBUG EMAIL ---")
        print(f"To:      {to_address}")
        print(f"From:    {from_display}")
        print(f"Subject: {subject}")
        print(body_text)
        print(f"-------------------\n")
        current_app.logger.info(f"Email (debug): {subject!r}")
        return

    api_key = cfg["EMAIL_API_KEY"]

    if provider == "sendgrid":
        url     = "https://api.sendgrid.com/v3/mail/send"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        from_obj = {"email": from_addr}
        if from_name:
            from_obj["name"] = from_name
        payload = {
            "personalizations": [{"to": [{"email": to_address}]}],
            "from": from_obj,
            "subject": subject,
            "content": [{"type": "text/plain", "value": body_text}],
        }
    elif provider == "brevo":
        url     = "https://api.brevo.com/v3/smtp/email"
        headers = {"api-key": api_key, "Content-Type": "application/json"}
        sender_obj = {"email": from_addr}
        if from_name:
            sender_obj["name"] = from_name
        payload = {
            "sender":      sender_obj,
            "to":          [{"email": to_address}],
            "subject":     subject,
            "textContent": body_text,
        }
    elif provider == "postmark":
        url     = "https://api.postmarkapp.com/email"
        headers = {
            "X-Postmark-Server-Token": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {
            "From":     from_display,
            "To":       to_address,
            "Subject":  subject,
            "TextBody": body_text,
        }
    else:
        current_app.logger.error(f"Unknown EMAIL_PROVIDER: {provider}")
        return

    try:
        # 4 s, not 10: send is synchronous in-request, so on a provider brownout
        # during a launch burst every send would otherwise hold a worker the full
        # 10 s (a multi-recipient pool action = one hold per recipient), making the
        # whole site appear down. 4 s bounds the worst case. Failures are swallowed
        # below — a dead provider never blocks a booking.
        resp = requests.post(url, headers=headers, json=payload, timeout=4)
        resp.raise_for_status()
        current_app.logger.info(f"Email sent ({provider}): {mask_address(to_address)} {subject!r}")
    except Exception as e:
        current_app.logger.error(f"Email send failed ({provider}): {subject!r} — {e}")


# ---------------------------------------------------------------------------
# Slot summary helper
# ---------------------------------------------------------------------------

def _hours_note(slot, hours):
    """A sentence on the hour this person plays, or '' when the slot asks nobody.

    hours is the value stored for them (SlotPartner.hours / Slot.booker_hours).
    """
    from app import hours as hours_mod
    from app.main.routes import _format_session_time
    mode = slot.booking_type_hour_choice
    t1 = _format_session_time(slot.session_time)
    t2 = _format_session_time(slot.session_time + 100)
    if mode == hours_mod.ONE_HOUR:
        if hours == hours_mod.FIRST:
            return f"You are down to play hour 1 only, starting at {t1}.\n\n"
        if hours == hours_mod.SECOND:
            return f"You are down to play hour 2 only, starting at {t2}.\n\n"
        return "You are down to play for one hour only.\n\n" if hours == hours_mod.ONE else ""
    if mode != hours_mod.FIRST_SECOND:
        return ""
    if hours == hours_mod.SECOND:
        return f"You are playing one game in hour 2, starting at {t2}.\n\n"
    if hours == hours_mod.FIRST:
        return f"You are playing one game in hour 1, starting at {t1}.\n\n"
    return (
        f"You asked for two games. Your first game is in hour 1, starting at {t1}. "
        "A second game in hour 2 depends on how many people join, and goes to those "
        "who joined first. The list on the booking system shows (h1) beside your name "
        "while you have one game, and no mark when you have two.\n\n"
    )


def _held(recipient, slot, note=None, since=None, changed=False):
    """True when this email is not to be sent now: the person will be told about
    the booking in one combined email once the changes have stopped.

    Bookings made or changed by a member only — see app/digest.py, which also
    says what is never held. Every send function a member's own action can
    reach asks this first; one that does not simply sends at once.
    """
    from app import digest
    return digest.hold(recipient, slot, note, since, changed)


def _slot_summary(slot):
    """Return a brief human-readable slot description for email subjects/bodies."""
    from app.main.routes import _format_session_time
    date_str = slot.date.strftime("%-d %B %Y")
    time_str = _format_session_time(slot.session_time)
    # A pool event names no rink: its members belong to the event, not to the
    # anchor slot they hang off, and the event's rinks are added, dropped and
    # re-drawn as people join and leave.
    if _is_pool_slot(slot):
        base = f"{time_str}, {date_str}"
    else:
        base = f"Rink {slot.rink.number}, {time_str}, {date_str}"
    return base + " (double session)" if slot.is_double_session else base


def _in_date_order(slots):
    """A list of bookings as an email lists them: by date, then session, then rink."""
    return sorted(slots, key=lambda s: (s.date, s.session_time, s.rink.number if s.rink else 0))


def _is_pool_slot(slot):
    """True for a rink of a pool event — the same test the booking routes use."""
    bt_cfg = current_app.config["APP_CONFIG"]["BOOKING_TYPES"].get(slot.booking_type_key, {})
    return bool(bt_cfg.get("pool_booking")) and slot.batch_id is not None


def _booking_type_label(slot):
    """Return the booking type line for email bodies, including competition detail."""
    if slot.booking_type_key == "competition":
        cat = slot.competition_category or ""
        fmt = slot.competition_format or ""
        comp = f"{cat} {fmt}".strip()
        return f"Competition: {comp}" if comp else slot.booking_type_display_name
    return slot.booking_type_display_name


def _staff_actor(name, role):
    """Display a staff actor as 'Name (Role)', collapsing to just 'Name' when the
    two would duplicate (e.g. the admin user, whose name is 'Admin')."""
    if (name or "").strip().lower() == (role or "").strip().lower():
        return name
    return f"{name} ({role})"


# ---------------------------------------------------------------------------
# Booking notifications
# ---------------------------------------------------------------------------

_PARTICIPANT_BOOKING_TYPES = {"competition", "rollup", "reserved"}


def _slot_player_names(slot):
    """Booker + active partners (members named; visitors shown as 'Visitor')."""
    names = [slot.member.name] if slot.member else []
    for sp in (slot.partners or []):
        if sp.withdrawn_at is not None:
            continue
        if sp.partner_type == "visitor":
            names.append("Visitor")
        elif sp.member:
            names.append(sp.member.name)
    return names


def _slot_opponent_names(slot):
    return [o.member.name for o in (slot.opponents or []) if o.removed_at is None and o.member]


def _provisional_disclaimer(slot, actor_name):
    """Paragraph explaining provisional status to a participant (partner/opponent).

    Branches on whether the booking is part of an *open* provisional group
    (i.e. has at least one active sibling):
      - Grouped: 'one will be confirmed, others cancelled' wording.
      - Lone:    'will later be confirmed' wording.

    Returns '' when the slot is not provisional. Trailing blank line included
    so callers can drop it straight into a body without extra spacing logic.
    """
    if slot.status != "provisional":
        return ""
    has_active_siblings = False
    if slot.slot_group_id:
        from app.models import Slot
        has_active_siblings = Slot.query.filter(
            Slot.slot_group_id == slot.slot_group_id,
            Slot.id != slot.id,
            Slot.cancelled_at.is_(None),
        ).first() is not None
    if has_active_siblings:
        return (
            f"This booking is provisional. {actor_name} will later confirm one of "
            f"the bookings for this competition; the others will be cancelled. You "
            f"will receive another email to let you know which were confirmed and "
            f"which were cancelled.\n\n"
        )
    return (
        f"This booking is provisional. {actor_name} will later confirm it. "
        f"You will receive another email when that happens.\n\n"
    )


def _incomplete_disclaimer(slot, actor_name):
    """Paragraph noting that a competition booking still has partners to be named.

    Returns '' for non-competition slots or when the team is complete.
    """
    from app.booking.routes import _slot_partners_missing
    n = _slot_partners_missing(slot)
    if n == 0:
        return ""
    word = "partner" if n == 1 else "partners"
    return (
        f"This booking has {n} {word} still to be named. {actor_name} can add "
        f"them by editing the booking.\n\n"
    )


def _details_block(slot, players=None, opponents=None, include_slot=True):
    """Return the indented booking-detail lines for email bodies.

    Format with both teams (competition):
      Rink 3, 9:30am, 1 May 2026

      Competition: National Mens Pairs
      Players:   Alice Green, Bob White
      Opponents: Carol Black, David Brown

    Players line is included for competition, rollup, and reserved bookings.
    Opponents line is included for competition bookings when any are named.
    Pool/league/match/etc. show only the type after the slot summary.

    players / opponents — explicit overrides; otherwise derived from the slot.
    include_slot=False omits the rink/time/date line (used by the move email,
    which shows From/To above the rest of the details).
    """
    bt = slot.booking_type_key
    detail_lines = [f"  {_booking_type_label(slot)}"]

    if bt in _PARTICIPANT_BOOKING_TYPES:
        player_names = [p.name for p in players] if players is not None else _slot_player_names(slot)
        if bt == "competition":
            opponent_names = [o.name for o in opponents] if opponents is not None else _slot_opponent_names(slot)
        else:
            opponent_names = []

        if player_names and opponent_names:
            detail_lines.append("  Players:   " + ", ".join(player_names))
            detail_lines.append("  Opponents: " + ", ".join(opponent_names))
        elif player_names:
            detail_lines.append("  Players: " + ", ".join(player_names))
        elif opponent_names:
            detail_lines.append("  Opponents: " + ", ".join(opponent_names))

    if bt == "competition" and slot.marker_name:
        detail_lines.append("  Marker:    " + slot.marker_name)

    details = "\n".join(detail_lines)
    if include_slot:
        return f"  {_slot_summary(slot)}\n\n{details}"
    return details


def send_provisional_booking_confirmation(member, slot, players=None):
    """Confirmation to the booker that a provisional competition booking has been saved."""
    if not member.email:
        return
    if _held(member, slot):
        return
    proxy = _proxy_line(slot)
    if slot.slot_group_id:
        booker_note = (
            "This booking is provisional. When you have made all the provisional "
            "bookings for this match, agree a time with your opponent and then tap "
            "one of the bookings to confirm it. Your other provisional bookings for "
            "the same competition will be cancelled automatically.\n\n"
        )
    else:
        booker_note = (
            "This booking is provisional. Tap it to confirm once you are ready — the "
            "rink remains held in the meantime.\n\n"
        )
    body = (
        f"Hello {member.name},\n\n"
        f"Your provisional booking has been saved:\n\n"
        f"{_details_block(slot, players)}\n\n"
        f"{booker_note}"
        f"{_incomplete_disclaimer(slot, 'You')}"
        f"You can view and manage your bookings at {_booking_url()}\n\n"
        + (f"{proxy}\n\n" if proxy else "")
        + _club_name()
    )
    send_email(member.email, f"Provisional booking — {_slot_summary(slot)}", body)


def send_provisional_partner_notification(partner, slot, booker, players=None):
    """Notification to a named partner that a provisional competition booking includes them."""
    if not partner.email:
        return
    if _held(partner, slot):
        return
    body = (
        f"Hello {partner.name},\n\n"
        f"{booker.name} has booked the following and named you as a partner:\n\n"
        f"{_details_block(slot, players)}\n\n"
        f"{_provisional_disclaimer(slot, booker.name)}"
        f"{_incomplete_disclaimer(slot, booker.name)}"
        f"You can view your bookings at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(partner.email, f"Provisional booking — {_slot_summary(slot)}", body)


def send_booking_confirmation(member, slot, players=None):
    """Confirmation to the member who created or is named in a confirmed booking."""
    if not member.email:
        return
    if _held(member, slot):
        return
    proxy = _proxy_line(slot)
    body = (
        f"Hello {member.name},\n\n"
        f"You have booked the following:\n\n"
        f"{_details_block(slot, players)}\n\n"
        f"{_incomplete_disclaimer(slot, 'You')}"
        f"You can view and manage your booking at {_booking_url()}\n\n"
        + (f"{proxy}\n\n" if proxy else "")
        + _club_name()
    )
    send_email(member.email, f"Booking made — {_slot_summary(slot)}", body)


def send_cancellation_confirmation(member, slot):
    """Confirmation to the member who cancelled their own booking."""
    if not member.email:
        return
    if _held(member, slot):
        return
    summary = _slot_summary(slot)
    body = (
        f"Hello {member.name},\n\n"
        f"Your booking has been cancelled:\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        + _club_name()
    )
    send_email(member.email, f"Booking cancelled — {summary}", body)


def send_rollup_join_to_booker(booker, joiner, slot):
    """Notify rollup booker that a member has joined their slot."""
    if not booker.email:
        return
    if _held(booker, slot):
        return
    summary = _slot_summary(slot)
    body = (
        f"Hello {booker.name},\n\n"
        f"{joiner.name} has joined your Roll-up:\n\n"
        f"  {summary}\n\n"
        + _club_name()
    )
    send_email(booker.email, f"Player joined your Roll-up — {summary}", body)


def send_partner_left_to_booker(booker, leaver, slot, removed_by_name=None,
                                removed_by_role=None, removed_by_email=None):
    """Notify the owner of a booking that one of its players is no longer on it.

    Type-neutral, and deliberately so. This used to be roll-up only, both in the
    wording and at the one place that called it, so a named partner who dropped
    out of a competition or a reserved rink left the booker to find out at the
    green. The booker is the person who has to replace them, and on a competition
    is the only person who can.

    removed_by_* are set when staff took the player off rather than the player
    leaving of their own accord — the booker is then reading about somebody
    else's decision and needs to know whose.
    """
    if not booker.email:
        return
    if _held(booker, slot, changed=True):
        return
    summary = _slot_summary(slot)
    # "booking" is not padding: two of the display names that reach here are
    # adjectives ("Reserved", "Other"), and "left your Reserved" is not English.
    type_lbl = f"{slot.booking_type_display_name} booking"
    if removed_by_name:
        contact = f" — {removed_by_email}" if removed_by_email else ""
        opening = (
            f"{leaver.name} has been removed from your {type_lbl} by "
            f"{_staff_actor(removed_by_name, removed_by_role)}{contact}:"
        )
    else:
        opening = f"{leaver.name} has left your {type_lbl}:"
    # Competition teams are named by the booker and nobody else can fill the gap,
    # so say plainly that the booking is now short. It is a prompt, not a refusal:
    # an incomplete team is normal club practice and nothing acts on it.
    incomplete_line = (
        "Your competition booking is now incomplete — please name another partner "
        "or contact the club.\n\n"
        if slot.booking_type_key == "competition" else ""
    )
    body = (
        f"Hello {booker.name},\n\n"
        f"{opening}\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        f"{incomplete_line}"
        + _club_name()
    )
    subject = (
        f"Player removed from your {type_lbl}" if removed_by_name
        else f"Player left your {type_lbl}"
    )
    send_email(booker.email, f"{subject} — {summary}", body)


def send_rollup_handed_over(new_owner, slot, previous_owner):
    """Notify a member that a roll-up's organiser has handed it over to them."""
    # The outgoing organiser first, whether or not the new one has an email:
    # once the roll-up is the new owner's, nothing on it shows that they were
    # ever its booker and had been told of it.
    _held(previous_owner, slot, since=slot.created_at)
    if not new_owner.email:
        return
    if _held(new_owner, slot):
        return
    summary = _slot_summary(slot)
    # "close it" only where the club lets an organiser close a roll-up; the same
    # setting, read the same way, that hides the Close button and refuses the
    # request (booking/routes.py, rollup_close).
    close_allowed = (
        current_app.config["APP_CONFIG"]["SETTINGS"]
        .get("rollup", {}).get("rollup_close_allowed", True)
    )
    actions = (
        "add or remove players, close it, or cancel it" if close_allowed
        else "add or remove players, or cancel it"
    )
    body = (
        f"Hello {new_owner.name},\n\n"
        f"{previous_owner.name} has left this Roll-up and handed it over to you — "
        f"you are now the organiser:\n\n"
        f"  {summary}\n\n"
        f"You can manage it ({actions}) at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(new_owner.email, f"You're now the organiser of a Roll-up — {summary}", body)


def send_join_confirmation(member, slot, added_by_name=None, added_by_role=None, hours=None):
    """Confirmation to a member who joined a rollup or ladder slot.

    When staff signed the member up on their behalf, pass added_by_name/role so
    the email says who did it — the member did not join anything themselves and
    would otherwise have no way to tell where the entry came from.
    """
    if not member.email:
        return
    if _held(member, slot):
        return
    summary = _slot_summary(slot)
    if added_by_name:
        opening = (
            f"{_staff_actor(added_by_name, added_by_role)} has added you to a "
            f"{slot.booking_type_display_name}:"
        )
    else:
        opening = f"You have joined a {slot.booking_type_display_name}:"
    body = (
        f"Hello {member.name},\n\n"
        f"{opening}\n\n"
        f"  {summary}\n\n"
        f"{_hours_note(slot, hours)}"
        f"You can view and manage your booking at {_booking_url()}\n\n"
        + _club_name()
    )
    subject = ("Added to" if added_by_name else "Joined")
    send_email(member.email, f"{subject} {slot.booking_type_display_name} — {summary}", body)


def send_leave_confirmation(member, slot):
    """Confirmation to a member who left a rollup or ladder slot."""
    if not member.email:
        return
    if _held(member, slot):
        return
    summary = _slot_summary(slot)
    body = (
        f"Hello {member.name},\n\n"
        f"You have left a {slot.booking_type_display_name}:\n\n"
        f"  {summary}\n\n"
        + _club_name()
    )
    send_email(member.email, f"Left {slot.booking_type_display_name} — {summary}", body)


def send_provisional_group_confirmed(member, confirmed_slot, cancelled_slots):
    """Consolidated email when member confirms a provisional group booking."""
    if not member.email:
        return
    if _held(member, confirmed_slot):
        return
    confirmed_summary = _slot_summary(confirmed_slot)
    cancelled_lines = "\n".join(f"  {_slot_summary(s)}" for s in _in_date_order(cancelled_slots))
    body = (
        f"Hello {member.name},\n\n"
        f"Your competition booking has been confirmed:\n\n"
        f"{_details_block(confirmed_slot)}\n\n"
        f"The following provisional bookings in your group have been cancelled:\n\n"
        f"{cancelled_lines}\n\n"
        + _club_name()
    )
    send_email(member.email, f"Competition confirmed — {confirmed_summary}", body)


def send_provisional_group_confirmed_participant(participant, booker, confirmed_slot, cancelled_slots, role):
    """Consolidated email to a partner or opponent when a provisional group booking is confirmed.

    role — "partner" or "opponent" (controls the opening line wording).
    """
    if not participant.email:
        return
    if _held(participant, confirmed_slot):
        return
    confirmed_summary = _slot_summary(confirmed_slot)
    cancelled_lines = "\n".join(f"  {_slot_summary(s)}" for s in _in_date_order(cancelled_slots)) if cancelled_slots else ""
    role_line = (
        f"A competition booking that named you as a {role} has been confirmed by {booker.name}:"
    )
    body = (
        f"Hello {participant.name},\n\n"
        f"{role_line}\n\n"
        f"{_details_block(confirmed_slot)}\n\n"
        + (
            f"The following provisional bookings in this group have been cancelled:\n\n"
            f"{cancelled_lines}\n\n"
            if cancelled_lines else ""
        )
        + _club_name()
    )
    send_email(participant.email, f"Competition confirmed — {confirmed_summary}", body)


def send_partner_added_notification(partner, slot, booker, hours=None):
    """Notification to a named partner in a rollup or reserved booking."""
    if not partner.email:
        return
    if _held(partner, slot, changed=True):
        return
    summary = _slot_summary(slot)
    body = (
        f"Hello {partner.name},\n\n"
        f"{booker.name} has named you as a partner in a booking:\n\n"
        f"{_details_block(slot)}\n\n"
        f"{_hours_note(slot, hours)}"
        f"{_provisional_disclaimer(slot, booker.name)}"
        f"{_incomplete_disclaimer(slot, booker.name)}"
        f"You can view your bookings at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(partner.email, f"Partner booking — {summary}", body)


def send_partner_removed_notification(partner, slot, booker, actor_name=None, actor_role=None):
    """Notify a named partner that they have been removed from a booking.

    When staff edit a booking they don't own, pass actor_name/actor_role so the
    email attributes the change to the staff member (e.g. "Admin") rather than to
    the booker who owns the slot.
    """
    if not partner.email:
        return
    if _held(partner, slot, changed=True):
        return
    summary = _slot_summary(slot)
    actor = _staff_actor(actor_name, actor_role) if actor_name else booker.name
    body = (
        f"Hello {partner.name},\n\n"
        f"{actor} has updated a booking and you are no longer listed as a partner:\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        + _club_name()
    )
    send_email(partner.email, f"Partner removed — {summary}", body)


def send_rollup_partner_removed(partner, slot, booker, reason):
    """Notify a rollup member that the booker has removed them, including the reason."""
    if not partner.email:
        return
    told = f"{booker.name} has removed you from this Roll-up."
    if _held(partner, slot, told + (f" Reason: {reason}" if reason else "")):
        return
    summary = _slot_summary(slot)
    # Omit the reason line entirely when none was given — stating "no reason"
    # tends to inflame.
    reason_line = f"Reason: {reason}\n\n" if reason else ""
    body = (
        f"Hello {partner.name},\n\n"
        f"{booker.name} has removed you from a Roll-up:\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        f"{reason_line}"
        + _club_name()
    )
    send_email(partner.email, f"Removed from Roll-up — {summary}", body)


def send_partner_removed_to_booker(booker, partner_name, slot, incomplete=False):
    """Notify a booking owner that a named partner has been removed because that
    partner's membership ended (member-sync deactivation)."""
    if not booker.email:
        return
    summary = _slot_summary(slot)
    incomplete_line = (
        "Your competition booking is now incomplete — please add another partner "
        "or contact the club.\n\n"
        if incomplete else ""
    )
    body = (
        f"Hello {booker.name},\n\n"
        f"{partner_name} is no longer a club member and has been removed as a named "
        f"partner from your booking:\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        f"{incomplete_line}"
        + _club_name()
    )
    send_email(booker.email, f"Partner removed — {summary}", body)


def send_account_deactivated(member_name, member_email, reason):
    """Advisory to a member whose booking account has been deactivated via member
    sync (cancelled or no-longer-eligible category). Never sent for deceased."""
    if not member_email:
        return
    if reason == "cannot_book":
        why = "your membership category no longer permits booking"
    else:
        why = "your club membership has ended"
    body = (
        f"Hello {member_name},\n\n"
        f"Your bowls booking account has been deactivated because {why}. "
        f"Any future bookings you had have been cancelled.\n\n"
        f"If you think this is a mistake, please contact the club.\n\n"
        + _club_name()
    )
    send_email(member_email, "Booking account deactivated", body)


def send_slot_cancelled_to_participant(member, slot, cancelled_by_name=None, cancelled_by_role=None, cancelled_by_email=None, reason=None):
    """Notify a participant that a slot they were in has been cancelled."""
    if not member.email:
        return
    if _held(member, slot):
        return
    summary = _slot_summary(slot)
    reason_line = f"Reason: {reason}\n\n" if reason else ""
    if cancelled_by_name:
        contact = f" — {cancelled_by_email}" if cancelled_by_email else ""
        by_line = f"Cancelled by: {_staff_actor(cancelled_by_name, cancelled_by_role)}{contact}.\n\n"
    else:
        by_line = ""
    body = (
        f"Hello {member.name},\n\n"
        f"A booking you were part of has been cancelled:\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        f"{reason_line}"
        f"Please contact the club if you have any questions.\n\n"
        f"{by_line}"
        + _club_name()
    )
    send_email(member.email, f"Booking cancelled — {summary}", body)


def send_participant_removed_by_staff(member, slot, removed_by_name=None, removed_by_role=None, removed_by_email=None, reason=None):
    """Notify a member that staff have removed them from a booking/event that is
    itself continuing (as opposed to a full cancellation)."""
    if not member.email:
        return
    _held(member, slot)   # staff: sent at once; marks any waiting notice as told
    summary = _slot_summary(slot)
    reason_line = f"Reason: {reason}\n\n" if reason else ""
    if removed_by_name:
        contact = f" — {removed_by_email}" if removed_by_email else ""
        by_line = f"Removed by: {_staff_actor(removed_by_name, removed_by_role)}{contact}.\n\n"
    else:
        by_line = ""
    body = (
        f"Hello {member.name},\n\n"
        f"You have been removed from a booking:\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        f"{reason_line}"
        f"The booking itself is still going ahead. Please contact the club if you have any questions.\n\n"
        f"{by_line}"
        + _club_name()
    )
    send_email(member.email, f"Removed from booking — {summary}", body)


# ---------------------------------------------------------------------------
# Late finish notifications
# ---------------------------------------------------------------------------

def send_late_finish_evening_notice(day, session_time, rinks, notice_days):
    """Tell the chief steward that an evening has started or stopped finishing late.

    Sent by app.booking.late_finish after a commit, never from a route. rinks is
    how many rinks run late now; 0 means the evening no longer finishes late.
    """
    from app.main.routes import _format_session_time
    cfg = current_app.config["APP_CONFIG"]
    steward_email = cfg["SETTINGS"].get("late_finish", {}).get("chief_steward_email", "")
    if not steward_email:
        return
    when = f"{_format_session_time(session_time)}, {day.strftime('%A %-d %B %Y')}"
    if rinks:
        subject = f"Late finish — {when}"
        lead_in = (
            f"The {when} session will now finish late: a double session starts in "
            f"the last session of the day.\n\n"
            f"  Rinks finishing late: {rinks}"
        )
    else:
        subject = f"No late finish now — {when}"
        lead_in = (
            f"The {when} session no longer finishes late: its last late finish has "
            f"been cancelled or changed."
        )
    window = "today" if notice_days == 1 else f"the next {notice_days} days (today included)"
    body = (
        f"{lead_in}\n\n"
        f"You are emailed only when an evening in {window} starts or stops "
        f"finishing late. Further ahead, the hourglass on the grid shows it.\n\n"
        + _club_name()
    )
    send_email(steward_email, subject, body)


def _provisional_auto_cancel():
    """False when [provisional] provisional_auto_cancel is switched off."""
    return current_app.config["APP_CONFIG"]["SETTINGS"].get("provisional", {}).get(
        "provisional_auto_cancel", True)


def send_provisional_deadline_reminder(member, group_slots, deadline_at):
    """Reminder to a member that their provisional booking confirmation deadline has passed."""
    if not member.email or not group_slots:
        return
    sample = group_slots[0]
    cat = sample.competition_category or ""
    fmt = sample.competition_format or ""
    comp = f"{cat} — {fmt}".strip(" —")
    slot_lines = "\n".join(f"  {_slot_summary(s)}" for s in _in_date_order(group_slots))
    if not _provisional_auto_cancel():
        body = (
            f"Hello {member.name},\n\n"
            f"Your provisional booking for {comp} has not been confirmed. "
            f"Please confirm the date you will play as soon as possible. "
            f"The rinks on your other dates are held until you do, and other "
            f"members cannot book them.\n\n"
            f"Provisional bookings:\n\n"
            f"{slot_lines}\n\n"
            f"To confirm, please log in and choose the date you will play. "
            f"When you confirm, your other provisional bookings for this competition "
            f"are cancelled automatically.\n\n"
            f"You can confirm your booking at {_booking_url()}\n\n"
            + _club_name()
        )
        send_email(member.email, f"Action needed: please confirm your provisional booking — {comp}", body)
        return
    body = (
        f"Hello {member.name},\n\n"
        f"This is a reminder that your provisional booking for {comp} needs attention. "
        f"Please confirm one of your provisional dates as soon as possible — "
        f"any unconfirmed slot will be automatically cancelled two days before its session.\n\n"
        f"Provisional bookings:\n\n"
        f"{slot_lines}\n\n"
        f"To keep one of these bookings, please log in and confirm it. "
        f"When you confirm, any other provisional bookings for this competition "
        f"will be cancelled automatically.\n\n"
        f"You can confirm your booking at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(member.email, f"Action needed: please confirm your provisional booking — {comp}", body)


def send_provisional_pre_cancel_warning(member, group_slots):
    """Urgent warning that a provisional slot will be auto-cancelled in approximately 2 days."""
    if not member.email or not group_slots:
        return
    sample = group_slots[0]
    cat = sample.competition_category or ""
    fmt = sample.competition_format or ""
    comp = f"{cat} — {fmt}".strip(" —")
    slot_lines = "\n".join(f"  {_slot_summary(s)}" for s in _in_date_order(group_slots))
    if not _provisional_auto_cancel():
        body = (
            f"Hello {member.name},\n\n"
            f"Your provisional booking for {comp} is still not confirmed, and the "
            f"first date is now only a few days away. Please log in and confirm the "
            f"date you will play, or cancel the dates you do not need.\n\n"
            f"Provisional bookings:\n\n"
            f"{slot_lines}\n\n"
            f"When you confirm, your other provisional bookings for this competition "
            f"are cancelled automatically.\n\n"
            f"You can confirm your booking at {_booking_url()}\n\n"
            + _club_name()
        )
        send_email(member.email, f"Reminder: your provisional booking is still not confirmed — {comp}", body)
        return
    body = (
        f"Hello {member.name},\n\n"
        f"Urgent: one or more of your provisional bookings for {comp} will be automatically "
        f"cancelled in approximately two days if not confirmed.\n\n"
        f"Provisional bookings:\n\n"
        f"{slot_lines}\n\n"
        f"Please log in and confirm one of these bookings immediately. "
        f"When you confirm, any other provisional bookings for this competition "
        f"will be cancelled automatically.\n\n"
        f"You can confirm your booking at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(member.email, f"Urgent: provisional booking will be cancelled in 2 days — {comp}", body)


def send_provisional_admin_notification(member, group_slots, trigger):
    """Notify admin that a provisional booking needs attention."""
    cfg = current_app.config["APP_CONFIG"]
    admin_email = alert_recipient(cfg)
    if not admin_email or not group_slots:
        return
    sample = group_slots[0]
    cat = sample.competition_category or ""
    fmt = sample.competition_format or ""
    comp = f"{cat} — {fmt}".strip(" —")
    slot_lines = "\n".join(f"  {member.name} — {_slot_summary(s)}" for s in _in_date_order(group_slots))
    if trigger == "deadline":
        subject = f"Provisional booking needs attention — {member.name} — {comp}"
        note = "The confirmation deadline has passed and the booking is now shown amber in slot management."
    elif not _provisional_auto_cancel():
        subject = f"Provisional booking still not confirmed — {member.name} — {comp}"
        note = ("The first of these dates is a few days away. Auto-cancel is switched off, so "
                "these stay on the grid as provisional until the member confirms or staff cancel them.")
    else:
        subject = f"Urgent: provisional booking cancellation imminent — {member.name} — {comp}"
        note = "One or more slots will be automatically cancelled in approximately two days."
    body = (
        f"A provisional booking by {member.name} requires attention.\n\n"
        f"{note}\n\n"
        f"Provisional bookings:\n\n"
        f"{slot_lines}\n\n"
        + _club_name()
    )
    send_email(admin_email, subject, body)


def send_provisional_group_cancelled(member, cancelled_slots):
    """Consolidated email when provisional slots are auto-cancelled at the 2-day threshold."""
    if not member.email or not cancelled_slots:
        return
    sample = cancelled_slots[0]
    cat = sample.competition_category or ""
    fmt = sample.competition_format or ""
    comp = f"{cat} — {fmt}".strip(" —")
    slot_lines = "\n".join(f"  {_slot_summary(s)}" for s in _in_date_order(cancelled_slots))
    body = (
        f"Hello {member.name},\n\n"
        f"The following provisional bookings for {comp} have been automatically cancelled "
        f"because they reached the two-day threshold without being confirmed:\n\n"
        f"{slot_lines}\n\n"
        f"If you still wish to play, please make a new booking "
        f"(at {_booking_url()})\n"
        f"or if there are exceptional circumstances you can contact bookings admin "
        f"who will try to help.\n\n"
        + _club_name()
    )
    send_email(member.email, f"Provisional bookings cancelled — {comp}", body)



def send_opponent_removed_notification(opponent, slot, removed_by_name):
    """Notify a member that they are no longer listed as an opponent on a competition booking."""
    if not opponent.email:
        return
    if _held(opponent, slot, changed=True):
        return
    summary = _slot_summary(slot)
    body = (
        f"Hello {opponent.name},\n\n"
        f"{removed_by_name} has updated a competition booking and you are no longer "
        f"listed as an opponent:\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        + _club_name()
    )
    send_email(opponent.email, f"Opponent removed — {summary}", body)


def send_booking_edit_confirmation(booker, slot):
    """Confirmation to the booker that they have updated their own booking."""
    if not booker.email:
        return
    if _held(booker, slot, changed=True):
        return
    summary = _slot_summary(slot)
    provisional_note = (
        "This booking is provisional.\n\n"
        if slot.status == "provisional" else ""
    )
    body = (
        f"Hello {booker.name},\n\n"
        f"Your booking has been updated:\n\n"
        f"{_details_block(slot)}\n\n"
        f"{provisional_note}"
        f"{_incomplete_disclaimer(slot, 'You')}"
        f"You can view and manage your booking at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(booker.email, f"Booking updated — {summary}", body)


def send_booking_modified_by_staff(booker, slot, modified_by_name, modified_by_role):
    """Notify the booker that staff have modified their booking."""
    if not booker.email:
        return
    summary = _slot_summary(slot)
    provisional_note = (
        "This booking is provisional.\n\n"
        if slot.status == "provisional" else ""
    )
    body = (
        f"Hello {booker.name},\n\n"
        f"{_staff_actor(modified_by_name, modified_by_role)} has modified your booking:\n\n"
        f"{_details_block(slot)}\n\n"
        f"{provisional_note}"
        f"{_incomplete_disclaimer(slot, 'You')}"
        f"If anything looks wrong, please contact a steward.\n\n"
        + _club_name()
    )
    send_email(booker.email, f"Booking modified — {summary}", body)


def send_slot_moved_notification(recipient, slot, old_rink_number, old_session_time, old_date, moved_by_name, moved_by_role, role_label):
    """Notify a participant (booker, partner, or opponent) that a slot has been moved by staff.

    role_label — short descriptor for context: "your booking", "a booking you are a partner in",
    or "a competition booking that named you as an opponent".
    """
    if not recipient.email:
        return
    from app.main.routes import _format_session_time
    old_date_str = old_date.strftime("%-d %B %Y")
    old_time_str = _format_session_time(old_session_time)
    old_rink = "" if _is_pool_slot(slot) else f"Rink {old_rink_number}, "
    body = (
        f"Hello {recipient.name},\n\n"
        f"{_staff_actor(moved_by_name, moved_by_role)} has moved {role_label}:\n\n"
        f"  From: {old_rink}{old_time_str}, {old_date_str}\n"
        f"  To:   {_slot_summary(slot)}\n\n"
        f"{_details_block(slot, include_slot=False)}\n\n"
        f"You can view your bookings at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(recipient.email, f"Booking moved — {_slot_summary(slot)}", body)


def send_slot_reinstated(recipient, slot, reinstated_by_name, reinstated_by_role, role_label,
                         reinstated_by_email=None, made_provisional=()):
    """Notify a participant (booker, partner, or opponent) that a cancelled booking
    has been reinstated by staff, possibly at a new rink/session/date.

    role_label — short descriptor: "your booking", "a booking you are a partner in",
    or "a competition booking that named you as an opponent".
    made_provisional — the booker's confirmed bookings for the same competition
    that the reinstate turned provisional (booker's email only).
    """
    if not recipient.email:
        return
    summary = _slot_summary(slot)
    contact = f" — {reinstated_by_email}" if reinstated_by_email else ""
    provisional_note = (
        "This booking is provisional.\n\n"
        if slot.status == "provisional" else ""
    )
    if made_provisional:
        lines = "\n".join("  " + _slot_summary(s) for s in _in_date_order(made_provisional))
        provisional_note += (
            "Your confirmed booking for this competition is now provisional too, "
            "as the dates are alternatives for one match:\n\n"
            if len(made_provisional) == 1 else
            "Your confirmed bookings for this competition are now provisional too, "
            "as the dates are alternatives for one match:\n\n"
        ) + lines + "\n\nConfirm the date the match will be played.\n\n"
    body = (
        f"Hello {recipient.name},\n\n"
        f"{_staff_actor(reinstated_by_name, reinstated_by_role)} has reinstated {role_label}:\n\n"
        f"{_details_block(slot)}\n\n"
        f"{provisional_note}"
        f"{_incomplete_disclaimer(slot, recipient.name)}"
        f"You can view your bookings at {_booking_url()}\n\n"
        f"Reinstated by: {_staff_actor(reinstated_by_name, reinstated_by_role)}{contact}.\n\n"
        + _club_name()
    )
    send_email(recipient.email, f"Booking reinstated — {summary}", body)


def send_players_changed(recipient, slot, changed_by_name):
    """Tell someone still named on a competition booking that its players or
    opponents have changed.

    The person added or removed and the booker have emails of their own. This is
    for everybody else on the booking, whose last email listed the people as
    they were.
    """
    if not recipient.email:
        return
    if _held(recipient, slot, changed=True):
        return
    summary = _slot_summary(slot)
    body = (
        f"Hello {recipient.name},\n\n"
        f"{changed_by_name} has changed the players or opponents on a booking you are named on. "
        f"It now stands as follows:\n\n"
        f"{_details_block(slot)}\n\n"
        f"You can view your bookings at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(recipient.email, f"Players changed — {summary}", body)


def send_opponent_added_to_booker(booker, opponent, slot, added_by_name):
    """Notify the booker that someone else has added an opponent to their booking."""
    if not booker.email:
        return
    if _held(booker, slot, changed=True):
        return
    summary = _slot_summary(slot)
    provisional_note = (
        "This booking is provisional.\n\n"
        if slot.status == "provisional" else ""
    )
    body = (
        f"Hello {booker.name},\n\n"
        f"{added_by_name} has added {opponent.name} as an opponent in your competition booking:\n\n"
        f"{_details_block(slot)}\n\n"
        f"{provisional_note}"
        + _club_name()
    )
    send_email(booker.email, f"Opponent added — {summary}", body)


def send_opponent_removed_to_booker(booker, opponent, slot, removed_by_name):
    """Notify the booker that someone else has removed an opponent from their booking."""
    if not booker.email:
        return
    if _held(booker, slot, changed=True):
        return
    summary = _slot_summary(slot)
    body = (
        f"Hello {booker.name},\n\n"
        f"{removed_by_name} has removed {opponent.name} as an opponent from your competition booking:\n\n"
        f"{_details_block(slot)}\n\n"
        + _club_name()
    )
    send_email(booker.email, f"Opponent removed — {summary}", body)


def send_opponent_added_notification(opponent, slots, added_by_name):
    """Notify a member that they have been named as an opponent on competition booking(s).

    slots — list of Slot objects (one per booking in the provisional group, or [slot] for a
    single booking).
    """
    if not opponent.email:
        return
    if _held(opponent, slots[0] if slots else None, changed=True):
        return
    if len(slots) == 1:
        slot = slots[0]
        booking_lines = _details_block(slot)
        subject = f"Named as opponent — {_slot_summary(slot)}"
    else:
        booking_lines = "\n\n".join(_details_block(s) for s in _in_date_order(slots))
        subject = f"Named as opponent — {_booking_type_label(slots[0])} ({len(slots)} bookings)"
    # Any provisional slot represents the booking group/status the opponent should
    # be told about; pick one as the representative for the disclaimer.
    representative = next((s for s in slots if s.status == "provisional"), None)
    provisional_note = _provisional_disclaimer(representative, added_by_name) if representative else ""
    body = (
        f"Hello {opponent.name},\n\n"
        f"{added_by_name} has named you as an opponent in a competition booking:\n\n"
        f"{booking_lines}\n\n"
        f"{provisional_note}"
        f"You can view your bookings at {_booking_url()}\n\n"
        + _club_name()
    )
    send_email(opponent.email, subject, body)


def send_staff_cancellation(member, slot, cancelled_by_name, cancelled_by_role, cancelled_by_email=None, reason=None):
    """Notify a member that their booking was cancelled by staff."""
    if not member.email:
        return
    _held(member, slot)   # staff: sent at once; marks any waiting notice as told
    summary = _slot_summary(slot)
    contact = f" — {cancelled_by_email}" if cancelled_by_email else ""
    reason_line = f"Reason: {reason}\n\n" if reason else ""
    body = (
        f"Hello {member.name},\n\n"
        f"Your booking has been cancelled by a staff member:\n\n"
        f"  {_booking_type_label(slot)}\n"
        f"  {summary}\n\n"
        f"{reason_line}"
        f"Please contact the club if you have any questions.\n\n"
        f"Cancelled by: {_staff_actor(cancelled_by_name, cancelled_by_role)}{contact}.\n\n"
        + _club_name()
    )
    send_email(member.email, f"Booking cancelled — {summary}", body)
