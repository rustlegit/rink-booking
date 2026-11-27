#!/usr/bin/env python3
"""Answer "is anybody stuck trying to activate?" from a PythonAnywhere console.

    python3 tools/activation_status.py                 # the whole membership
    python3 tools/activation_status.py --member Townsend   # one person's history

Activation fails SILENTLY in two places, which is why a tool is needed at all
rather than a look at the log.

The request form (/auth/activate) answers identically whether or not the email
and membership number matched a member: no email is sent, no row is recorded,
and the member is shown the enter-code page exactly as if it had worked. In the
database a mistyped membership number is therefore indistinguishable from a
member who has not got round to activating yet, and nothing here can separate
them. The log can help a little, since 15 Aug: a request matching nobody writes
'Auth code request matched nobody' with the source address and nothing else —
there is no member to name, because none matched — so it can tell you that
somebody at an address is mistyping, and never which of the names below it was.

The enter-code page can fail with nobody identified. A member who requests a
code in one browser and opens the email in another — a mail app's in-app browser
has its own cookie jar — arrives with no pending member in the session, and the
fallback wants their email and membership number typed in again. If they are not
supplied, or are supplied wrongly, the code is never compared against anything
and auth_code_attempt records the attempt with member_id NULL. To the member this
reads as "the system says my code is wrong" while they are holding a perfectly
live code. That is what the UNATTRIBUTED section below counts, and a home address
appearing there is a member in exactly that position.

What the sections mean:

  HEADLINE       tried_and_stuck is the number to watch. These members typed a
                 code that DID reach their account and still have not activated,
                 so they engaged and it did not work. One is bad luck; a rising
                 number is a problem with the flow, not with the members.

  STUCK          the same people, named, so they can be telephoned.

  UNATTRIBUTED   attempts that reached nobody, grouped by source address. The
                 club's own address is labelled, because those are attempts made
                 on the premises with a steward probably standing there.

  NOT STARTED    active members with no attempt of any kind. Large and harmless
                 early on — it is the ordinary "have not got round to it" pile,
                 with the silently-failed-at-the-request-form members mixed in
                 and no way to tell them apart.

Times are UTC throughout, which is what the database stores and what the
application log records; both are an hour behind the clock a member reads in
summer. Email addresses in the application log are masked to initial-plus-domain
(mask_address in app/email.py), which is enough to CONFIRM which of two members a
line refers to and not enough to name one. So an unattributed attempt cannot be
tied to a person from the log alone: find the 'Email sent' lines near that
timestamp, then take each mask back to the members table — first letter, same
domain, not yet activated — and the candidate list is usually one or two long.

Which database it reads is decided by the machine it runs on: DATABASE_URL from
config/secrets.toml, overridden by database_url in config/dev.toml when that file
is present, exactly as config.py does it. The resolved path is printed first —
reading that line is the check that you are looking at production and not at a
development copy. --db overrides it for reading a backup.

Deliberately does not import the application, so it needs no virtualenv and
starts even when the config is broken.

Reads only. Changes nothing. Exit status 1 if anyone is stuck or any attempt in
the window reached nobody.
"""

import argparse
import ipaddress
import os
import sqlite3
import sys
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DAYS = 7


def parse_args():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--member", metavar="TEXT",
                   help="show one person's activation history; matches on name")
    p.add_argument("--days", type=int, default=DEFAULT_DAYS,
                   help=f"window for unattributed attempts (default {DEFAULT_DAYS})")
    p.add_argument("--names", action="store_true",
                   help="list the NOT STARTED members instead of counting them")
    p.add_argument("--db", metavar="PATH",
                   help="read this database file instead of the configured one")
    p.add_argument("--config", default=os.path.join(ROOT, "config"),
                   help="config directory (default <project>/config)")
    return p.parse_args()


def resolve_database(config_dir, override):
    """Return (path, error). Mirrors config.py: secrets.toml, then dev.toml."""
    if override:
        return override, None

    secrets_path = os.path.join(config_dir, "secrets.toml")
    try:
        with open(secrets_path, "rb") as fh:
            url = tomllib.load(fh).get("DATABASE_URL", "")
    except FileNotFoundError:
        return None, f"No secrets.toml at {secrets_path} — pass --db to name the file."
    except tomllib.TOMLDecodeError as e:
        return None, (f"{secrets_path} will not load: {e}\n"
                      "  This is bigger than activation — the site will 502 on the next "
                      "Reload. Run tools/check_secrets.py, which explains it.")
    except OSError as e:
        return None, f"{secrets_path} could not be read: {e}"

    dev_path = os.path.join(config_dir, "dev.toml")
    if os.path.exists(dev_path):
        try:
            with open(dev_path, "rb") as fh:
                dev = tomllib.load(fh).get("dev", {})
            url = dev.get("database_url", url)
        except (tomllib.TOMLDecodeError, OSError) as e:
            return None, f"{dev_path} could not be read: {e}"

    if not url:
        return None, "DATABASE_URL is not set — pass --db to name the file."
    if not url.startswith("sqlite:///"):
        return None, (f"DATABASE_URL is not SQLite ({url.split('://')[0]}://…) and this "
                      "tool reads the file directly. Pass --db to name a file.")
    return url[len("sqlite:///"):], None


def club_network(config_dir):
    """KIOSK_ALLOWED_IP as a network, so club attempts can be labelled. None if unset."""
    try:
        with open(os.path.join(config_dir, "secrets.toml"), "rb") as fh:
            allowed = str(tomllib.load(fh).get("KIOSK_ALLOWED_IP", "")).strip()
    except (FileNotFoundError, tomllib.TOMLDecodeError, OSError):
        return None
    if not allowed:
        return None
    try:
        return ipaddress.ip_network(allowed, strict=False)
    except ValueError:
        return None


def in_club(ip, net):
    if not ip or net is None:
        return False
    try:
        return ipaddress.ip_address(ip) in net
    except ValueError:
        return False


def report_headline(con):
    """The five numbers. Returns the count of members who tried and are stuck."""
    row = con.execute("""
        select count(*)                                          as active_members,
               sum(first_login_complete)                         as activated,
               sum(first_login_complete = 0)                     as never_activated,
               sum(first_login_complete = 0
                   and id in (select member_id from auth_code_attempt
                              where member_id is not null))      as tried_and_stuck,
               sum(first_login_complete = 0
                   and coalesce(auth_token_expires_at, '')
                       > datetime('now'))                        as holding_live_code
        from members where active = 1
    """).fetchone()

    print("HEADLINE")
    print(f"  Active members:      {row['active_members']}")
    print(f"  Activated:           {row['activated']}")
    print(f"  Never activated:     {row['never_activated']}")
    print(f"  Tried and stuck:     {row['tried_and_stuck']}")
    print(f"  Holding a live code: {row['holding_live_code']}"
          "   (issued within the hour, not yet used)")
    return row["tried_and_stuck"] or 0


def report_stuck(con):
    """Name the members who typed a code that reached their account and are still out."""
    rows = con.execute("""
        select m.id, m.name, m.card_number, m.email,
               count(a.id) as attempts, sum(a.success) as ok,
               max(a.created_at) as last_attempt
        from members m join auth_code_attempt a on a.member_id = m.id
        where m.active = 1 and m.first_login_complete = 0
        group by m.id order by last_attempt desc
    """).fetchall()

    print("\nSTUCK — typed a code against their own account, still not activated")
    if not rows:
        print("  Nobody.")
        return
    for r in rows:
        print(f"  {r['name']} (id {r['id']}, membership {r['card_number']}, {r['email']})")
        print(f"    {r['attempts']} attempt(s), last at {r['last_attempt'][:19]} UTC")
        if r["ok"]:
            print("    GOT A CODE RIGHT and still did not finish — they reached the")
            print("    set-password page and left. Nothing is wrong with their details.")
    print("  Every one of these has a working membership number and email — the codes")
    print("  reached their account. Whatever stopped them is after that point.")


def report_unattributed(con, days, net):
    """Attempts that were never compared against anybody: the wrong-browser signature."""
    rows = con.execute("""
        select ip, count(*) as attempts,
               min(created_at) as first_seen, max(created_at) as last_seen
        from auth_code_attempt
        where member_id is null and created_at >= datetime('now', ?)
        group by ip order by last_seen desc
    """, (f"-{days} days",)).fetchall()

    print(f"\nUNATTRIBUTED — codes typed that reached nobody, last {days} days")
    if not rows:
        print("  None.")
        return 0
    for r in rows:
        where = "  <- the club" if in_club(r["ip"], net) else ""
        print(f"  {r['ip']:<40} {r['attempts']} attempt(s), "
              f"last {r['last_seen'][:19]} UTC{where}")
    print("  Each of these was a live code that was never compared. To put a name to one,")
    print("  grep 'Auth code issued' in the log for the hour before it: that line names")
    print("  the member id outright, and usually the same address asked for the code.")
    print("  Before 15 Aug that line did not exist and the only trace is 'Email sent',")
    print("  masked to initial-plus-domain — take the mask back to the members table")
    print("  (first letter, same domain, not yet activated) for a candidate or two.")
    return len(rows)


def report_not_started(con, names):
    """Active, never activated, never typed a code at all."""
    rows = con.execute("""
        select id, name, card_number, email from members
        where active = 1 and first_login_complete = 0
          and id not in (select member_id from auth_code_attempt
                         where member_id is not null)
        order by name
    """).fetchall()

    print(f"\nNOT STARTED — no attempt of any kind: {len(rows)}")
    if names:
        for r in rows:
            print(f"  {r['name']} (id {r['id']}, membership {r['card_number']}, {r['email']})")
    elif rows:
        print("  Run with --names to list them.")
    print("  Not a fault list. Members who mistyped their details at the request form")
    print("  are in here too, indistinguishable from those who have not tried yet. The")
    print("  log records that such a request happened and from where, never by whom —")
    print("  grep 'matched nobody' to see whether anyone is trying and failing at all.")


def report_member(con, text):
    """One person: account state, then every attempt against their account."""
    members = con.execute("""
        select id, person_id, name, card_number, email, active, first_login_complete,
               password_hash is not null as has_password, password_reset_required,
               auth_token_expires_at
        from members where name like ? order by name
    """, (f"%{text}%",)).fetchall()

    if not members:
        print(f"No member whose name contains {text!r}.")
        return
    for m in members:
        print(f"{m['name']} — id {m['id']}, person_id {m['person_id']}")
        print(f"  Membership number: [{m['card_number']}]")
        print(f"  Email:             [{m['email'] or ''}]")
        print(f"  Active:            {'yes' if m['active'] else 'NO'}")
        print(f"  Activated:         {'yes' if m['first_login_complete'] else 'NOT YET'}")
        print(f"  Password set:      {'yes' if m['has_password'] else 'no'}")
        if m["password_reset_required"]:
            print("  Forced reset:      SET — a card number change is blocking their login")
        print(f"  Live code expires: {m['auth_token_expires_at'] or '-'}")
        print("  [The brackets are there so a stray space or capital in the stored value")
        print("   shows up — either one makes the request form fail silently.]")

        rows = con.execute("""
            select created_at, ip, success from auth_code_attempt
            where member_id = ? order by id
        """, (m["id"],)).fetchall()
        if not rows:
            print("  No code has ever been compared against this account.")
        else:
            print("  Attempts against this account:")
            for r in rows:
                print(f"    {r['created_at'][:19]} UTC  {r['ip']:<40} "
                      f"{'SUCCESS' if r['success'] else 'failed'}")
        print("  An attempt made with no session is NOT listed here — it is in the")
        print("  unattributed rows, because it was never tied to this account.")

        # The kiosk signs in with card number and PIN, not the activation
        # code, so a kiosk-only member shows NOT YET above and no code
        # attempts while using the system every week.
        kiosk = con.execute("""
            select sum(success) as ok, sum(not success) as bad,
                   min(created_at) as first, max(created_at) as last
            from kiosk_pin_attempt where member_id = ?
        """, (m["id"],)).fetchone()
        if not (kiosk["ok"] or kiosk["bad"]):
            print("  Kiosk PIN entries: none on record (the daily jobs prune them after")
            print("  pin_attempt_retention_days, in system_settings.toml).\n")
        else:
            print(f"  Kiosk PIN entries on record: {kiosk['ok']} right, "
                  f"{kiosk['bad']} wrong")
            print(f"    first {kiosk['first'][:19]} UTC, latest {kiosk['last'][:19]} UTC\n")


def main():
    args = parse_args()

    path, error = resolve_database(args.config, args.db)
    if error:
        print(f"PROBLEM: {error}")
        return 1
    if not os.path.exists(path):
        print(f"PROBLEM: no database at {path}")
        return 1

    print(f"Database: {os.path.abspath(path)}\n")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        if args.member:
            report_member(con, args.member)
            return 0

        stuck = report_headline(con)
        report_stuck(con)
        unattributed = report_unattributed(con, args.days, club_network(args.config))
        report_not_started(con, args.names)
    finally:
        con.close()

    if stuck or unattributed:
        print("\nSomebody needs a telephone call. See STUCK and UNATTRIBUTED above.")
        return 1
    print("\nNobody is stuck.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
