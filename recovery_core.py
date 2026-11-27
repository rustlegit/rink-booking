#!/usr/bin/env python3
# recovery_core.py — the retrieval half of the backup system, standard library only.
#
# recover.py is the menu a deputy runs during a recovery. This module is what it
# stands on: reading secrets.toml, listing and downloading from Backblaze B2,
# checking a database file, and reporting what is in one.
#
# TWO RULES SHAPE THIS FILE, both from the design in
# Claude-produced/recovery-menu-design.txt:
#
#   1. STANDARD LIBRARY ONLY, and nothing under app/. Importing anything from the
#      app package runs app/__init__.py, which needs Flask — and a recovery
#      happens on exactly the days the app will not start. B2 is spoken to with
#      urllib rather than requests for the same reason, and because urllib
#      honours the proxy setting a PythonAnywhere free account needs, so the same
#      code works on the practice account.
#
#   2. ONE COPY OF EACH FUNCTION. app/backup.py imports the four retrieval
#      functions from here rather than keeping its own, so the running site and
#      the recovery program can never disagree about what a sound backup is.
#      The UPLOAD half stays in app/backup.py: it runs inside the app, where
#      requests is already a dependency and the retry logic belongs.
#
# Nothing in this module writes db/rink.db, and nothing in it prints. Callers
# print, so that recover.py can put the same text on the screen and in its log.

import json
import os
import re
import sqlite3
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# The repository root — this file sits at the top of it, beside recover.py.
ROOT = Path(__file__).resolve().parent

SECRETS_PATH       = ROOT / "config" / "secrets.toml"
CLUB_SETTINGS_PATH = ROOT / "config" / "club_settings.toml"
MIGRATIONS_DIR     = ROOT / "migrations" / "versions"
MAINTENANCE_FILE   = ROOT / "MAINTENANCE"
LOGS_DIR           = ROOT / "logs"

# The web app's WSGI file, found by shape rather than by name: each
# PythonAnywhere account has exactly one, named after the account, so the same
# pattern serves the club's account and the practice one.
WSGI_GLOB = "/var/www/*_wsgi.py"

# Where PythonAnywhere keeps virtualenvs. The menu runs on the system Python and
# needs the app's own only for `flask db upgrade` and run_backup.py.
VIRTUALENVS_DIR = Path(os.path.expanduser("~/.virtualenvs"))

# Where each kind of file lives in the B2 bucket. The same three prefixes as
# app/backup.py, which imports them from here.
DB_BACKUP_PREFIX    = "db-backups/"
CODE_ARCHIVE_PREFIX = "code-archives/"
SNAPSHOT_PREFIX     = "sheet-snapshots/"

# A nightly backup should never be older than this. 27h = the 24h cycle plus a
# 3h allowance for a late or slow run. Same figure the staff panel badge uses.
STALE_HOURS = 27

# Where a fetched backup is downloaded to. Outside the application directory on
# purpose: a fetched backup is the entire membership in readable form.
FETCH_DIR = Path(os.path.expanduser("~/restore"))

# Copies of the live database taken before a bulk upload, and the name a
# recovery gives the database it is replacing.
PRE_CHANGE_DIRNAME = "pre-change"
BROKEN_PREFIX      = "rink-broken-"
# The files SQLite keeps beside a database while a write is unfinished.
SQLITE_COMPANIONS  = ("-journal", "-wal", "-shm")

B2_AUTHORIZE_URL = "https://api.backblazeb2.com/b2api/v3/b2_authorize_account"

# Network timeout, in seconds, for each B2 call.
TIMEOUT = 60


class RecoveryError(Exception):
    """Something the deputy can act on: a missing file, a refused key, a bad name.

    Raised instead of letting a library exception reach the screen. recover.py
    prints the message and never a traceback.
    """


# --- secrets.toml ------------------------------------------------------------

def read_secrets(path=None):
    """Parse config/secrets.toml and return it as a dict.

    The path defaults to SECRETS_PATH, but is looked up when the function RUNS
    rather than taken as a default argument, which would bind the module's value
    once at import and leave a test pointed at a temporary file quietly reading
    the real one.

    Read here rather than through config.py because config.py validates the whole
    configuration and exits the process when anything required is missing — which
    during a recovery would stop the menu over a value the deputy does not need.
    A file that will not parse is reported with the line tomllib names, because
    that is the one thing that turns "the site is down" into a two-minute fix.
    """
    path = Path(path) if path else SECRETS_PATH
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError:
        raise RecoveryError(f"{path} is not there. The site cannot run without it.")
    except tomllib.TOMLDecodeError as e:
        raise RecoveryError(f"{path} will not parse: {e}")
    except OSError as e:
        raise RecoveryError(f"{path} could not be read: {e}")


def database_path(secrets):
    """The SQLite file DATABASE_URL names, as an absolute Path.

    Production names an absolute path. A relative one is resolved against the
    repository root and not against the current directory, because a recovery is
    run from a console that opens in the home directory, and a path shown on the
    screen has to be the file the site is actually serving.
    """
    url = (secrets.get("DATABASE_URL") or "").strip()
    if not url:
        raise RecoveryError("DATABASE_URL is blank in config/secrets.toml.")
    if url.startswith("sqlite:///"):
        url = url[len("sqlite:///"):]
    elif url.startswith("sqlite://"):
        url = url[len("sqlite://"):]
    path = Path(os.path.expanduser(url))
    return path if path.is_absolute() else (ROOT / path)


def b2_credentials(secrets):
    """(key_id, application_key, bucket_name), or raise if any is blank."""
    key_id  = (secrets.get("B2_KEY_ID") or "").strip()
    app_key = (secrets.get("B2_APPLICATION_KEY") or "").strip()
    bucket  = (secrets.get("B2_BUCKET_NAME") or "").strip()
    if not (key_id and app_key and bucket):
        raise RecoveryError(
            "Backblaze is not configured in config/secrets.toml "
            "(B2_KEY_ID, B2_APPLICATION_KEY or B2_BUCKET_NAME is blank)."
        )
    return key_id, app_key, bucket


def is_practice_instance(secrets):
    """True when this is the practice copy of the system, not the club's.

    DEMO_MODE in secrets.toml is what already marks a practice instance: it puts
    the orange banner on every page so that nobody takes a booking made there for
    a real one. It answers the same question here.
    """
    value = secrets.get("DEMO_MODE", False)
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def which_instance(secrets):
    """Whether this is the club's own system. ("club"|"other"|"unknown", detail).

    Asked before anything that writes OUTWARD — to the club's Backblaze bucket —
    because a practice account's secrets.toml names that same bucket, which is
    how it fetches the club's backups to restore.

    Two tests, because the first one can be absent. DEMO_MODE is the flag a
    practice instance is supposed to carry, and on the practice account on 20 September
    2026 it was not set: nothing in docs/ ever said to set it. So the test that
    decides is structural — the domain this web app actually serves against the
    club's own address — and it needs nothing to have been remembered.
    """
    if is_practice_instance(secrets):
        return "other", "DEMO_MODE is set in config/secrets.toml"
    try:
        serving = served_domain().lower()
    except RecoveryError as e:
        return "unknown", str(e)

    club = ""
    try:
        with open(CLUB_SETTINGS_PATH, "rb") as fh:
            club = tomllib.load(fh).get("club", {}).get("booking_url", "")
    except Exception:
        pass
    club = (club or "").strip().rstrip("/").lower()
    for scheme in ("https://", "http://"):
        if club.startswith(scheme):
            club = club[len(scheme):]
    if not club:
        return "unknown", "club_settings.toml names no booking_url to compare with"
    if serving == club:
        return "club", f"this web app serves {serving}, which is the club's address"
    return "other", (f"this web app serves {serving}, and the club's address is {club}")


def club_timezone():
    """The club's timezone name from club_settings.toml, defaulting to London.

    club_settings.toml is committed, so it is always present; the default is here
    for a recovery running from a clone that predates the setting.
    """
    try:
        with open(CLUB_SETTINGS_PATH, "rb") as fh:
            return tomllib.load(fh).get("club", {}).get("timezone", "Europe/London")
    except Exception:
        return "Europe/London"


# --- Backblaze B2, over urllib ----------------------------------------------

def _b2_post(url, token, payload):
    """POST a JSON body to a B2 API endpoint and return the parsed reply."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Authorization": token,
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def b2_authorize(key_id, app_key):
    """Authorize with B2 and return the parsed b2_authorize_account reply.

    A refused key is the single most likely Backblaze failure during a recovery —
    the key in secrets.toml has been revoked, or the file is from an old
    printout — so it is named as that rather than reported as an HTTP 401.
    """
    import base64
    basic = base64.b64encode(f"{key_id}:{app_key}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(B2_AUTHORIZE_URL, headers={
        "Authorization": f"Basic {basic}",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise RecoveryError(
                "Backblaze refused the key in config/secrets.toml. The key has "
                "been changed or revoked. The BACKBLAZE MASTER LOGIN on the "
                "credentials card makes a new one."
            )
        raise RecoveryError(f"Backblaze answered {e.code} {e.reason} to the login.")
    except urllib.error.URLError as e:
        raise RecoveryError(f"Backblaze could not be reached: {e.reason}")


def _api_url(auth):
    """The per-account storage API base URL from an authorize reply (v3)."""
    return auth["apiInfo"]["storageApi"]["apiUrl"]


def b2_bucket_id(auth, bucket_name):
    """Resolve a bucket name to its id."""
    try:
        body = _b2_post(f"{_api_url(auth)}/b2api/v3/b2_list_buckets",
                        auth["authorizationToken"],
                        {"accountId": auth["accountId"], "bucketName": bucket_name})
    except urllib.error.HTTPError as e:
        raise RecoveryError(f"Backblaze answered {e.code} {e.reason} listing the buckets.")
    except urllib.error.URLError as e:
        raise RecoveryError(f"Backblaze could not be reached: {e.reason}")
    for b in body.get("buckets", []):
        if b.get("bucketName") == bucket_name:
            return b["bucketId"]
    raise RecoveryError(
        f"The bucket {bucket_name!r} is not there, or this key cannot see it."
    )


def list_b2_files(key_id, app_key, bucket, prefix=DB_BACKUP_PREFIX, limit=1000):
    """List what is in the bucket under `prefix`, newest first.

    Each entry is a dict: file_name, size (bytes), uploaded (aware UTC datetime),
    age_hours (float).
    """
    auth      = b2_authorize(key_id, app_key)
    bucket_id = b2_bucket_id(auth, bucket)
    url       = f"{_api_url(auth)}/b2api/v3/b2_list_file_names"
    token     = auth["authorizationToken"]

    files = []
    start = None
    while True:
        payload = {"bucketId": bucket_id, "prefix": prefix, "maxFileCount": 1000}
        if start:
            payload["startFileName"] = start
        try:
            body = _b2_post(url, token, payload)
        except urllib.error.HTTPError as e:
            raise RecoveryError(f"Backblaze answered {e.code} {e.reason} listing the files.")
        except urllib.error.URLError as e:
            raise RecoveryError(f"Backblaze could not be reached: {e.reason}")
        now = datetime.now(timezone.utc)
        for f in body.get("files", []):
            uploaded = datetime.fromtimestamp(f.get("uploadTimestamp", 0) / 1000.0,
                                              tz=timezone.utc)
            files.append({
                "file_name": f["fileName"],
                "size":      f.get("contentLength", 0),
                "uploaded":  uploaded,
                "age_hours": (now - uploaded).total_seconds() / 3600.0,
            })
        # Every page, whatever the limit: names come back oldest first, so
        # stopping early would leave out the newest.
        start = body.get("nextFileName")
        if not start:
            break

    files.sort(key=lambda f: f["uploaded"], reverse=True)
    return files[:limit]


def download_b2_file(key_id, app_key, bucket, file_name, dest_path):
    """Download one file from the bucket to `dest_path`. Returns bytes written.

    Streams to disk, so the size of the database is never the limit, and refuses
    to overwrite: at restore time the file already there may be the only copy of
    something.
    """
    dest_path = Path(dest_path)
    if dest_path.exists():
        raise RecoveryError(f"{dest_path} is already here. Nothing has been downloaded again.")
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise RecoveryError(f"The folder {dest_path.parent} could not be made: {e}")

    auth = b2_authorize(key_id, app_key)
    url = (f"{auth['apiInfo']['storageApi']['downloadUrl']}/file/{bucket}/"
           f"{urllib.parse.quote(file_name, safe='/')}")
    req = urllib.request.Request(url, headers={"Authorization": auth["authorizationToken"]})

    # Written under a .part name and renamed only once every byte has arrived,
    # so a file at dest_path is always a whole download. A connection that drops
    # ends read() quietly rather than raising, hence the length check.
    part_path = Path(str(dest_path) + ".part")
    written = 0
    complete = False
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp, \
             open(part_path, "wb") as fh:
            expected = resp.headers.get("Content-Length")
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                written += len(chunk)
        if expected is not None and written != int(expected):
            raise RecoveryError(
                f"The download stopped short: {human_size(written)} of "
                f"{human_size(int(expected))} arrived. Nothing was kept. Choose the "
                "same backup again to fetch it again.")
        os.replace(part_path, dest_path)
        complete = True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise RecoveryError(f"There is no file called {file_name} in the bucket.")
        raise RecoveryError(f"Backblaze answered {e.code} {e.reason} to the download.")
    except urllib.error.URLError as e:
        raise RecoveryError(f"Backblaze could not be reached: {e.reason}")
    except OSError as e:
        raise RecoveryError(f"The download could not be written to disk: {e}")
    finally:
        # Any way out but success, Ctrl-C included, leaves nothing behind.
        if not complete:
            _remove_quietly(part_path)
    return written


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


# --- reading a database file -------------------------------------------------

def check_database_integrity(path):
    """Run SQLite's own integrity check on the file at `path`.

    Returns (ok: bool, detail: str). Never raises for a bad database — an
    unreadable or non-SQLite file is reported as a failure, because that is
    exactly the answer the caller needs.

    Two deliberate details:
      * A missing or empty file is rejected up front. sqlite3.connect() CREATES
        an empty database at a path that does not exist, and an empty database
        passes integrity_check — so without this, a download that silently
        produced nothing would be reported sound.
      * The file is opened read-only. Opening a database that has a hot journal
        read-write triggers crash recovery, which rewrites the very file we are
        being asked to judge.
    """
    path = str(path)
    if not os.path.exists(path):
        return False, f"file does not exist: {path}"
    if os.path.getsize(path) == 0:
        return False, "file is empty (0 bytes) — the download produced nothing"

    # An unfinished write left beside the file (a worker killed mid-transaction)
    # cannot be rolled back read-only, and a read-only open then fails as if the
    # file were damaged. Judge a copy instead, with the write rolled back the
    # way the app's next open rolls it back on the real file.
    companions = [s for s in SQLITE_COMPANIONS if os.path.exists(path + s)]
    if companions:
        import shutil, tempfile
        tmp = tempfile.mkdtemp(prefix="rink-check-")
        try:
            copy = os.path.join(tmp, "check.db")
            shutil.copy2(path, copy)
            for s in companions:
                shutil.copy2(path + s, copy + s)
            ok, detail = _integrity_check(copy, read_only=False)
        except OSError as e:
            return False, f"could not be copied to be checked: {e}"
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        note = ("an unfinished write was waiting beside it (" + ", ".join(companions)
                + "); it was rolled back on a copy before the check")
        return ok, (f"ok — {note}" if ok else f"{detail} — {note}")

    return _integrity_check(path, read_only=True)


def _integrity_check(path, read_only):
    try:
        if read_only:
            conn = sqlite3.connect(_read_only_uri(path), uri=True)
        else:
            conn = sqlite3.connect(path)
        try:
            rows = conn.execute("PRAGMA integrity_check;").fetchall()
        finally:
            conn.close()
    except Exception as e:
        return False, f"could not be opened as a SQLite database: {e}"

    if len(rows) == 1 and rows[0][0] == "ok":
        return True, "ok"
    return False, "; ".join(str(r[0]) for r in rows[:10])


def describe_database(path):
    """Summarise a database file so a human can judge whether it is the right one.

    Returns a list of (label, value) pairs, all rendered as strings. Missing
    tables are reported rather than raised — a backup old enough to predate a
    table is still a legitimate restore candidate. Read-only, for the same reason
    as check_database_integrity.

    Counts and timestamps only: no member's name, email address or card number
    appears here, which is what lets recover.py tell a deputy that everything it
    prints is safe to paste into Claude.
    """
    out = []
    conn = sqlite3.connect(_read_only_uri(path), uri=True)
    try:
        def scalar(label, sql):
            try:
                row = conn.execute(sql).fetchone()
                out.append((label, "—" if row is None or row[0] is None else str(row[0])))
            except Exception as e:
                out.append((label, f"unavailable ({e})"))

        scalar("Members",             "select count(*) from members")
        scalar("Slots",               "select count(*) from slots")
        scalar("Slots not cancelled", "select count(*) from slots where cancelled_at is null")
        # Stored in UTC; shown in club time, as the deputy holds the damage time.
        def stamp(label, sql):
            scalar(label, sql)
            when = parse_stored_utc(out[-1][1]) if out[-1][1] != "—" else None
            if when is not None:
                out[-1] = (label, f"{club_time(when)} club time")

        stamp("Latest slot created", "select max(created_at) from slots")
        stamp("Latest audit entry",  "select max(timestamp) from booking_audit")
        scalar("Schema version",      "select version_num from alembic_version")
    finally:
        conn.close()
    return out


def schema_version(path):
    """The alembic revision a database file is on, or None if it cannot be read."""
    try:
        conn = sqlite3.connect(_read_only_uri(path), uri=True)
        try:
            row = conn.execute("select version_num from alembic_version").fetchone()
        finally:
            conn.close()
    except Exception:
        return None
    return row[0] if row else None


def latest_audit_entry(path):
    """The newest booking_audit timestamp as an aware UTC datetime, or None.

    Written by app/booking/audit.py as an aware UTC datetime, which SQLite stores
    without its offset, so what comes back is naive and is UTC. This is the one
    figure a deputy writes down after a restore — everything members did after it
    was lost — so the club-time conversion is the program's job and not theirs.
    """
    try:
        conn = sqlite3.connect(_read_only_uri(path), uri=True)
        try:
            row = conn.execute("select max(timestamp) from booking_audit").fetchone()
        finally:
            conn.close()
    except Exception:
        return None
    if not row or not row[0]:
        return None
    return parse_stored_utc(row[0])


def _read_only_uri(path):
    return "file:" + urllib.parse.quote(os.path.abspath(str(path))) + "?mode=ro"


def parse_stored_utc(text):
    """A datetime SQLite handed back, as an aware UTC datetime, or None."""
    text = str(text).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


# --- migrations --------------------------------------------------------------

_REVISION_RE      = re.compile(r"^revision\s*(?::[^=]+)?=\s*['\"]([^'\"]+)['\"]", re.M)
_DOWN_REVISION_RE = re.compile(r"^down_revision\s*(?::[^=]+)?=\s*(.+)$", re.M)


def migration_chain(versions_dir=None):
    """The revisions this copy of the program knows, newest first.

    Returns (chain, problem). `chain` is the list of revision ids from the head
    back to the first migration; `problem` is a sentence when the folder does not
    give exactly one head, and None otherwise.

    Read from the files rather than from Alembic, because Alembic is in the
    virtualenv and this program does not use it. What it is for is the one
    question a deputy cannot answer by looking: is this backup older than the
    program, newer than it, or the same.
    """
    versions_dir = Path(versions_dir) if versions_dir else MIGRATIONS_DIR
    if not versions_dir.is_dir():
        return [], f"{versions_dir} is not there, so the schema version cannot be judged."

    downs = {}
    for f in sorted(versions_dir.glob("*.py")):
        try:
            source = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rev = _REVISION_RE.search(source)
        if not rev:
            continue
        down = _DOWN_REVISION_RE.search(source)
        parent = None
        if down:
            value = down.group(1).strip().rstrip(",")
            m = re.match(r"['\"]([^'\"]+)['\"]", value)
            parent = m.group(1) if m else None
        downs[rev.group(1)] = parent

    if not downs:
        return [], f"{versions_dir} holds no migrations."

    parents = {p for p in downs.values() if p}
    heads = [r for r in downs if r not in parents]
    if len(heads) != 1:
        return [], (f"{versions_dir} gives {len(heads)} heads, not one. "
                    "The migration history has branched.")

    chain = []
    cursor = heads[0]
    seen = set()
    while cursor and cursor in downs and cursor not in seen:
        chain.append(cursor)
        seen.add(cursor)
        cursor = downs[cursor]
    return chain, None


def compare_schema(db_version, chain):
    """Where a database's revision sits against the program's, in words.

    Returns one of "same", "older", "unknown", "none", with a sentence for the
    screen. "unknown" is the case that matters: a revision the program has never
    heard of means the database is NEWER than the code, which is the program
    having been rolled back, and the next steps are taken with Claude.
    """
    if not chain:
        return "none", "The program's own schema version could not be read."
    head = chain[0]
    if db_version is None:
        return "none", "This database records no schema version."
    if db_version == head:
        return "same", f"The same as the program ({head})."
    if db_version in chain:
        steps = chain.index(db_version)
        return "older", (f"Older than the program: {db_version}, which is {steps} "
                         f"{'step' if steps == 1 else 'steps'} behind {head}. "
                         "It can be upgraded.")
    return "unknown", (f"{db_version}, which this program has never heard of. "
                       f"The program is on {head}. That means the database is "
                       "NEWER than the program.")


# --- small renderings shared by the menu -------------------------------------

def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0


def human_age(hours):
    if hours < 1:
        return f"{hours * 60:.0f} min ago"
    if hours < 48:
        return f"{hours:.1f} hours ago"
    return f"{hours / 24:.1f} days ago"


def club_time(dt, tz_name=None):
    """An aware UTC datetime as club time, e.g. "Fri 18 Sep 2026, 3:01pm"."""
    if dt is None:
        return "—"
    from zoneinfo import ZoneInfo
    local = dt.astimezone(ZoneInfo(tz_name or club_timezone()))
    return local.strftime("%a %-d %b %Y, %-I:%M%p").replace("AM", "am").replace("PM", "pm")


def installed_version():
    """The commit this copy of the program is on, and its date.

    RULE 4 of the design: the paper and the screen agree. The version line at the
    top of the menu is what tells a deputy reading a printed runbook whether the
    program in front of them is the one the paper describes. Read from git, which
    is how the program arrives on the server; a copy without git history says so
    rather than claiming a version it cannot prove.
    """
    try:
        done = subprocess.run(
            ["git", "-C", str(ROOT), "log", "-1", "--format=%h %cd", "--date=format:%d %b %Y"],
            capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return "version unknown (git is not available here)"
    if done.returncode != 0 or not done.stdout.strip():
        return "version unknown (this copy has no git history)"
    return done.stdout.strip()


def self_command():
    """How to run this program, as a line a deputy can paste.

    NOT sys.executable when that is a virtualenv's python, which is what it is in
    a console where the virtualenv is active — a developer's console, and
    PythonAnywhere's own Bash console on an account set up that way. This program
    runs on the system Python so that it works on the days the virtualenv does
    not, and a printed line naming the virtualenv, pasted into a fresh console
    later, fails in exactly the case the menu exists for.

    run_restore.py prints sys.executable for the opposite reason: it needs the
    virtualenv, so a bare "python" there names an interpreter that cannot import
    it. The two are not in disagreement; they are two different programs.

    Home is abbreviated so the line stays readable.
    """
    exe = sys.executable or ""
    if not exe or sys.prefix != sys.base_prefix:
        exe = next((p for p in ("/usr/bin/python3.12", "/usr/bin/python3")
                    if os.path.exists(p)), "python3.12")
    home = os.path.expanduser("~")
    if exe.startswith(home + "/"):
        exe = "~" + exe[len(home):]
    script = str(ROOT / "recover.py")
    if script.startswith(home + "/"):
        script = "~" + script[len(home):]
    return f"{exe} {script}"


# --- the public site ---------------------------------------------------------

def served_domain():
    """The domain THIS web app answers on, from the name of its WSGI file.

    PythonAnywhere names that file after the domain, with the dots written as
    underscores: practice_eu_pythonanywhere_com_wsgi.py is
    practice.eu.pythonanywhere.com. Hyphens are kept, and a hostname cannot
    contain an underscore, so the reading back is unambiguous.

    Read from there rather than from club_settings.toml, which is committed and
    therefore says the CLUB's address on every account that has a copy of the
    repository. On the practice account that sent the site check at the club's
    live site — a question about a site that account has nothing to do with.
    """
    stem = wsgi_file().name
    if stem.endswith("_wsgi.py"):
        stem = stem[:-len("_wsgi.py")]
    host = stem.replace("_", ".")
    if "." not in host or " " in host:
        raise RecoveryError(
            f"The web app's file is named {wsgi_file().name}, which does not read "
            "back as a domain, so the site cannot be checked from here.")
    return host


def booking_url():
    """The address a member types for THIS instance, as a full https URL.

    The WSGI file first, because it names the site this account actually serves.
    club_settings.toml is the fallback for a copy of the repository that is not
    on a PythonAnywhere account at all.
    """
    try:
        return "https://" + served_domain()
    except RecoveryError:
        pass
    host = ""
    try:
        with open(CLUB_SETTINGS_PATH, "rb") as fh:
            host = tomllib.load(fh).get("club", {}).get("booking_url", "")
    except Exception:
        pass
    host = (host or "").strip().rstrip("/")
    if not host:
        raise RecoveryError("There is no web app here and club_settings.toml names "
                            "no booking_url, so the public site cannot be checked "
                            "from here.")
    if not host.startswith(("http://", "https://")):
        host = "https://" + host
    return host


def public_site_state(url=None, timeout=20):
    """What a member's browser gets from the site right now, without logging in.

    Returns ("maintenance", detail), ("live", detail), ("blocked", detail) or
    ("unreachable", detail). The maintenance page is the app's own 503 with a
    Retry-After header, which is what tells it apart from a 503 out of the
    hosting platform.

    "blocked" is its own answer because a PythonAnywhere FREE account reaches
    only the services on PythonAnywhere's whitelist. Backblaze is on it; a club's
    own domain is not, and the attempt comes back as a 403 from the proxy. That
    is a fact about the account and not about the site, so it is reported once
    and immediately rather than retried for a minute and then called a failure.
    """
    url = url or booking_url()
    req = urllib.request.Request(url, headers={
        "User-Agent": "recover.py (Palmerston booking system recovery menu)",
        "Cache-Control": "no-cache",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return "live", f"{resp.status} from {url}"
    except urllib.error.HTTPError as e:
        if e.code == 503:
            retry = e.headers.get("Retry-After")
            if retry:
                return "maintenance", f"503 with Retry-After: {retry}"
            # Not the app's page: the hosting platform answers 503 for its own
            # reasons, and that says nothing about maintenance mode.
            return "unreachable", f"503 without the Retry-After header the app sends, from {url}"
        return "unreachable", f"{e.code} {e.reason} from {url}"
    except urllib.error.URLError as e:
        return _proxy_or_unreachable(url, e.reason)
    except OSError as e:
        return _proxy_or_unreachable(url, e)


def _proxy_or_unreachable(url, reason):
    text = str(reason)
    if "tunnel connection failed" in text.lower() or "proxy" in text.lower():
        return "blocked", (f"this account is not allowed to reach {url} "
                           f"({text})")
    return "unreachable", f"{url} could not be reached: {text}"


# --- reloading the web app ---------------------------------------------------

def wsgi_file():
    """The one WSGI file on this account, or a message saying why there is not.

    Touching it reloads a running web app — proved on the practice account on
    19 September 2026, with the startup count steady over two page loads before
    the touch and a new "Application started" eight seconds after it.
    """
    import glob
    found = sorted(glob.glob(WSGI_GLOB))
    if not found:
        raise RecoveryError(
            f"No file matches {WSGI_GLOB}, so the web app cannot be reloaded "
            "from here. Press Reload on the Web page instead.")
    if len(found) > 1:
        raise RecoveryError(
            f"{len(found)} files match {WSGI_GLOB}: {', '.join(found)}. "
            "Press Reload on the Web page instead.")
    return Path(found[0])


def startup_count():
    """How many times the app has logged that it started, in the current logs.

    The two newest log files rather than today's alone: the file is named for the
    date of the record, so a recovery running near midnight would otherwise watch
    a file the next startup line does not go into.
    """
    files = sorted(LOGS_DIR.glob("app-*.log"))[-2:] if LOGS_DIR.is_dir() else []
    total = 0
    for f in files:
        try:
            total += f.read_text(encoding="utf-8", errors="replace").count("Application started")
        except OSError:
            continue
    return total


def touch_wsgi():
    """Touch the WSGI file, which is what makes PythonAnywhere reload the app."""
    path = wsgi_file()
    try:
        os.utime(path, None)
    except OSError as e:
        raise RecoveryError(f"{path} could not be touched: {e}")
    return path


# --- the app's own virtualenv ------------------------------------------------

def virtualenv_program(name):
    """The path to `name` (python, flask) inside the app's virtualenv.

    The menu itself never needs this: it runs on the system Python so that it
    works when the virtualenv does not. Two steps do — the database upgrade and
    taking a backup — because both are the application's own code.

    Found rather than hard-coded, because the practice account's virtualenv is
    not called what the club's is called.
    """
    # Two places, because the server and a machine set up by hand differ:
    # PythonAnywhere keeps virtualenvs in ~/.virtualenvs, and a machine where the
    # repository was cloned and set up by hand keeps one inside the project.
    candidates = []
    if VIRTUALENVS_DIR.is_dir():
        candidates += sorted(VIRTUALENVS_DIR.glob(f"*/bin/{name}"))
    local = ROOT / "venv" / "bin" / name
    if local.exists():
        candidates.append(local)
    candidates = [p for p in candidates if os.access(p, os.X_OK)]
    if not candidates:
        raise RecoveryError(
            f"No {name} was found, in any virtualenv under {VIRTUALENVS_DIR} "
            f"or in {ROOT / 'venv'}.")
    if len(candidates) == 1:
        return candidates[0]
    # Several virtualenvs: the one named after this folder is the app's own.
    preferred = [p for p in candidates if p.parent.parent.name == ROOT.name]
    if len(preferred) == 1:
        return preferred[0]
    raise RecoveryError(
        f"{len(candidates)} virtualenvs hold a {name} and none is clearly this "
        f"program's: {', '.join(str(p) for p in candidates)}.")


def run_program(args, cwd=None, timeout=900):
    """Run a command and return (returncode, combined output as text).

    Output is captured rather than let loose on the screen so that recover.py can
    put the same text in the session log, and so a step that produces nothing can
    say so.
    """
    try:
        done = subprocess.run([str(a) for a in args], cwd=str(cwd or ROOT),
                              capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise RecoveryError(f"{args[0]} is not there.")
    except subprocess.TimeoutExpired:
        raise RecoveryError(f"{args[0]} did not finish within {timeout} seconds.")
    except OSError as e:
        raise RecoveryError(f"{args[0]} could not be run: {e}")
    return done.returncode, (done.stdout or "") + (done.stderr or "")


# --- the copies on this server ----------------------------------------------

def pre_change_copies(secrets):
    """Copies taken before a bulk upload, newest first.

    Each entry is a dict: path, label (the kind of upload), taken (aware UTC
    datetime from the name, falling back to the file's own time), size.
    """
    folder = database_path(secrets).parent / PRE_CHANGE_DIRNAME
    if not folder.is_dir():
        return []
    out = []
    for p in folder.glob("rink-before-*.db"):
        m = re.match(r"^rink-before-(?P<label>.+)-(?P<stamp>\d{8}-\d{6})\.db$", p.name)
        taken = None
        if m:
            try:
                taken = datetime.strptime(m.group("stamp"), "%Y%m%d-%H%M%S").replace(
                    tzinfo=timezone.utc)
            except ValueError:
                taken = None
        if taken is None:
            taken = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
        out.append({
            "path":  p,
            "label": _upload_label(m.group("label")) if m else "upload",
            "taken": taken,
            "size":  p.stat().st_size,
        })
    out.sort(key=lambda c: c["taken"], reverse=True)
    return out


def _upload_label(raw):
    """The kind of upload a copy was taken before, in words for a deputy.

    The label in the filename is what the code that took the copy called it —
    "member-upload", or "batch-" and the booking type's key. Printed raw it comes
    out as "before the batch other", which reads like a typo to anyone who does
    not already know the shape.
    """
    raw = (raw or "").strip()
    if raw.startswith("batch-"):
        kind = raw[len("batch-"):].replace("-", " ").replace("_", " ")
        return f"{kind} batch upload"
    return raw.replace("-", " ").replace("_", " ") or "upload"


def broken_copies(secrets):
    """Databases a recovery set aside, newest first."""
    folder = database_path(secrets).parent
    if not folder.is_dir():
        return []
    return sorted(folder.glob(BROKEN_PREFIX + "*.db"), key=broken_copy_time, reverse=True)


def broken_copy_time(path):
    """When a set-aside copy was set aside, as an aware UTC datetime.

    From its NAME, not from its modification time. The copy is made with the
    file's own timestamps kept, so its modification time is when the database was
    last WRITTEN — which is a different moment, and printing it beside a name
    carrying the other one puts two times on the screen for one file.
    """
    m = re.match(re.escape(BROKEN_PREFIX) + r"(\d{8}-\d{6})\.db$", Path(path).name)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromtimestamp(Path(path).stat().st_mtime, tz=timezone.utc)


def downloaded_files():
    """What is sitting in ~/restore/, oldest name first."""
    if not FETCH_DIR.is_dir():
        return []
    return sorted(p for p in FETCH_DIR.glob("*")
                  if p.is_file() and p.suffix in (".db", ".bundle"))


def install_over_live(source, secrets):
    """Put `source` in place as the live database, keeping what was there.

    Returns (live_path, kept_as) where kept_as is the rink-broken-… copy, or None
    when there was no database to keep. This is the one step in the menu that
    cannot be undone by doing something else, so recover.py asks before calling
    it — and it still keeps the old file rather than trusting that answer.

    The source is COPIED, not moved: a downloaded backup that turns out to be the
    wrong one is wanted again a minute later.
    """
    import shutil
    source = Path(source)
    live   = database_path(secrets)

    ok, detail = check_database_integrity(source)
    if not ok:
        raise RecoveryError(f"{source.name} did not pass its integrity check "
                            f"({detail}), so it has not been installed.")

    kept_as = None
    if live.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        kept_as = live.parent / f"{BROKEN_PREFIX}{stamp}.db"
        try:
            shutil.copy2(live, kept_as)
        except OSError as e:
            raise RecoveryError(
                f"The database that is there now could not be copied aside ({e}), "
                "so nothing has been changed.")
        # An unfinished write beside the old file goes with its copy, so the
        # kept copy can still be rolled back — and so it is not played into the
        # new file at the app's next open.
        for suffix in SQLITE_COMPANIONS:
            companion = Path(str(live) + suffix)
            if companion.exists():
                try:
                    shutil.move(str(companion), str(kept_as) + suffix)
                except OSError as e:
                    raise RecoveryError(
                        f"{companion.name} beside the database could not be moved "
                        f"aside ({e}), so nothing has been installed.")

    # Through SQLite's backup API rather than a file copy: it takes SQLite's
    # locks, so a write from the running app cannot land part-way through, and
    # the live file is replaced in one step rather than written piecemeal.
    # The backup API has to open the live file as its destination, which a
    # truncated or overwritten file refuses. Then the backup is written to a
    # new file beside it and swapped in whole; the Reload that follows the
    # install points the app at it.
    try:
        live.parent.mkdir(parents=True, exist_ok=True)
        _backup_into(source, live)
    except sqlite3.Error:
        staged = live.parent / f".{live.name}.installing"
        try:
            if staged.exists():
                staged.unlink()
            _backup_into(source, staged)
            os.replace(staged, live)
        except (OSError, sqlite3.Error) as e:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                pass
            raise RecoveryError(
                f"{source.name} could not be copied into place: {e}")
    except OSError as e:
        raise RecoveryError(f"{source.name} could not be copied into place: {e}")
    return live, kept_as


def _backup_into(source, dest):
    """Copy the database at source into dest through SQLite's backup API."""
    src = sqlite3.connect(_read_only_uri(source), uri=True)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def move_to_trash(path, secrets):
    """Move a file aside for the daily task to delete on a timer.

    Disposal is a move and not a deletion, and the daily task does the deleting,
    so that nothing in a recovery ever asks anyone to type a destructive command.
    The live database is refused: during a recovery it is one mistyped argument
    away from being swept up with the downloads.
    """
    import shutil
    path = Path(path)
    if not path.exists():
        raise RecoveryError(f"There is nothing at {path} to move.")

    live = database_path(secrets)
    if os.path.realpath(path) == os.path.realpath(live):
        raise RecoveryError(
            f"Refusing to move the live database ({path}). Only copies "
            "downloaded during a recovery are cleared this way.")
    if not _discardable(path, live):
        raise RecoveryError(
            f"Refusing to move {path}. Only these are cleared this way: a "
            f"{BROKEN_PREFIX}… or rink-before-update-… copy in {live.parent}, a "
            f"download in {FETCH_DIR}, or a copy in {ROOT / 'backups'}.")

    trash = live.parent / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = trash / f"{stamp}-{path.name}"
    n = 2
    while dest.exists():
        dest = trash / f"{stamp}-{n}-{path.name}"
        n += 1
    try:
        shutil.move(str(path), str(dest))
        # A kept copy's unfinished write (install_over_live set it beside the
        # copy) goes with it.
        for suffix in SQLITE_COMPANIONS:
            companion = Path(str(path) + suffix)
            if companion.exists():
                shutil.move(str(companion), str(dest) + suffix)
                os.utime(str(dest) + suffix, None)
        # The trash is pruned on file age, and a move keeps the old time: the
        # week runs from now, the discard, as the screen and the runbook say.
        os.utime(dest, None)
    except OSError as e:
        raise RecoveryError(f"{path.name} could not be moved: {e}")
    return dest


def _discardable(path, live):
    """Only the copies a recovery or a window leaves behind: never a folder,
    never a file the site runs on."""
    if not path.is_file():
        return False
    real = Path(os.path.realpath(path))
    name = real.name
    db_dir = Path(os.path.realpath(live.parent))
    if real.parent == db_dir:
        return name.startswith((BROKEN_PREFIX, "rink-before-update-"))
    for folder in (FETCH_DIR, ROOT / "backups"):
        if real.parent == Path(os.path.realpath(folder)):
            return True
    return False


# --- club time in, club time out ---------------------------------------------

def parse_club_time(text):
    """A time a deputy typed, as an aware UTC datetime.

    Accepts what the question asks for — "18 Sep 14:00" — and the obvious
    variations around it, because a deputy under pressure types what comes to
    hand. With no year typed, it is the most recent such date that is not in
    the future — "30 Dec" typed in January is last December. Returns None when
    it cannot be read, and the caller asks again.
    """
    from zoneinfo import ZoneInfo
    text = " ".join((text or "").split())
    if not text:
        return None
    this_year = datetime.now().year
    forms = [
        ("%d %b %Y %H:%M", None), ("%d %B %Y %H:%M", None),
        ("%d %b %H:%M", this_year), ("%d %B %H:%M", this_year),
        ("%Y-%m-%d %H:%M", None),
        ("%d/%m/%Y %H:%M", None), ("%d/%m %H:%M", this_year),
        ("%d %b %Y", None), ("%d %b", this_year), ("%Y-%m-%d", None),
    ]
    for fmt, year in forms:
        try:
            when = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if year is not None:
            when = when.replace(year=year)
        when = when.replace(tzinfo=ZoneInfo(club_timezone())).astimezone(timezone.utc)
        if year is not None and when > datetime.now(timezone.utc):
            try:
                when = (when.astimezone(ZoneInfo(club_timezone()))
                        .replace(year=year - 1).astimezone(timezone.utc))
            except ValueError:
                pass
        return when
    return None
