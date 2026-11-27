# config.py — loads and validates all configuration files at startup.
#
# Called once by the app factory (app/__init__.py) before anything else runs.
# Returns a config dict used throughout the application.
# Raises SystemExit with a clear message if anything is missing or invalid.
#
# Config loading order:
#   1. system_settings.toml — technical parameters (committed to version control)
#   2. club_settings.toml   — club-specific parameters (committed to version control)
#   3. secrets.toml         — credentials (never committed)
#   4. booking_types.toml   — booking type rules (committed)
#   5. dev.toml             — development overrides (never committed; loaded only if present)
#
# dev.toml is never present in production. Its absence is what distinguishes
# a production environment from a development one.

import re
import sys
import tomllib
from pathlib import Path

# Paths relative to this file's location (the repo root)
_ROOT                  = Path(__file__).parent
_SECRETS_PATH          = _ROOT / "config" / "secrets.toml"
_SYSTEM_SETTINGS_PATH  = _ROOT / "config" / "system_settings.toml"
_CLUB_SETTINGS_PATH    = _ROOT / "config" / "club_settings.toml"
_BOOKING_TYPES_PATH    = _ROOT / "config" / "booking_types.toml"
_DEV_PATH              = _ROOT / "config" / "dev.toml"


def _load_toml(path):
    """Load a TOML file and return its contents as a dict."""
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        _abort(f"Required config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        _abort(f"Syntax error in {path}:\n  {e}")


def _abort(message):
    print(f"\nConfiguration error: {message}\n", file=sys.stderr)
    sys.exit(1)


def _require(d, key, label):
    """Assert a key exists in dict d and is not an empty string."""
    if key not in d:
        _abort(f"Missing required value '{key}' in {label}")
    if isinstance(d[key], str) and d[key].strip() == "":
        _abort(f"Required value '{key}' in {label} must not be blank")
    return d[key]


# Colour values from config are written straight into inline style attributes. A
# browser silently DROPS a value it cannot parse and falls back to the stylesheet,
# so a bad colour produces a plain card rather than an error — which is how
# "sky_blue", "amber" and "soft_yellow" survived unnoticed in booking_types.toml
# for months, rendering those cards with no background at all. Nothing downstream
# can catch this, so it is caught here.
_CSS_NAMED_COLOURS = frozenset("""
aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue
blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk
crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey darkkhaki
darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen
darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue
dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite
gold goldenrod gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki
lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen
lightskyblue lightslategray lightslategrey lightsteelblue lightyellow lime limegreen linen
magenta maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen
mediumslateblue mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream
mistyrose moccasin navajowhite navy oldlace olive olivedrab orange orangered orchid
palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum
powderblue purple rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown
seagreen seashell sienna silver skyblue slateblue slategray slategrey snow springgreen
steelblue tan teal thistle tomato turquoise violet wheat white whitesmoke yellow
yellowgreen transparent currentcolor
""".split())

_HEX_COLOUR_RE  = re.compile(r"^#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})$")
_FUNC_COLOUR_RE = re.compile(r"^(?:rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch|color)\([^()]*\)$")


def _check_colour(value, label):
    """Abort unless value is something a browser will actually render as a colour."""
    if not isinstance(value, str) or not value.strip():
        _abort(f"{label} must be a colour value, not {value!r}")
    v = value.strip().lower()
    if v in _CSS_NAMED_COLOURS or _HEX_COLOUR_RE.match(v) or _FUNC_COLOUR_RE.match(v):
        return value
    _abort(
        f"{label} is not a valid CSS colour: {value!r}\n"
        "  Use a hex value (\"#0099ff\"), a CSS colour name (\"white\", \"skyblue\"),\n"
        "  or a function such as \"rgb(0, 153, 255)\".\n"
        "  Names with underscores are not CSS — \"sky_blue\" is not a colour, \"skyblue\" is.\n"
        "  An unparseable value is silently ignored by the browser, so this would\n"
        "  otherwise show as an unstyled card rather than an error."
    )


def load_config():
    """Load, validate, and return the combined application config."""

    secrets           = _load_toml(_SECRETS_PATH)
    system_settings   = _load_toml(_SYSTEM_SETTINGS_PATH)
    club_settings     = _load_toml(_CLUB_SETTINGS_PATH)
    booking_types_raw = _load_toml(_BOOKING_TYPES_PATH)

    # Merge into one settings dict — sections don't overlap so this is safe.
    settings = {**system_settings, **club_settings}

    # --- Apply dev.toml overrides if present ---
    # dev.toml is gitignored and never present in production.
    # Overrides are applied before validation so that dev values
    # (e.g. a different EMAIL_PROVIDER or DATABASE_URL) are what get validated.
    if _DEV_PATH.exists():
        dev = _load_toml(_DEV_PATH)
        dev_overrides = dev.get("dev", {})
        if "database_url" in dev_overrides:
            secrets["DATABASE_URL"] = dev_overrides["database_url"]
        if "email_provider" in dev_overrides:
            secrets["EMAIL_PROVIDER"] = dev_overrides["email_provider"]
        if "fake_today" in dev_overrides and dev_overrides["fake_today"]:
            settings["fake_today"] = dev_overrides["fake_today"]
        if "log_level" in dev_overrides:
            settings["log_level"] = dev_overrides["log_level"]
        if "base_url" in dev_overrides:
            settings["base_url"] = dev_overrides["base_url"]

    # --- secrets.toml (after dev.toml overrides applied) ---
    secret_key     = _require(secrets, "SECRET_KEY",     "secrets.toml")
    database_url   = _require(secrets, "DATABASE_URL",   "secrets.toml")
    email_provider = _require(secrets, "EMAIL_PROVIDER", "secrets.toml")
    admin_name     = _require(secrets, "ADMIN_NAME",     "secrets.toml")
    admin_email    = _require(secrets, "ADMIN_EMAIL",    "secrets.toml")
    admin_password = _require(secrets, "ADMIN_PASSWORD", "secrets.toml")
    admin_pin      = _require(secrets, "ADMIN_PIN",      "secrets.toml")
    if not str(admin_pin).isdigit() or len(str(admin_pin)) != 6:
        _abort("ADMIN_PIN in secrets.toml must be exactly 6 digits")

    valid_providers = {"sendgrid", "brevo", "postmark", "debug"}
    if email_provider not in valid_providers:
        _abort(f"EMAIL_PROVIDER must be one of: {valid_providers}")

    if email_provider != "debug":
        _require(secrets, "EMAIL_API_KEY", "secrets.toml")
        _require(secrets, "EMAIL_FROM",    "secrets.toml")

    environment = _require(secrets, "ENVIRONMENT", "secrets.toml")
    if environment not in {"production", "development"}:
        _abort("ENVIRONMENT in secrets.toml must be 'production' or 'development'")

    # Practice/demo instance flag. When true the UI carries a permanent PRACTICE DEMO
    # banner and a distinct header colour, so a practice instance can never be mistaken
    # for the live site. Optional — absent means false.
    demo_mode = secrets.get("DEMO_MODE", False)
    if not isinstance(demo_mode, bool):
        _abort("DEMO_MODE in secrets.toml must be true or false")

    # Transport flag: this instance is served over plain http, so cookies carrying a
    # credential must not be marked Secure or the browser will never send them back.
    # It says one thing only — "no TLS here" — and is the single source for every
    # cookie in the tree (see create_app). It is deliberately NOT the dev.toml test:
    # keying transport on dev.toml forced a shared plain-http instance (the club's
    # practice laptop, retired Oct 2026) to carry the /dev backdoor to get working
    # logins. Optional — absent means false, i.e. Secure everywhere.
    insecure_cookies = secrets.get("INSECURE_COOKIES", False)
    if not isinstance(insecure_cookies, bool):
        _abort("INSECURE_COOKIES in secrets.toml must be true or false")
    if insecure_cookies and environment == "production":
        _abort(
            "INSECURE_COOKIES = true with ENVIRONMENT = \"production\" in secrets.toml.\n"
            "  That would offer every login cookie over plain http. If this really is a\n"
            "  plain-http practice instance, set ENVIRONMENT = \"development\"."
        )

    # Chief steward address lives in secrets.toml (gitignored) so the real address is
    # never published in the committed, public club_settings.toml. Inject it into the
    # [late_finish] settings so existing read sites (SETTINGS["late_finish"]) are
    # unchanged. Optional — blank suppresses the late-finish notification email.
    if "CHIEF_STEWARD_EMAIL" in secrets:
        settings.setdefault("late_finish", {})["chief_steward_email"] = secrets["CHIEF_STEWARD_EMAIL"]

    # --- club_settings.toml [header] ---
    header = settings.get("header", {})
    for key in ("colour_primary", "colour_accent", "colour_steward_header", "colour_admin_header"):
        val = header.get(key)
        if not isinstance(val, str) or not val.strip():
            _abort(f"Missing or blank [header] {key} in club_settings.toml")
        _check_colour(val, f"[header] {key} in club_settings.toml")

    # --- club_settings.toml [club] ---
    club = settings.get("club", {})
    num_rinks = club.get("num_rinks")
    if not isinstance(num_rinks, int) or num_rinks < 1:
        _abort("Missing or invalid [club] num_rinks in club_settings.toml — must be a positive integer")
    club_name_val = club.get("club_name", "")
    if not isinstance(club_name_val, str) or not club_name_val.strip():
        _abort("Missing or blank [club] club_name in club_settings.toml")
    club_short_name_val = club.get("club_short_name", "")
    if not isinstance(club_short_name_val, str) or not club_short_name_val.strip():
        _abort("Missing or blank [club] club_short_name in club_settings.toml")
    booking_url_val = club.get("booking_url", "")
    if not isinstance(booking_url_val, str) or not booking_url_val.strip():
        _abort("Missing or blank [club] booking_url in club_settings.toml")

    email_from_name_val = club.get("email_from_name", "")
    if not isinstance(email_from_name_val, str):
        _abort("[club] email_from_name in club_settings.toml must be a string (use \"\" to send with the bare address)")

    # Local timezone for display and for timestamps in downloaded file names.
    # Stored datetimes remain UTC; this only affects what the user sees.
    timezone_val = club.get("timezone", "Europe/London")
    if not isinstance(timezone_val, str) or not timezone_val.strip():
        _abort("[club] timezone in club_settings.toml must be a non-empty IANA timezone name, e.g. \"Europe/London\"")
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(timezone_val)
    except Exception:
        _abort(f"[club] timezone {timezone_val!r} in club_settings.toml is not a valid IANA timezone name (e.g. \"Europe/London\")")

    # --- club_settings.toml [session_times] ---
    st_cfg = settings.get("session_times", {})
    st_times = st_cfg.get("times")
    if not isinstance(st_times, list) or not st_times:
        _abort("Missing or empty [session_times] times in club_settings.toml — must be a non-empty list of integers")
    for t in st_times:
        if not isinstance(t, int) or not (0 <= t <= 2359):
            _abort(f"Invalid value {t!r} in [session_times] times — each entry must be an integer between 0 and 2359")
    if st_times != sorted(st_times):
        _abort("[session_times] times in club_settings.toml must be in ascending order")

    # --- club_settings.toml [booking] ---
    booking = settings.get("booking", {})
    if "default_booking_horizon_days" not in booking:
        _abort("Missing [booking] default_booking_horizon_days in club_settings.toml")

    booking_cutoff = booking.get("booking_cutoff_minutes")
    if not isinstance(booking_cutoff, int) or booking_cutoff < 0:
        _abort("Missing or invalid [booking] booking_cutoff_minutes in club_settings.toml — must be a non-negative integer")

    realloc_freeze = booking.get("reallocation_freeze_days")
    if not isinstance(realloc_freeze, int) or realloc_freeze < 0:
        _abort("Missing or invalid [booking] reallocation_freeze_days in club_settings.toml — must be a non-negative integer")

    rink_capacity = booking.get("rink_capacity")
    if not isinstance(rink_capacity, int) or rink_capacity < 2:
        _abort("Missing or invalid [booking] rink_capacity in club_settings.toml — must be an integer of at least 2")

    # --- club_settings.toml [provisional] ---
    prov_cfg = settings.get("provisional", {})

    conf_window = prov_cfg.get("confirmation_window_days")
    if not isinstance(conf_window, int) or conf_window < 1:
        _abort("Missing or invalid [provisional] confirmation_window_days in club_settings.toml — must be a positive integer")

    min_db = prov_cfg.get("min_days_before")
    if not isinstance(min_db, int) or min_db < 1:
        _abort("Missing or invalid [provisional] min_days_before in club_settings.toml — must be a positive integer")

    if min_db < conf_window + 4:
        _abort(
            f"[provisional] min_days_before ({min_db}) must be >= confirmation_window_days + 4 "
            f"({conf_window + 4}). This ensures the confirmation deadline always falls at or "
            "before session_date - 4, so amber and the pre-cancel warning always coincide."
        )

    prov_max = prov_cfg.get("provisional_max_slots")
    if not isinstance(prov_max, int) or prov_max < 1:
        _abort("Missing or invalid [provisional] provisional_max_slots in club_settings.toml — must be a positive integer")

    if not isinstance(prov_cfg.get("provisional_auto_cancel", True), bool):
        _abort("[provisional] provisional_auto_cancel in club_settings.toml must be true or false")

    # --- club_settings.toml [rollup] ---
    rollup_cfg = settings.get("rollup", {})
    rollup_close_allowed = rollup_cfg.get("rollup_close_allowed", True)
    if not isinstance(rollup_close_allowed, bool):
        _abort("[rollup] rollup_close_allowed in club_settings.toml must be true or false")

    reduction_baseline = rollup_cfg.get("reduction_baseline")
    if not isinstance(reduction_baseline, int) or isinstance(reduction_baseline, bool) \
            or not (2 <= reduction_baseline <= rink_capacity):
        _abort(f"Missing or invalid [rollup] reduction_baseline in club_settings.toml — must be an integer from 2 to rink_capacity ({rink_capacity})")
    reduction_budget = rollup_cfg.get("reduction_budget")
    if not isinstance(reduction_budget, list) or not reduction_budget or not all(
            isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in reduction_budget):
        _abort("Missing or invalid [rollup] reduction_budget in club_settings.toml — must be a list of non-negative integers, one per free rink")

    # --- club_settings.toml [late_finish] ---
    late_finish = settings.get("late_finish", {})
    late_finish_allowed = late_finish.get("late_finish_allowed", True)
    if not isinstance(late_finish_allowed, bool):
        _abort("[late_finish] late_finish_allowed in club_settings.toml must be true or false")
    notice_days = late_finish.get("chief_steward_notice_days")
    if not isinstance(notice_days, int) or isinstance(notice_days, bool) or notice_days < 0:
        _abort("Missing or invalid [late_finish] chief_steward_notice_days in club_settings.toml — must be a whole number, 0 or more")

    # --- system_settings.toml [staff] ---
    staff_cfg = settings.get("staff", {})
    staff_pin_grace = staff_cfg.get("staff_pin_grace_minutes")
    if not isinstance(staff_pin_grace, int) or staff_pin_grace < 1:
        _abort("Missing or invalid [staff] staff_pin_grace_minutes in system_settings.toml — must be a positive integer")

    # --- system_settings.toml [auth] ---
    # Anything but these two would turn the check off without a word.
    origin_mode = settings.get("auth", {}).get("foreign_origin_posts", "log")
    if origin_mode not in ("log", "refuse"):
        _abort(f"[auth] foreign_origin_posts in system_settings.toml must be \"log\" or \"refuse\", not {origin_mode!r}")

    # --- system_settings.toml [session] ---
    session_cfg = settings.get("session", {})
    member_timeout = session_cfg.get("member_session_timeout_minutes")
    if not isinstance(member_timeout, int) or member_timeout < 1:
        _abort("Missing or invalid [session] member_session_timeout_minutes in system_settings.toml — must be a positive integer")

    admin_timeout = session_cfg.get("admin_inactivity_minutes")
    if not isinstance(admin_timeout, int) or admin_timeout < 1:
        _abort("Missing or invalid [session] admin_inactivity_minutes in system_settings.toml — must be a positive integer")

    kiosk_cfg = settings.get("kiosk", {})
    kiosk_inactivity = kiosk_cfg.get("kiosk_inactivity_seconds")
    if not isinstance(kiosk_inactivity, int) or kiosk_inactivity < 10:
        _abort("Missing or invalid [kiosk] kiosk_inactivity_seconds in system_settings.toml — must be an integer >= 10")

    kiosk_browse_reset = kiosk_cfg.get("kiosk_browse_reset_seconds")
    if not isinstance(kiosk_browse_reset, int) or (kiosk_browse_reset != 0 and kiosk_browse_reset < 30):
        _abort("Missing or invalid [kiosk] kiosk_browse_reset_seconds in system_settings.toml — must be an integer >= 30, or 0 to disable")

    import ipaddress as _ipaddress
    # Deployment-specific, so secrets.toml (gitignored) wins over system_settings.toml
    # (committed to a public repo). Two reasons: the club's real static IP should not be
    # published — the same reasoning that keeps CHIEF_STEWARD_EMAIL out of the committed
    # files — and a practice instance on a private LAN needs a different value from the
    # live site, which it cannot get from a shared committed file.
    _kiosk_ip_source = "secrets.toml"
    kiosk_allowed_ip = str(secrets.get("KIOSK_ALLOWED_IP", "")).strip()
    if not kiosk_allowed_ip:
        _kiosk_ip_source = "system_settings.toml"
        kiosk_allowed_ip = kiosk_cfg.get("kiosk_allowed_ip", "").strip()
    if not kiosk_allowed_ip:
        _abort("Missing [kiosk] kiosk_allowed_ip in system_settings.toml (or KIOSK_ALLOWED_IP in secrets.toml)")
    try:
        _ipaddress.ip_network(kiosk_allowed_ip, strict=False)
    except ValueError:
        _abort(
            f"Invalid kiosk_allowed_ip '{kiosk_allowed_ip}' in {_kiosk_ip_source} — "
            "must be an IP address or CIDR range (e.g. '0.0.0.0/0', '192.168.0.0/16', '203.0.113.89')"
        )

    # Optional. Set it and the kiosk device token becomes REQUIRED on every kiosk
    # route, with kiosk_allowed_ip no longer consulted; leave it unset and the IP
    # allow-list above is the control. secrets.toml only — a token in a committed
    # file is not a secret. Generate with: python3 -c "import secrets;print(secrets.token_urlsafe(32))"
    kiosk_device_token = str(secrets.get("KIOSK_DEVICE_TOKEN", "")).strip()
    if kiosk_device_token and len(kiosk_device_token) < 24:
        _abort(
            "KIOSK_DEVICE_TOKEN in secrets.toml must be at least 24 characters — it is "
            "guessable at any shorter length and it is the only control on the kiosk once set. "
            'Generate one with: python3 -c "import secrets;print(secrets.token_urlsafe(32))"'
        )

    # --- system_settings.toml [backup] ---
    backup_cfg = settings.get("backup", {})
    db_retention = backup_cfg.get("db_backup_retention_days")
    if not isinstance(db_retention, int) or db_retention < 1:
        _abort("Missing or invalid [backup] db_backup_retention_days in system_settings.toml — must be a positive integer")

    code_retention = backup_cfg.get("code_archive_retention_days")
    if not isinstance(code_retention, int) or code_retention < 1:
        _abort("Missing or invalid [backup] code_archive_retention_days in system_settings.toml — must be a positive integer")

    pre_change_days = backup_cfg.get("pre_change_snapshot_retention_days")
    if not isinstance(pre_change_days, int) or pre_change_days < 1:
        _abort("Missing or invalid [backup] pre_change_snapshot_retention_days in system_settings.toml — must be a positive integer")

    pre_change_max = backup_cfg.get("pre_change_snapshot_max_files_per_label")
    if not isinstance(pre_change_max, int) or pre_change_max < 1:
        _abort("Missing or invalid [backup] pre_change_snapshot_max_files_per_label in system_settings.toml — must be a positive integer")

    trash_days = backup_cfg.get("trash_retention_days")
    if not isinstance(trash_days, int) or trash_days < 1:
        _abort("Missing or invalid [backup] trash_retention_days in system_settings.toml — must be a positive integer")

    # --- system_settings.toml [data] ---
    # Zero is a real value here and means "never delete", which is why the test is
    # < 0 rather than < 1: the slot cleanup is the one scheduled job that destroys
    # member data, and switching it off must not require a code change.
    data_cfg = settings.get("data", {})
    slot_retention = data_cfg.get("slot_retention_days")
    if not isinstance(slot_retention, int) or isinstance(slot_retention, bool) or slot_retention < 0:
        _abort("Missing or invalid [data] slot_retention_days in system_settings.toml — must be an integer of 0 or more (0 disables slot deletion)")

    # Hours, not days, and zero is NOT a real value: 0 would delete every pending
    # review on the next daily run, including one an admin started minutes
    # earlier — which is the exact failure removed from the admin lock route on
    # 20 Aug 2026. Refusing it here keeps a typo from reintroducing it.
    pending_hours = data_cfg.get("pending_upload_retention_hours", 24)
    if not isinstance(pending_hours, int) or isinstance(pending_hours, bool) or pending_hours < 1:
        _abort("Invalid [data] pending_upload_retention_hours in system_settings.toml — must be a positive integer of hours")

    # --- club_settings.toml [member_sync] ---
    member_sync = settings.get("member_sync", {})
    MS_LISTS = ("can_book", "deactivated", "known_cannot_book")
    for key in MS_LISTS:
        val = member_sync.get(key)
        if not isinstance(val, list) or len(val) == 0:
            _abort(f"Missing or empty [member_sync] {key} in club_settings.toml")

    # Ensure no category appears in more than one list (case-sensitive — values
    # in club_settings.toml must be uppercase to match the CSV export).
    seen = {}
    for key in MS_LISTS:
        for cat in member_sync[key]:
            if cat in seen:
                _abort(
                    f"[member_sync] category '{cat}' appears in both "
                    f"'{seen[cat]}' and '{key}' in club_settings.toml"
                )
            seen[cat] = key

    skip_rows = member_sync.get("skip_rows")
    if not isinstance(skip_rows, int) or skip_rows < 0:
        _abort("Missing or invalid [member_sync] skip_rows in club_settings.toml — must be a non-negative integer")

    max_absent = member_sync.get("max_absent_members")
    if not isinstance(max_absent, int) or isinstance(max_absent, bool) or max_absent < 0:
        _abort("Missing or invalid [member_sync] max_absent_members in club_settings.toml — must be a non-negative integer")

    MS_COLUMNS = (
        "column_person_id", "column_forename", "column_surname",
        "column_email", "column_member_number", "column_membership_category",
    )
    for key in MS_COLUMNS:
        val = member_sync.get(key)
        if not isinstance(val, int) or val < 1:
            _abort(f"Missing or invalid [member_sync] {key} in club_settings.toml — must be a positive integer")

    # The heading expected at each column position; checked against the file's
    # heading row at upload (member_sync.parse_csv).
    for key in MS_COLUMNS:
        heading_key = key.replace("column_", "heading_", 1)
        val = member_sync.get(heading_key)
        if not isinstance(val, str) or not val.strip():
            _abort(f"Missing or empty [member_sync] {heading_key} in club_settings.toml — must be the heading text of that column")

    # The date check on a membership file's name; blank means no check.
    fmt = member_sync.setdefault("file_name_date_format", "")
    if not isinstance(fmt, str):
        _abort("Invalid [member_sync] file_name_date_format in club_settings.toml — must be text, or blank for no check")
    if fmt and not all(code in fmt for code in ("%d", "%m", "%Y")):
        _abort("Invalid [member_sync] file_name_date_format in club_settings.toml — must contain %d, %m and %Y")
    max_age = member_sync.setdefault("file_max_age_days", 3)
    if not isinstance(max_age, int) or isinstance(max_age, bool) or max_age < 0:
        _abort("Invalid [member_sync] file_max_age_days in club_settings.toml — must be a non-negative integer")

    # --- booking_types.toml ---
    booking_types = booking_types_raw.get("booking_types", [])
    if not booking_types:
        _abort("booking_types.toml contains no [[booking_types]] entries")

    REQUIRED_BT_FIELDS = [
        "display_name", "display_name_card_line1",
        "background_colour", "border_colour", "text_colour", "staff_only",
        "max_players", "has_owner", "owner_can_close",
        "joining_allowed", "member_create_allowed", "member_create_only_when_full",
        "partner_entry", "provisional_allowed",
        "can_trigger_reallocation", "reallocation_allowed",
        "notify_owner_on_join", "notify_owner_on_leave",
        "notify_participant_on_booking", "notify_participant_on_cancel",
        "line1_source", "line2_source", "line3_source",
        "line1_style", "line2_style", "line3_style",
        "line1_size", "line2_size", "line3_size",
        "booking_horizon_days",
        "double_session_allowed", "member_sets_max_players",
    ]

    keys_seen = set()
    for bt in booking_types:
        key = bt.get("key")
        if not key:
            _abort("A [[booking_types]] entry is missing its 'key' field")
        if key in keys_seen:
            _abort(f"Duplicate booking type key '{key}' in booking_types.toml")
        keys_seen.add(key)
        for field in REQUIRED_BT_FIELDS:
            if field not in bt:
                _abort(f"Booking type '{key}' is missing required field '{field}' in booking_types.toml")
        for field in ("background_colour", "border_colour", "text_colour"):
            _check_colour(bt[field], f"Booking type '{key}' field '{field}' in booking_types.toml")
        hour_choice = bt.setdefault("hour_choice", "none")
        if hour_choice not in ("none", "one_hour", "first_second"):
            _abort(f"Booking type '{key}' has hour_choice '{hour_choice}' in booking_types.toml "
                   "- valid values are none, one_hour, first_second")
        if hour_choice == "first_second" and not (bt.get("pool_booking") and bt.get("pool_member_joining")):
            _abort(f"Booking type '{key}' sets hour_choice = \"first_second\" in booking_types.toml, "
                   "which needs pool_booking and pool_member_joining both true")
        if hour_choice == "first_second" and bt.get("max_players", 0) % 2:
            _abort(f"Booking type '{key}' sets hour_choice = \"first_second\" in booking_types.toml, "
                   "which needs an even max_players (half the places belong to each hour)")
        if hour_choice == "one_hour" and not bt.get("joining_allowed"):
            _abort(f"Booking type '{key}' sets hour_choice = \"one_hour\" in booking_types.toml, "
                   "which needs joining_allowed = true")

    return {
        "SECRET_KEY":      secret_key,
        "DATABASE_URL":    database_url,
        "EMAIL_PROVIDER":  email_provider,
        "EMAIL_API_KEY":   secrets.get("EMAIL_API_KEY", ""),
        "EMAIL_FROM":      secrets.get("EMAIL_FROM", ""),
        # Backblaze B2 backup credentials. Optional — blank means backups are not
        # configured, and run_backup.py logs a warning and skips (mirrors the email
        # debug provider). When set, the app key must have read+write but NOT delete.
        "B2_KEY_ID":          secrets.get("B2_KEY_ID", ""),
        "B2_APPLICATION_KEY": secrets.get("B2_APPLICATION_KEY", ""),
        "B2_BUCKET_NAME":     secrets.get("B2_BUCKET_NAME", ""),
        "ENVIRONMENT":     environment,
        "ADMIN_NAME":      admin_name,
        "ADMIN_EMAIL":     admin_email,
        "ALERT_EMAIL":     str(secrets.get("ALERT_EMAIL", "")).strip(),
        "ADMIN_PASSWORD":  admin_password,
        "ADMIN_PIN":       str(admin_pin),
        "NUM_RINKS":       num_rinks,
        "CLUB_NAME":       club_name_val,
        "CLUB_SHORT_NAME": club_short_name_val,
        "BOOKING_URL":     booking_url_val,
        "TIMEZONE":        timezone_val,
        "EMAIL_FROM_NAME": email_from_name_val.strip(),
        "FAKE_TODAY":      settings.get("fake_today", ""),
        "SETTINGS":        settings,
        "BOOKING_TYPES":   {bt["key"]: bt for bt in booking_types},
        "MEMBER_SYNC":     member_sync,
        "KIOSK_ALLOWED_IP": kiosk_allowed_ip,
        "KIOSK_DEVICE_TOKEN": kiosk_device_token,
        "DEMO_MODE":        demo_mode,
        "INSECURE_COOKIES":  insecure_cookies,
    }
