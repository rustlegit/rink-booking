# app/kiosk_audit.py — daily check that the kiosk is not reachable from outside
# the club. Runs from run_daily_tasks(); silent when healthy.
#
# Why this exists, and why it does not use the app's own view of the request:
#
# The troubleshooting in the deployment runbook covers the kiosk failing CLOSED
# — a member at the club gets a 404 and says so within the hour. Nothing covered
# it failing OPEN, which is the damaging direction and the silent one: on 27 Jul
# 2026 an edit went to the wrong file and /kiosk served the whole internet with
# nothing to flag it. Anyone could then browse the grid with members' names,
# search the membership by name, and identify as any member whose card number
# they knew and who had set no PIN.
#
# So this check reads column 1 of PythonAnywhere's access log — nginx's own
# $remote_addr, recorded before our code sees the request. That address cannot
# be forged by a client, and reading it is independent of get_client_ip(),
# _kiosk_access_allowed() and the config they consult. A check written on top of
# our own parsing would agree with the bug: the 27 Jul fault was that the app
# believed the wrong thing about who was calling. This one can disagree.

import glob
import gzip
import ipaddress
import os
import re
from datetime import datetime, timedelta, timezone

from app.email import alert_recipient, send_email

# 1.2.3.4 - - [02/Aug/2026:09:12:31 +0000] "GET /kiosk HTTP/1.1" 200 12345 ...
# Deliberately a second copy of the pattern in tools/analyse_access_log.py. That
# is an ad-hoc console tool which is expected to be edited mid-investigation;
# this runs unattended every night and must not break when it is.
_LINE_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] '
    r'"(?P<method>[A-Z]+) (?P<path>[^"]*?) HTTP/[\d.]+" '
    r'(?P<status>\d{3})'
)
_TS_FMT = "%d/%b/%Y:%H:%M:%S %z"

_LOG_GLOB = "/var/log/*.access.log*"

# A day plus an hour. The task runs daily, and a window exactly one day wide
# would drop anything that happened while the task itself was running.
_WINDOW_HOURS = 25

# Enough to show the pattern; the log is there for the rest.
_MAX_LISTED = 10


def run_kiosk_access_check(app):
    """Email the admin if the kiosk has been reachable from outside. Never raises.

    Silent when healthy. Called once a day from run_daily_tasks(), and by hand
    from a PythonAnywhere console to prove it still reports.

    Pushes its own app context for the same reason run_backup_health_check does:
    send_email() needs one, and this is called both from inside the daily run
    (which has already entered a context) and by hand from a console (which has
    not). Flask contexts nest safely.
    """
    try:
        with app.app_context():
            _run_kiosk_access_check(app)
    except Exception as e:
        try:
            app.logger.error(f"Kiosk access check itself failed: {e}")
        except Exception:
            pass


def _run_kiosk_access_check(app):
    """The check proper. Requires an app context; see the wrapper above."""
    if "dev" in app.blueprints:
        return  # development: there is no PythonAnywhere access log to read

    cfg = app.config["APP_CONFIG"]
    problems = _posture_problems(cfg) + _observed_problems(app, cfg)
    if problems:
        _send_kiosk_alert(app, problems)
    else:
        app.logger.info("Kiosk access check: no access from outside the club.")


def _posture_problems(cfg):
    """Problems visible in the configuration alone, without reading anything.

    This is the check that would have caught 27 Jul within a day. It needs no
    attacker to have turned up and no traffic to have happened -- it reports the
    door being open, not someone having walked through it.
    """
    allowed = (cfg.get("KIOSK_ALLOWED_IP") or "").strip()
    if _configured_token(cfg):
        return []  # the token is required; the IP allow-list is not the control

    net = _parse_network(allowed)
    if net is None:
        return [f"KIOSK_ALLOWED_IP is not a usable network ({allowed!r}), so the "
                "kiosk's only access control cannot be evaluated."]
    if net.num_addresses > 1024:
        return [f"KIOSK_ALLOWED_IP is {allowed}, which allows {net.num_addresses:,} "
                "addresses. No device token is set, so this is the only thing "
                "keeping /kiosk off the public internet."]
    return []


def _observed_problems(app, cfg):
    """Problems visible in the access log: who actually got into /kiosk.

    Compared against KIOSK_ALLOWED_IP in BOTH modes, deliberately. Even when a
    device token makes the IP irrelevant to the gate, the club's address is
    still where the kiosk physically is, and the allow-list is still the mode it
    degrades to if the token is ever lost. So a successful /kiosk request from
    anywhere else is worth a look whichever control is live: with a token it
    says the token has travelled, without one it says the lock is not working.

    The consequence is a standing requirement rather than a special case:
    KIOSK_ALLOWED_IP must name where the kiosk really is, token or no token.
    """
    allowed = (cfg.get("KIOSK_ALLOWED_IP") or "").strip()
    net = _parse_network(allowed)
    if net is None or net.num_addresses > 1024:
        # Nothing to compare against -- either unparseable, or so wide that
        # every address is inside it. _posture_problems has already said so when
        # it matters, and repeating it per-request would bury the real finding.
        return []

    paths = sorted(glob.glob(_LOG_GLOB))
    if not paths:
        # Unlike the backup check, silence here is not safe. Nothing else in the
        # system would notice that this detector had gone blind, and a detector
        # that cannot see must say so rather than look healthy.
        return [f"No access log was found at {_LOG_GLOB}, so it cannot be "
                "confirmed that the kiosk is only being reached from the club. "
                "This check is blind until the path is corrected."]

    since = datetime.now(timezone.utc) - timedelta(hours=_WINDOW_HOURS)
    outsiders = {}
    for path in _recent_enough(app, paths, since):
        for ip, when, method, req_path, status in _kiosk_hits(app, path, since):
            if _inside(ip, net):
                continue
            seen = outsiders.setdefault(ip, {"count": 0, "first": when, "path": req_path})
            seen["count"] += 1
            if when < seen["first"]:
                seen["first"], seen["path"] = when, req_path

    if not outsiders:
        return []

    ranked = sorted(outsiders.items(), key=lambda kv: -kv[1]["count"])
    listed = "\n".join(
        f"      {ip}  —  {d['count']} request{'s' if d['count'] != 1 else ''}, "
        f"first {d['first']:%Y-%m-%d %H:%M UTC} to {d['path']}"
        for ip, d in ranked[:_MAX_LISTED]
    )
    more = ("\n      ... and %d more addresses" % (len(ranked) - _MAX_LISTED)
            if len(ranked) > _MAX_LISTED else "")
    control = ("the device token was accepted" if _configured_token(cfg)
               else "the IP allow-list did not stop them")
    return [f"{len(ranked)} address(es) outside {allowed} reached /kiosk "
            f"successfully in the last {_WINDOW_HOURS} hours, and "
            f"{control}:\n{listed}{more}"]


def _recent_enough(app, paths, since):
    """Drop log files that cannot contain anything inside the window.

    PythonAnywhere keeps ten rotated access logs, nine of them gzipped. Reading
    the lot every night to look at 25 hours would mean decompressing nine files
    against a filesystem that has been stalling for a minute at a time, for
    nothing: a rotated file is not written to again, so entries in it are all
    older than its own mtime. One stat each replaces all of that.

    A file whose mtime cannot be read is kept rather than dropped -- being slow
    is better than being blind.
    """
    keep = []
    for path in paths:
        try:
            mtime = datetime.fromtimestamp(os.stat(path).st_mtime, timezone.utc)
        except OSError as e:
            app.logger.warning(f"Kiosk access check could not stat {path}: {e}")
            keep.append(path)
            continue
        if mtime >= since:
            keep.append(path)
    return keep


def _kiosk_hits(app, path, since):
    """Yield successful /kiosk requests newer than `since` from one log file.

    A malformed or unreadable line is skipped rather than raising: this runs
    unattended, and one odd line in a log we do not own must not cost the night's
    check. A file that cannot be opened at all is logged and skipped for the same
    reason -- rotation can remove one between the glob and the read.
    """
    try:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", errors="replace") as fh:
            for line in fh:
                m = _LINE_RE.match(line)
                if not m:
                    continue
                req_path = m.group("path")
                if not (req_path == "/kiosk" or req_path.startswith("/kiosk/")
                        or req_path.startswith("/kiosk?")):
                    continue
                if int(m.group("status")) >= 400:
                    continue  # 404 is the gate working; that is the healthy case
                try:
                    when = datetime.strptime(m.group("ts"), _TS_FMT)
                except ValueError:
                    continue
                if when >= since:
                    yield m.group("ip"), when, m.group("method"), req_path, m.group("status")
    except OSError as e:
        app.logger.warning(f"Kiosk access check could not read {path}: {e}")


def _configured_token(cfg):
    return (cfg.get("KIOSK_DEVICE_TOKEN") or "").strip()


def _parse_network(value):
    try:
        return ipaddress.ip_network(value, strict=False)
    except ValueError:
        return None


def _inside(ip, net):
    """Membership test that fails safe on anything it cannot parse.

    An address of a different family than the allow-list -- an IPv6 client
    against the club's IPv4 /32 -- is genuinely outside it, and PythonAnywhere's
    inbound is IPv4-only, so one appearing at all is worth reporting rather than
    quietly passing.
    """
    try:
        return ipaddress.ip_address(ip) in net
    except ValueError:
        return False


def _send_kiosk_alert(app, problems):
    """Email the admin what the kiosk check found. Never raises."""
    try:
        cfg   = app.config["APP_CONFIG"]
        admin = alert_recipient(cfg)
        club  = cfg.get("CLUB_NAME", "the booking system")
        short = cfg.get("CLUB_SHORT_NAME", "Rink Booking")
        when  = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        listed = "\n".join(f"  - {p}" for p in problems)
        send_email(
            admin,
            f"[{short}] The kiosk may be reachable from outside the club",
            f"The daily check at {when} found something wrong with access to\n"
            f"{club}'s kiosk:\n\n"
            f"{listed}\n\n"
            "Why this matters: /kiosk identifies members by card number, and by\n"
            "card number alone for anyone who has not set a PIN. The address\n"
            "restriction is what stands in for 'physically inside the club', so\n"
            "if it is not working then the grid, the member search and booking as\n"
            "another member are all reachable from the internet.\n\n"
            "What to look at, in order:\n"
            "  1. config/secrets.toml on PythonAnywhere. Check KIOSK_ALLOWED_IP\n"
            "     is the club's address as a /32, and that the line is not\n"
            "     duplicated -- two copies of the key stop the site starting.\n"
            "  2. Reload the web app afterwards; the value is read at startup.\n"
            "  3. Confirm from a PythonAnywhere console (never from the club or\n"
            "     from home, where the source address matches and every request\n"
            "     looks allowed):\n"
            "       curl -s -o /dev/null -w '%{http_code}' https://<site>/kiosk\n"
            "     404 is correct from there.\n\n"
            "The addresses above come from column 1 of PythonAnywhere's own\n"
            "access log, which is recorded before the application sees the\n"
            "request. A client cannot forge it, and it does not depend on the\n"
            "application reading X-Forwarded-For correctly.\n",
        )
    except Exception as e:
        try:
            app.logger.error(f"Kiosk access alert could not be sent: {e}")
        except Exception:
            pass
