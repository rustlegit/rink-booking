#!/usr/bin/env python3
"""Answer "why did /kiosk just 404?" from a PythonAnywhere console.

    python3 tools/check_kiosk_access.py

Two questions, in the order that settles the problem:

  1. WHICH CONTROL IS LIVE. A device token in secrets.toml makes the token
     REQUIRED and KIOSK_ALLOWED_IP irrelevant to the gate; no token and the IP
     allow-list is the only thing standing between the kiosk and the internet.
     Reading the file is the only way to know which of those you are debugging,
     and the answer changes what a 404 means: with a token set, an ordinary club
     browser getting 404 is correct behaviour, not a fault.

  2. WHO ACTUALLY REACHED /kiosk, and who was refused, from column 1 of the
     access log — nginx's own $remote_addr, recorded before the application sees
     the request. A client cannot forge it. The REFUSED list is what tells you
     the club's real public address after a failed attempt from a club browser:
     put that address in KIOSK_ALLOWED_IP as a /32. The ALLOWED list is the
     dangerous direction — anything there that is not the club means the kiosk
     is reachable from somewhere it should not be.

For secrets.toml itself — will it load, and which keys does it have — use
tools/check_secrets.py. That is the one to run before every Reload, and it is
deliberately not part of this tool: a duplicate key takes the whole site down,
and the check for it should not be buried in something named for the kiosk,
where nobody editing secrets.toml for any other reason would think to look.

This duplicates part of app/kiosk_audit.py on purpose. That one runs unattended
every night and must not break when this is edited mid-investigation; this one
is a console tool and is expected to be edited. It also deliberately does not
import the app: it needs no virtualenv, and a tool for diagnosing a broken
config should not itself refuse to start because the config is broken.

Reads only. Changes nothing. Exit status 1 if it found something wrong.
"""

import argparse
import glob
import gzip
import ipaddress
import os
import re
import sys
import tomllib
from collections import defaultdict
from datetime import datetime, timedelta, timezone

# Same shape as app/kiosk_audit.py and tools/analyse_access_log.py:
# 1.2.3.4 - - [02/Aug/2026:09:12:31 +0000] "GET /kiosk HTTP/1.1" 200 12345 ...
LINE_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] '
    r'"(?P<method>[A-Z]+) (?P<path>[^"]*?) HTTP/[\d.]+" '
    r'(?P<status>\d{3})'
)
TS_FMT = "%d/%b/%Y:%H:%M:%S %z"

DEFAULT_LOG_GLOB = "/var/log/*.access.log*"
DEFAULT_HOURS = 25

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse_args():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--hours", type=int, default=DEFAULT_HOURS,
                   help=f"how far back to read the access log (default {DEFAULT_HOURS})")
    p.add_argument("--log", default=DEFAULT_LOG_GLOB,
                   help=f"access log glob (default {DEFAULT_LOG_GLOB})")
    p.add_argument("--config", default=os.path.join(ROOT, "config"),
                   help="directory holding secrets.toml (default: the repo's config/)")
    return p.parse_args()


def load_secrets(config_dir):
    """Return (dict, error). A parse error is the finding, not a crash.

    Two copies of a key is the failure mode worth naming: TOML rejects it, and
    the application calls sys.exit(1) at import, which takes the whole site down
    with a 502 rather than just the kiosk. Someone reaching for this tool after
    editing secrets.toml is exactly who needs to be told that.
    """
    path = os.path.join(config_dir, "secrets.toml")
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh), None
    except FileNotFoundError:
        return None, f"No secrets.toml at {path}"
    except tomllib.TOMLDecodeError as e:
        return None, (f"{path} will not load: {e}\n"
                      "  This is bigger than the kiosk — the site will 502 on the next "
                      "Reload. Run tools/check_secrets.py, which explains it.")
    except OSError as e:
        return None, f"{path} could not be read: {e}"


def report_control(secrets):
    """Which gate is live, and whether the value it uses is sane."""
    problems = []
    token = str(secrets.get("KIOSK_DEVICE_TOKEN", "")).strip()
    allowed = str(secrets.get("KIOSK_ALLOWED_IP", "")).strip()

    print("THE GATE")
    if token:
        # Length only. The value is the credential.
        print(f"  Device token: SET ({len(token)} chars) — the token is REQUIRED on every")
        print("    kiosk route, and KIOSK_ALLOWED_IP is not consulted by the gate at all.")
        print("    Only a browser holding the kiosk_device cookie gets in. A plain browser")
        print("    at the club will 404, and that is correct.")
        if len(token) < 24:
            problems.append("KIOSK_DEVICE_TOKEN is shorter than the 24 characters config.py "
                            "requires — the site will refuse to start.")
    else:
        print("  Device token: not set — KIOSK_ALLOWED_IP below is the only control.")

    if not allowed:
        print("  KIOSK_ALLOWED_IP: not in secrets.toml; falling back to system_settings.toml")
        print("    (committed, and ships as 0.0.0.0/0).")
        if not token:
            problems.append("No token and no KIOSK_ALLOWED_IP in secrets.toml. If "
                            "system_settings.toml still says 0.0.0.0/0 then /kiosk is open "
                            "to the internet.")
        return problems, None

    try:
        net = ipaddress.ip_network(allowed, strict=False)
    except ValueError as e:
        print(f"  KIOSK_ALLOWED_IP: {allowed!r} — NOT A USABLE NETWORK ({e})")
        problems.append(f"KIOSK_ALLOWED_IP {allowed!r} cannot be parsed, so the allow-list "
                        "refuses everything (or, with a token set, the nightly audit is blind).")
        return problems, None

    print(f"  KIOSK_ALLOWED_IP: {allowed}  ({net.num_addresses:,} address"
          f"{'es' if net.num_addresses != 1 else ''})")
    if net.num_addresses > 1024 and not token:
        problems.append(f"KIOSK_ALLOWED_IP {allowed} allows {net.num_addresses:,} addresses "
                        "and no token is set. This is the only thing keeping /kiosk off the "
                        "public internet.")
    return problems, net


def recent_log_files(paths, since):
    """Skip rotated files that cannot contain anything inside the window.

    A rotated log is never written to again, so its mtime bounds its newest
    entry. One stat each beats decompressing nine gzipped files for nothing.
    A file whose mtime cannot be read is kept: slow beats blind.
    """
    keep = []
    for path in paths:
        try:
            if datetime.fromtimestamp(os.stat(path).st_mtime, timezone.utc) >= since:
                keep.append(path)
        except OSError:
            keep.append(path)
    return keep


def kiosk_hits(path, since):
    """Yield (ip, when, path, status) for /kiosk requests newer than `since`.

    Unlike app/kiosk_audit.py this keeps the 4xx ones. A refusal is the whole
    point here: it is what identifies the address a club browser really arrives
    from, which is the value KIOSK_ALLOWED_IP needs.
    """
    try:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", errors="replace") as fh:
            for line in fh:
                m = LINE_RE.match(line)
                if not m:
                    continue
                req_path = m.group("path")
                if not (req_path == "/kiosk" or req_path.startswith("/kiosk/")
                        or req_path.startswith("/kiosk?")):
                    continue
                try:
                    when = datetime.strptime(m.group("ts"), TS_FMT)
                except ValueError:
                    continue
                if when >= since:
                    yield m.group("ip"), when, req_path, int(m.group("status"))
    except OSError as e:
        print(f"  (could not read {path}: {e})")


def inside(ip, net):
    if net is None:
        return None
    try:
        return ipaddress.ip_address(ip) in net
    except ValueError:
        return False


def report_log(log_glob, hours, net):
    """Who reached /kiosk and who was turned away, by address."""
    problems = []
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    paths = sorted(glob.glob(log_glob))

    print(f"\nWHO REACHED /kiosk (last {hours}h, from {log_glob})")
    if not paths:
        print("  No access log found. On PythonAnywhere the logs are in /var/log;")
        print("  run this there, or pass --log.")
        return ["No access log matched, so who is reaching /kiosk cannot be confirmed."]

    seen = defaultdict(lambda: {"ok": 0, "refused": 0, "first": None, "last": None})
    lock_is_working = False
    for path in recent_log_files(paths, since):
        for ip, when, _req, status in kiosk_hits(path, since):
            row = seen[ip]
            row["refused" if status >= 400 else "ok"] += 1
            if row["first"] is None or when < row["first"]:
                row["first"] = when
            if row["last"] is None or when > row["last"]:
                row["last"] = when

    if not seen:
        print(f"  Nothing hit /kiosk in the last {hours} hours.")
        return problems

    for ip, row in sorted(seen.items(), key=lambda kv: -(kv[1]["ok"] + kv[1]["refused"])):
        within = inside(ip, net)
        where = "" if within is None else ("  [inside the allow-list]" if within
                                           else "  [OUTSIDE the allow-list]")
        print(f"  {ip:<40} {row['ok']:>4} allowed, {row['refused']:>4} refused"
              f"   last {row['last']:%Y-%m-%d %H:%M UTC}{where}")
        if row["ok"] and within is False:
            problems.append(f"{ip} reached /kiosk successfully from outside the allow-list.")
        if row["ok"] and within is True:
            lock_is_working = True

    # A refused address is either the club or a scanner, and NOTHING in the log
    # distinguishes them: /kiosk is unauthenticated, so a 404 carries no identity.
    # An earlier version suppressed this list whenever something inside the
    # allow-list was being served, on the theory that the lock must then be
    # working -- which is wrong in the one case that matters. When the allow-list
    # holds the wrong address, that address is admitted, the club is refused, and
    # the list would have been hidden exactly when it was needed. So it is always
    # printed, with times, and the operator matches a time against when they
    # tried. That is the only reliable discriminator, and it belongs to the
    # person who knows when they were standing at the club.
    refused_out = [ip for ip, row in seen.items()
                   if row["refused"] and not row["ok"] and inside(ip, net) is False]
    if refused_out:
        print("\n  Refused, and outside the allow-list:")
        for ip in sorted(refused_out, key=lambda i: seen[i]["last"], reverse=True):
            print(f"    {ip}/32   last seen {seen[ip]['last']:%H:%M UTC}")
        if lock_is_working:
            print("  Something inside the allow-list IS being served, so these are most")
            print("  likely scanners — /kiosk is found by anything that crawls. But if you")
            print("  have just tried from the club and got a 404, one of them is you.")
        else:
            print("  Nothing inside the allow-list is getting in at all. If you have just")
            print("  tried from the club, one of these IS the club, and it is what")
            print("  KIOSK_ALLOWED_IP should hold as a /32.")
        print("  Match the time above against when you tried; nothing else can tell them")
        print("  apart, because an unauthenticated 404 carries no identity.")
    return problems


def main():
    args = parse_args()
    secrets, error = load_secrets(args.config)
    if error:
        print(f"PROBLEM: {error}")
        return 1

    problems, net = report_control(secrets)
    problems += report_log(args.log, args.hours, net)

    if problems:
        print("\nPROBLEMS")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("\nNothing wrong found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
