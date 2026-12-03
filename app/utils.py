# app/utils.py — shared utility functions used throughout the application.
#
# get_today() must be used everywhere a date representing "today" is needed.
# Never call date.today() directly — always use get_today() instead.
# This allows the development date to be fixed via fake_today in config/dev.toml,
# keeping CSV test data and seed data valid regardless of when the code runs.
# A grep for date.today() in the codebase should return nothing; any occurrence
# is a bug.

from datetime import date, datetime, time, timedelta, timezone
from flask import current_app, request, session

SESSION_STEWARD_PIN_VERIFIED_AT   = "steward_pin_verified_at"
SESSION_STEWARD_ID_ELEVATED       = "steward_id_elevated"
SESSION_KIOSK_MEMBER_ID           = "kiosk_member_id"
# Set only when a steward elevates via PIN at the shared kiosk (no logged-in
# user). Scopes that elevation so it cannot reach the staff panel pages (K3).
SESSION_STEWARD_ELEVATED_AT_KIOSK = "steward_elevated_at_kiosk"
# Absolute expiry fixed at PIN entry. Activity refreshes the grace window but
# never past this, so no elevation can outlive a shift on a busy kiosk (K2).
SESSION_STEWARD_HARD_EXPIRES_AT   = "steward_hard_expires_at"

# Keyword → team size mapping.
# Search is case-insensitive and word-boundary aware, so "Pairs" matches
# "Novice Pairs", "Open Pairs", "Pairs (O60)", etc.
_TEAM_SIZE_KEYWORDS = {
    "singles": 1,
    "pairs":   2,
    "triples": 3,
    "fours":   4,
    "rink":    4,   # "Rink" is the traditional bowls term for a team of four
}


def derive_team_size(format_name: str) -> int:
    """Derive team size from a competition format name using keyword search.

    Returns the team size (1–4) if a recognised discipline keyword is found,
    or 2 (pairs) as a conservative default.

    Examples:
        "Singles"        → 1
        "Novice Pairs"   → 2
        "O60 Triples"    → 3
        "Fours"          → 4
    """
    lower = format_name.lower()
    for keyword, size in _TEAM_SIZE_KEYWORDS.items():
        if keyword in lower:
            return size
    return 2  # default: pairs


def surname_sort_key(name):
    """Sort key that orders a display name by surname, then forename.

    A member's name is stored as a single string ("Pat Steward"), so ordering a
    list by that column is effectively ordering it by forename. Take the last
    whitespace-separated word as the surname and whatever precedes it as the
    forename, both case-folded so the order does not depend on capitalisation.
    """
    parts = (name or "").split()
    if not parts:
        return ("", "")
    return (parts[-1].casefold(), " ".join(parts[:-1]).casefold())


def get_today() -> date:
    """Return today's date, or a fixed date if fake_today is set in dev.toml.

    The override is active when config/dev.toml contains:
        [dev]
        fake_today = "2026-02-01"

    In production, dev.toml is never present and this function always returns
    the real date.
    """
    override = current_app.config["APP_CONFIG"].get("FAKE_TODAY", "")
    if override:
        return date.fromisoformat(override)
    return date.today()


def now_local() -> datetime:
    """Return the current time as a timezone-aware datetime in the club's local
    timezone (config [club] timezone, default Europe/London).

    Stored datetimes are always UTC; use this only for things the user sees,
    such as the timestamp in a downloaded file name.
    """
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(_local_tz_name()))


def club_clock() -> tuple[date, int]:
    """The club's date, and the minutes since its midnight.

    Both come from one reading of the club's wall clock. get_today() is the
    server's date, which is UTC: in summer, between midnight and 1am, it is
    still yesterday, and its date must not be paired with the club's time.
    fake_today replaces the date and leaves the time of day real.
    """
    now = now_local()
    fake = current_app.config["APP_CONFIG"].get("FAKE_TODAY", "")
    today = date.fromisoformat(fake) if fake else now.date()
    return today, now.hour * 60 + now.minute


def session_started(slot_date, session_time) -> bool:
    """Has this session started, by the club's clock?"""
    today, now_mins = club_clock()
    if slot_date != today:
        return slot_date < today
    h, m = divmod(session_time, 100)
    return now_mins >= h * 60 + m


def _local_tz_name() -> str:
    """The club's IANA timezone name, falling back outside an app context."""
    tz_name = "Europe/London"
    try:
        tz_name = current_app.config["APP_CONFIG"].get("TIMEZONE") or tz_name
    except Exception:
        pass
    return tz_name


def to_local(dt):
    """Convert a stored datetime to the club's local timezone for display.

    Stored datetimes are naive UTC — write_audit() and friends build an aware
    UTC value which SQLAlchemy strips of its tzinfo on the way into the naive
    column. So UTC must be re-attached before converting; without it
    astimezone() would read the value as already-local and the conversion would
    be a silent no-op, which looks exactly like working code.
    """
    if dt is None:
        return None
    from zoneinfo import ZoneInfo
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo(_local_tz_name()))


def local_day_bounds(from_date, to_date):
    """Return (start, end) naive-UTC datetimes spanning from_date..to_date as
    LOCAL days, inclusive.

    Filtering stored UTC timestamps by UTC midnight puts anything a member did
    between local midnight and the UTC offset on the wrong day — under BST an
    00:30 booking is stored as 23:30 the previous day, so a steward looking at
    "today" would not find it. Naive to match how the column is stored, so the
    comparison never depends on how the driver treats an aware bind value.
    """
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(_local_tz_name())
    start = datetime.combine(from_date, time.min, tzinfo=tz)
    end   = datetime.combine(to_date,   time.max, tzinfo=tz)
    return (start.astimezone(timezone.utc).replace(tzinfo=None),
            end.astimezone(timezone.utc).replace(tzinfo=None))


def resolve_booking_horizon(bt_cfg: dict) -> int:
    """Effective member booking horizon (days) for a booking type.

    A type's own booking_horizon_days applies; 0 or missing means the club
    default (default_booking_horizon_days in club_settings.toml, which config.py
    requires).
    Both the grid's type-selector gating and the server-side booking check
    must resolve the horizon through this one function so they cannot diverge.
    Staff exemption is the caller's concern.
    """
    return bt_cfg.get("booking_horizon_days") or (
        current_app.config["APP_CONFIG"]["SETTINGS"]["booking"]["default_booking_horizon_days"]
    )


def get_rink_capacity() -> int:
    """Max bowlers that physically fit on one rink (rink_capacity in
    club_settings.toml [booking]).

    A CREATE-TIME bound only. It sets the cap snapshotted onto a new Reserved
    slot and bounds the maximum a member may choose for a new Roll-up. It must
    NOT be consulted about a slot that already exists: that slot carries its own
    frozen max_players, and comparing an existing booking against today's
    configuration is what made a booking larger than a lowered setting refuse
    every edit — including an edit that changed no player at all. Both the grid
    template's RINK_CAPACITY constant and the server-side create checks resolve
    the capacity through this one function so they cannot diverge.

    The 8 below cannot be reached. config.py requires rink_capacity to be an
    integer of at least 2 and exits if it is missing or invalid, so the app does
    not start without one; the default is kept only so this reads as a total
    function. Do not treat it as a supported fallback — another club trimming
    its configuration should get the startup refusal, not a silent 8 on rinks
    that hold six.
    """
    return (
        current_app.config["APP_CONFIG"]["SETTINGS"]
        .get("booking", {})
        .get("rink_capacity", 8)
    )


def get_staff_pin_grace_minutes() -> int:
    """Return the steward PIN grace period in minutes from config."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["staff"]["staff_pin_grace_minutes"]


def get_staff_pin_max_elevation_minutes() -> int:
    """Return the absolute ceiling (minutes from PIN entry) beyond which a steward
    elevation can never be refreshed, however much activity occurs. Defaults to 30
    if unset."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["staff"].get("staff_pin_max_elevation_minutes", 30)


def get_staff_pin_max_failures() -> int:
    """Failed PIN attempts for one steward before that steward enters cooldown."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["staff"].get("staff_pin_max_failures", 5)


def get_staff_pin_cooldown_minutes() -> int:
    """Length of the PIN cooldown window, and the window failures are counted over."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["staff"].get("staff_pin_cooldown_minutes", 15)


def get_staff_pin_max_failures_per_ip() -> int:
    """Failed PIN attempts from one IP, across all stewards, before that IP is refused."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["staff"].get("staff_pin_max_failures_per_ip", 15)


def get_pin_attempt_retention_days() -> int:
    """Days of pin_attempt, kiosk_pin_attempt, auth_code_attempt and
    login_attempt history kept before the daily task prunes them. One setting
    covers all four: same kind of audit trail, and no reason for them to diverge."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["staff"].get("pin_attempt_retention_days", 60)


def get_pending_upload_retention_hours() -> int:
    """Hours a pending upload awaiting admin review is kept before the daily
    task discards it as abandoned. Long enough that no genuine review sitting is
    ever at risk; short enough that a forgotten one does not block tomorrow."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("data", {}).get("pending_upload_retention_hours", 24)


def get_deactivation_report_retention_days() -> int:
    """Days a downloadable member-deactivation record is kept before the daily
    task deletes it. Long enough to survive an interrupted or refused download;
    short enough that members' names and bookings do not sit on the server."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("data", {}).get("deactivation_report_retention_days", 7)


def get_slot_retention_days() -> int:
    """Days a past slot is kept before the daily task deletes it.

    Zero means never delete. The default here is 0 rather than the 30 the
    requirements document quotes, so that a missing setting cannot start
    destroying bookings on its own.
    """
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("data", {}).get("slot_retention_days", 0)


def get_kiosk_pin_max_failures() -> int:
    """Failed kiosk PIN attempts for one member before that member enters cooldown."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["kiosk"].get("kiosk_pin_max_failures", 5)


def get_kiosk_pin_cooldown_minutes() -> int:
    """Length of the kiosk PIN cooldown window, and the window failures are counted over."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["kiosk"].get("kiosk_pin_cooldown_minutes", 15)


def get_kiosk_pin_max_failures_per_ip() -> int:
    """Failed kiosk identify attempts from one IP, across all members, before that
    IP is refused."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["kiosk"].get("kiosk_pin_max_failures_per_ip", 25)


def get_kiosk_card_probe_max_per_ip() -> int:
    """Card numbers tried from one IP, hit or miss, before that IP is refused.
    Counts attempts to resolve a card number, not credential failures — see the
    [kiosk] block in system_settings.toml."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"]["kiosk"].get("kiosk_card_probe_max_per_ip", 60)


def get_auth_code_max_failures() -> int:
    """Failed activation/reset code entries for one member before cooldown."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("auth", {}).get("auth_code_max_failures", 5)


def get_auth_code_cooldown_minutes() -> int:
    """Length of the code cooldown window, and the window failures are counted over."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("auth", {}).get("auth_code_cooldown_minutes", 15)


def get_auth_code_max_failures_per_ip() -> int:
    """Failed code entries from one IP, across all members, before that IP is refused."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("auth", {}).get("auth_code_max_failures_per_ip", 30)


def get_login_max_failures() -> int:
    """Wrong passwords for one account (a member, or the admin) before cooldown."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("auth", {}).get("login_max_failures", 5)


def get_login_max_failures_per_ip() -> int:
    """Wrong passwords from one IP, across all accounts, before that IP is refused."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("auth", {}).get("login_max_failures_per_ip", 200)


def get_login_cooldown_minutes() -> int:
    """Length of the login cooldown, and the window failures are counted over.
    The admin unlock uses the same window."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("auth", {}).get("login_cooldown_minutes", 15)


def get_admin_unlock_max_failures() -> int:
    """Wrong admin PINs at /staff/unlock before the admin is logged out and the
    unlock is refused for the rest of the window."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("auth", {}).get("admin_unlock_max_failures", 5)


def get_log_retention_days() -> int:
    """Days of application log files kept before the daily task deletes them."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("diagnostics", {}).get("log_retention_days", 30)


def get_auth_code_resend_cooldown_minutes() -> int:
    """Minutes after sending a code before a repeat request sends another email.
    Guards the request side, not the guessing side — see the [auth] block in
    system_settings.toml."""
    cfg = current_app.config["APP_CONFIG"]
    return cfg["SETTINGS"].get("auth", {}).get("auth_code_resend_cooldown_minutes", 2)


def get_client_ip() -> str | None:
    """Source IP for the current request, as reported by the proxy in front of us.

    X-Forwarded-For is set by PythonAnywhere's nginx, so remote_addr alone would
    be the proxy on production. Takes the LAST entry and falls back to
    remote_addr in development, where there is no proxy and no header.

    The last entry is the one nginx appended, so a client cannot forge it.
    Anything to its left was supplied by the caller. Measured against the live
    site on 27 Jul 2026 from the PA access log (the address here is a stand-in): a plain request arrives as
    "203.0.113.7", and `-H "X-Forwarded-For: 192.0.2.1"` arrives as
    "192.0.2.1, 203.0.113.7" — one appended hop, and it is the true client.

    This previously took the FIRST entry, which meant any caller could choose
    what this returned by sending the header themselves. That made the per-IP
    PIN gates evadable and, more seriously, let anyone past `_kiosk_ip_allowed()`
    in main/routes.py, which uses this signal as an authorisation boundary.

    ⚠ Correct for a single trusted proxy that appends. If the site ever moves off
    PythonAnywhere, re-measure before assuming the last entry is still the
    client: behind two proxies it would be the inner one's address instead.
    """
    xff = request.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",")[-1].strip() or None
    return request.remote_addr or None


def clear_steward_elevation() -> None:
    """Drop every session key that grants or scopes steward PIN elevation.

    Used at every point elevation must end: kiosk page load, member identify,
    member abandon, steward drop, and logout. Kept in one place so a new key can
    never be added and forgotten at one of the several clear sites."""
    for key in (SESSION_STEWARD_PIN_VERIFIED_AT, SESSION_STEWARD_ID_ELEVATED,
                SESSION_STEWARD_ELEVATED_AT_KIOSK, SESSION_STEWARD_HARD_EXPIRES_AT):
        session.pop(key, None)


def steward_elevation_remaining_ms() -> int:
    """Return milliseconds remaining in the current steward PIN elevation, or 0.

    Elevation is bound to the steward who entered their PIN, not merely to the
    browser session. It is valid only for an anonymous session (the shared
    kiosk, where nobody is logged in) or for the authenticated member who owns
    the elevated steward record. This prevents a different user who logs in on
    the same device/session from inheriting the previous steward's privileges.
    """
    verified_at_str = session.get(SESSION_STEWARD_PIN_VERIFIED_AT)
    if not verified_at_str:
        return 0

    # The steward must still be an active steward: deactivating one ends any
    # elevation they hold. A logged-in user may only use an elevation that
    # belongs to them; an anonymous session only one made at the kiosk (a
    # member-steward's own-phone elevation whose login has since ended is
    # anonymous too, and holds nothing).
    from flask_login import current_user
    from app.models import Steward
    elevated_id = session.get(SESSION_STEWARD_ID_ELEVATED)
    steward = Steward.query.get(elevated_id) if elevated_id else None
    if not steward or not steward.active:
        return 0
    if current_user.is_authenticated:
        if steward.member_id != getattr(current_user, "id", None):
            return 0
    elif not session.get(SESSION_STEWARD_ELEVATED_AT_KIOSK):
        return 0

    try:
        verified_at = datetime.fromisoformat(verified_at_str).replace(tzinfo=timezone.utc)
        expires_at = verified_at + timedelta(minutes=get_staff_pin_grace_minutes())
        # Absolute ceiling from PIN entry (K2): the grace window can be refreshed
        # by activity, but never beyond this, so elevation cannot be kept alive
        # indefinitely by a queue of members booking at a busy kiosk.
        hard_str = session.get(SESSION_STEWARD_HARD_EXPIRES_AT)
        if hard_str:
            hard_expires = datetime.fromisoformat(hard_str).replace(tzinfo=timezone.utc)
            expires_at = min(expires_at, hard_expires)
        remaining = (expires_at - datetime.now(timezone.utc)).total_seconds() * 1000
        return max(0, int(remaining))
    except (ValueError, AttributeError):
        return 0


def steward_elevation_lapsed() -> bool:
    """True when this session held a steward PIN elevation and it has run out.

    Separates the two things a 401 can mean, so the browser can name the
    credential that brings the person back: a steward's 6-digit PIN, or a
    member's card at the kiosk. The key is dropped by clear_steward_elevation at
    every point elevation genuinely ends, so its presence with no time left means
    a lapse and nothing else.
    """
    return (bool(session.get(SESSION_STEWARD_PIN_VERIFIED_AT))
            and steward_elevation_remaining_ms() <= 0)


def refresh_steward_elevation() -> None:
    """Reset the steward PIN elevation timer to now, extending the grace period."""
    session[SESSION_STEWARD_PIN_VERIFIED_AT] = datetime.now(timezone.utc).isoformat()


def clash_labels(members) -> dict:
    """Member id -> the name to show for each member in ONE list of names.

    Two members can share a name (a club can easily have two John Smiths), and in a
    ladder or roll-up list they then read as one person entered twice. Where
    two members in the same list share a name, each carries their card number
    after it: "John Smith (1010)". A name that is alone in its list is
    left as it is, so a card number is shown only where it is the one thing
    that tells the two apart.
    """
    people = {m.id: m for m in members if m is not None}
    counts = {}
    for m in people.values():
        key = (m.name or "").strip().casefold()
        counts[key] = counts.get(key, 0) + 1
    return {
        m.id: (f"{m.display_name} ({m.card_number})"
               if m.name and m.card_number and counts[(m.name or "").strip().casefold()] > 1
               else m.display_name)
        for m in people.values()
    }


def _read_build_id() -> str:
    """The commit the running code was started from, or "" if it cannot be read.

    Read from .git directly rather than by running git: it is wanted once, at
    start-up, on a host where a subprocess is the slow way to learn eight
    characters. Every worker started from the same tree reads the same value,
    which a start-time stamp would not give.
    """
    import os
    git = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".git")
    try:
        with open(os.path.join(git, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
        if not head.startswith("ref:"):
            return head[:12]
        ref = head[4:].strip()
        try:
            with open(os.path.join(git, ref), encoding="utf-8") as f:
                return f.read().strip()[:12]
        except OSError:
            with open(os.path.join(git, "packed-refs"), encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        return parts[0][:12]
    except OSError:
        pass
    return ""


# Fixed for the life of the process: a pull changes the files, but the code that
# is running is the code that was loaded, until the Reload.
BUILD_ID = _read_build_id()
