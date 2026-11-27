# app/backup.py — off-site database backup to Backblaze B2.
#
# Produces a transactionally-consistent SQLite snapshot of the live database and
# uploads it to a B2 bucket over B2's plain HTTPS API. No extra dependency: it
# uses `requests` (already required by the email module) and the standard-library
# sqlite3 online-backup API.
#
# Security model (configured in the B2 console, not here):
#   - The B2 application key has read+write but NOT delete permission, so a
#     compromised server cannot delete existing backups.
#   - The bucket has Object Lock with a default retention period, so uploaded
#     backups are immutable until they age out.
#   - A bucket lifecycle rule deletes files older than db_backup_retention_days.
#
# Driven once a day by run_backup.py as a PythonAnywhere scheduled task. If the
# B2 credentials are blank, the run is skipped with a warning (the system is
# usable before B2 is wired up — same pattern as the email debug provider).

import hashlib
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone

import requests

import recovery_core
from app.email import send_email, alert_recipient

# B2 account authorization is always made to this fixed host; it returns the
# per-account apiUrl used for every subsequent call.
B2_AUTHORIZE_URL = "https://api.backblazeb2.com/b2api/v3/b2_authorize_account"

# Network timeout (seconds) for each B2 HTTPS call.
_TIMEOUT = 60

# An upload URL from b2_get_upload_url points at ONE storage pod, and B2 treats a
# busy or briefly unavailable pod as routine: their documentation says to answer a
# 503/500/429 (or a 401 expired upload token) by asking for a NEW upload URL —
# which lands on a different pod — and trying again. Their own SDKs do this
# silently. This module speaks the HTTPS API directly to avoid that dependency,
# so it has to do the same itself; without it one busy pod loses a whole night's
# backup and alerts the admin about a condition B2 considers normal.
_UPLOAD_ATTEMPTS = 3
_RETRY_STATUSES  = frozenset({401, 408, 429, 500, 502, 503, 504})
_RETRY_BACKOFF   = (2, 8)   # seconds to wait after attempts 1 and 2

# Where each kind of file lives in the bucket. Defined once, in recovery_core,
# because the uploads here, the nightly health check and the recovery menu must
# all name the same folders — and a prefix typed out twice is a check that can
# quietly end up watching a folder nothing writes to any more.
DB_BACKUP_PREFIX    = recovery_core.DB_BACKUP_PREFIX
CODE_ARCHIVE_PREFIX = recovery_core.CODE_ARCHIVE_PREFIX
SNAPSHOT_PREFIX     = recovery_core.SNAPSHOT_PREFIX

# How old the newest backup may be before the staff panel calls it stale. This is
# a badge on a screen, so it wants slack rather than precision: at exactly 24 it
# would light up every night in the hour before the 03:00 backup renewed it. The
# recovery menu warns at the same figure, so it is kept in one place.
_STALE_HOURS = recovery_core.STALE_HOURS

# The same question asked by the nightly health check, which needs a tighter
# answer than the badge does. It must be under the 24-hour gap between backups,
# or a whole missed night fits inside the tolerance and is never reported.
#
# This bit the club on 31 Jul 2026: the check shared the 27 above, chosen when
# the daily-jobs task ran at 02:00 UTC (23h healthy, 47h after one miss). The
# task later moved to 05:01, which put a healthy backup at ~2h and a missed night
# at ~26h — inside 27, so the check stayed silent and only spoke up after a
# SECOND consecutive miss. The threshold was coupled to a scheduled-task time
# nothing in the code can see, and the time changed without it.
#
# 24 is correct for both times rather than tuned to the current one: healthy is
# 2h at 05:01 and 23h at 02:00, one miss is 26h and 47h. What it spends is
# tolerance for a *late* backup — at 05:01 the 03:00 task may slip two hours
# before it looks missed. That is the right way round. A late backup reported as
# missing costs a glance at the task log; a missing backup reported as fine is
# the failure this whole check exists to catch.
_HEALTH_STALE_HOURS = 24


class BackupError(Exception):
    """Raised when a backup cannot be produced or uploaded."""


def run_backup(app):
    """Snapshot the database and upload it to B2. Daily scheduled-task entry point.

    Skips (with a warning) when B2 is not configured. On any failure, emails the
    admin an alert and re-raises so the scheduled-task log shows the traceback.
    """
    with app.app_context():
        cfg     = app.config["APP_CONFIG"]
        key_id  = cfg.get("B2_KEY_ID", "")
        app_key = cfg.get("B2_APPLICATION_KEY", "")
        bucket  = cfg.get("B2_BUCKET_NAME", "")

        if not (key_id and app_key and bucket):
            # On the live system a blank B2 line is a fault (lost in a
            # secrets.toml edit), not "not set up yet": it alerts and fails.
            if _is_production(app):
                e = BackupError("B2 not configured: B2_KEY_ID, B2_APPLICATION_KEY or "
                                "B2_BUCKET_NAME is blank in secrets.toml")
                _send_failure_alert(app, e)
                raise e
            app.logger.warning(
                "DB backup skipped: B2 not configured (B2_KEY_ID / "
                "B2_APPLICATION_KEY / B2_BUCKET_NAME blank in secrets.toml)."
            )
            return

        # One timestamp for both uploads. The database backup and the code
        # archive taken beside it carry the identical stamp, which is the whole
        # of the pairing scheme: whoever restores rink-20260722-030314.db knows
        # without looking anything up that rink-code-20260722-030314.bundle is
        # the program that was running when it was taken.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")

        try:
            file_name, size, retries = _snapshot_and_upload(app, stamp)
            _record_backup_success(app, file_name, size)
            app.logger.info(f"DB backup uploaded to B2: {file_name} ({size} bytes)")
            alert_if_near_miss(app, "database backup", file_name, retries)
        except Exception as e:
            app.logger.error(f"DB backup FAILED: {e}")
            _send_failure_alert(app, e)
            raise

        # Deliberately after the database is uploaded AND recorded. The database
        # is the irreplaceable half; the code can always be rebuilt from GitHub
        # or a developer's machine. So a code-archive failure must never cost us
        # a database backup that had already succeeded — by this point it is
        # safely in B2 and the staff panel's backup age is already correct.
        try:
            code_name, code_size, code_retries = _bundle_and_upload(app, stamp)
            app.logger.info(f"Code archive uploaded to B2: {code_name} ({code_size} bytes)")
            alert_if_near_miss(app, "code archive", code_name, code_retries)
        except Exception as e:
            app.logger.error(f"Code archive FAILED (database backup was fine): {e}")
            _send_failure_alert(app, e, code_archive=True)
            raise


# --- snapshot + upload orchestration ---------------------------------------

def _snapshot_and_upload(app, stamp):
    """Produce a consistent DB snapshot in a temp file and upload it to B2.

    `stamp` is the shared UTC timestamp naming this night's uploads — see
    run_backup. Returns (b2_file_name, size_bytes, upload_retries). The temp file
    is always removed.
    """
    db_path = _db_path(app)
    if not os.path.exists(db_path):
        raise BackupError(f"database file not found: {db_path}")

    fd, tmp_path = tempfile.mkstemp(prefix="rink-backup-", suffix=".db")
    os.close(fd)
    try:
        _snapshot_database(db_path, tmp_path)

        # "A backup exists" is not the same claim as "a backup restores". The
        # sqlite backup API copies already-corrupt source pages faithfully, and
        # the SHA1 below only proves the bytes arrived intact — so without this
        # check, creeping corruption would upload clean-looking backups night
        # after night until every good one had aged out of the 30-day window,
        # and nobody would learn about it until a restore was attempted.
        # BackupError alerts the admin by email via run_backup's handler.
        ok, detail = check_database_integrity(tmp_path)
        if not ok:
            raise BackupError(
                f"snapshot failed its integrity check, NOT uploaded: {detail}. "
                f"The live database at {db_path} may be damaged — investigate "
                "before the good backups age out of the retention window."
            )

        file_name = f"{DB_BACKUP_PREFIX}rink-{stamp}.db"

        with open(tmp_path, "rb") as fh:
            data = fh.read()

        retries = upload_to_b2(app, file_name, data)
        return file_name, len(data), retries
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def upload_to_b2(app, file_name, data, content_type="application/octet-stream"):
    """Upload `data` to the configured B2 bucket as `file_name`.

    Reusable by any caller (DB backup, PDF snapshot). Raises BackupError if B2
    is not configured; raises on any HTTP failure. Returns the number of upload
    retries needed (0 when it went up first time).
    """
    cfg     = app.config["APP_CONFIG"]
    key_id  = cfg.get("B2_KEY_ID", "")
    app_key = cfg.get("B2_APPLICATION_KEY", "")
    bucket  = cfg.get("B2_BUCKET_NAME", "")
    if not (key_id and app_key and bucket):
        raise BackupError(
            "B2 not configured (B2_KEY_ID / B2_APPLICATION_KEY / B2_BUCKET_NAME blank)"
        )
    # The two calls before the upload get the upload's retry too: a passing
    # fault at 03:00 on either costs the night's copy just the same.
    for attempt in range(1, _UPLOAD_ATTEMPTS + 1):
        try:
            auth = _b2_authorize(key_id, app_key)
            bucket_id = _b2_bucket_id(auth, bucket)
            break
        except requests.exceptions.RequestException as e:
            if attempt == _UPLOAD_ATTEMPTS or not _is_transient(e):
                raise
            delay = _RETRY_BACKOFF[attempt - 1]
            app.logger.warning(
                f"B2 authorize for {file_name} failed on attempt {attempt} of "
                f"{_UPLOAD_ATTEMPTS} ({e}); retrying in {delay}s.")
            time.sleep(delay)
    return _b2_upload(auth, bucket_id, file_name, data, content_type, logger=app.logger)


# --- code archive (the program itself, paired with each database backup) -----
#
# A database backup on its own does not get the club running again: something has
# to read it. P3 in the break-glass runbook — rebuild on a new host — needs the
# program too, and until this existed the only source of that was GitHub, reached
# through the developer's personal account and its two-factor authentication.
# That made the code the one part of recovery a deputy could not obtain alone.
#
# So every night the whole git repository is bundled into a single file and
# uploaded beside the database backup. A bundle is not a snapshot of the current
# files: it is the entire repository, every commit and branch, and `git clone`
# restores a working repo from it. That costs about a megabyte more than a flat
# copy of the current version and buys the ability to go back to *any* version
# without GitHub — which is what a bad deploy actually needs.
#
# No deduplication: an unchanged night uploads an identical bundle. Skipping
# those would save trivial storage and cost two real properties — that the
# archive's date always matches a database backup's date exactly, and that a long
# stable period cannot age out its own only copy.

# Bundling walks the whole object store. Generous, because failing here sends an
# alert email; on PythonAnywhere the real figure is a few seconds.
_GIT_TIMEOUT = 300


def _repo_root():
    """The git checkout this file belongs to (the project directory)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _git(args, cwd):
    """Run a git command, returning its stdout. Raises BackupError on any failure.

    Errors are deliberately specific: at 3am nobody reads this, but the alert
    email it produces should say which git operation failed and why.
    """
    try:
        done = subprocess.run(
            ["git"] + args, cwd=cwd, capture_output=True, text=True,
            timeout=_GIT_TIMEOUT,
        )
    except FileNotFoundError:
        raise BackupError(
            "git is not installed on this server, so the code archive cannot be "
            "made. The database backup is unaffected."
        )
    except subprocess.TimeoutExpired:
        raise BackupError(f"git {' '.join(args)} timed out after {_GIT_TIMEOUT}s")

    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()
        raise BackupError(f"git {' '.join(args)} failed: {detail}")
    return done.stdout.strip()


def _bundle_and_upload(app, stamp):
    """Bundle the whole repository and upload it beside tonight's DB backup.

    Returns (b2_file_name, size_bytes, upload_retries). The temp file is always
    removed.
    """
    root = _repo_root()

    # Not a checkout at all — someone deployed by copying files rather than
    # cloning. Worth saying plainly, because the fix is a deployment change and
    # no amount of retrying will help.
    _git(["rev-parse", "--git-dir"], root)

    # A shallow clone bundles only the history it happens to hold, which would
    # look like a complete archive and silently not be one. Refuse rather than
    # upload something that lies about what it contains.
    if _git(["rev-parse", "--is-shallow-repository"], root) == "true":
        raise BackupError(
            f"the checkout at {root} is shallow, so a bundle would contain only "
            "part of the history. Run 'git fetch --unshallow' on the server."
        )

    fd, tmp_path = tempfile.mkstemp(prefix="rink-code-", suffix=".bundle")
    os.close(fd)
    try:
        # --all takes every ref this checkout has. On the server that is
        # effectively what GitHub has; a developer's unpushed local branches are
        # not here and are not backed up by this.
        _git(["bundle", "create", tmp_path, "--all"], root)

        # `bundle verify` is what `git clone` will do when someone tries to use
        # this in earnest. Running it now means a corrupt bundle is found on a
        # quiet night rather than during a recovery.
        _git(["bundle", "verify", tmp_path], root)

        file_name = f"{CODE_ARCHIVE_PREFIX}rink-code-{stamp}.bundle"
        with open(tmp_path, "rb") as fh:
            data = fh.read()

        retries = upload_to_b2(app, file_name, data)
        return file_name, len(data), retries
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _db_path(app):
    """Filesystem path of the SQLite database, parsed from DATABASE_URL."""
    url = app.config["APP_CONFIG"]["DATABASE_URL"]
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):]
    if url.startswith("sqlite://"):
        return url[len("sqlite://"):]
    return url


def _snapshot_database(db_path, dest_path):
    """Write a transactionally-consistent copy of the live DB using sqlite's
    online backup API — safe to run while the app is serving requests."""
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


# --- B2 HTTPS API ------------------------------------------------------------

def _is_production(app):
    return app.config["APP_CONFIG"].get("ENVIRONMENT", "") == "production"


def _b2_authorize(key_id, app_key):
    """Authorize with B2; returns the parsed b2_authorize_account response."""
    resp = requests.get(B2_AUTHORIZE_URL, auth=(key_id, app_key), timeout=_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def _api_url(auth):
    """The per-account storage API base URL from an authorize response (v3)."""
    return auth["apiInfo"]["storageApi"]["apiUrl"]


def _b2_bucket_id(auth, bucket_name):
    """Resolve a bucket name to its id via b2_list_buckets."""
    url = f"{_api_url(auth)}/b2api/v3/b2_list_buckets"
    headers = {"Authorization": auth["authorizationToken"]}
    payload = {"accountId": auth["accountId"], "bucketName": bucket_name}
    resp = requests.post(url, headers=headers, json=payload, timeout=_TIMEOUT)
    resp.raise_for_status()
    buckets = resp.json().get("buckets", [])
    for b in buckets:
        if b.get("bucketName") == bucket_name:
            return b["bucketId"]
    raise BackupError(f"B2 bucket not found or not accessible: {bucket_name!r}")


def _is_transient(exc):
    """True if `exc` is a B2 failure that a fresh upload URL is likely to fix."""
    if isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
        return True
    resp = getattr(exc, "response", None)
    return resp is not None and resp.status_code in _RETRY_STATUSES


def _b2_upload(auth, bucket_id, file_name, data, content_type="application/octet-stream",
               logger=None):
    """Upload `data` to B2 as `file_name`, retrying transient pod failures.

    Each attempt takes a fresh upload URL, so a retry goes to a different pod —
    reusing the failed one would simply fail again. A retry is logged rather than
    swallowed: if these start appearing nightly, that is a real B2 problem even
    though the backup itself is succeeding.

    Returns the number of retries needed (0 on a clean first attempt), so the
    caller can tell a routine hiccup from a run that nearly didn't happen.
    """
    for attempt in range(1, _UPLOAD_ATTEMPTS + 1):
        try:
            _b2_upload_once(auth, bucket_id, file_name, data, content_type)
            return attempt - 1
        except requests.exceptions.RequestException as e:
            if attempt == _UPLOAD_ATTEMPTS or not _is_transient(e):
                raise
            delay = _RETRY_BACKOFF[attempt - 1]
            if logger is not None:
                logger.warning(
                    f"B2 upload of {file_name} failed on attempt {attempt} of "
                    f"{_UPLOAD_ATTEMPTS} ({e}); retrying in {delay}s with a new upload URL."
                )
            time.sleep(delay)


def _b2_upload_once(auth, bucket_id, file_name, data, content_type="application/octet-stream"):
    """One upload attempt: get an upload URL, then PUT the bytes to it."""
    # Step 1: ask B2 for a one-shot upload URL + token for this bucket.
    gu_url = f"{_api_url(auth)}/b2api/v3/b2_get_upload_url"
    gu_headers = {"Authorization": auth["authorizationToken"]}
    gu_resp = requests.post(
        gu_url, headers=gu_headers, json={"bucketId": bucket_id}, timeout=_TIMEOUT
    )
    gu_resp.raise_for_status()
    gu = gu_resp.json()

    # Step 2: PUT the bytes. The file name goes in a header and must be
    # percent-encoded (forward slashes are kept — B2 treats them as folders).
    headers = {
        "Authorization":     gu["authorizationToken"],
        "X-Bz-File-Name":    urllib.parse.quote(file_name, safe="/"),
        "Content-Type":      content_type,
        "X-Bz-Content-Sha1": hashlib.sha1(data).hexdigest(),
    }
    up_resp = requests.post(gu["uploadUrl"], headers=headers, data=data, timeout=_TIMEOUT)
    up_resp.raise_for_status()


# --- last-backup record (so the staff panel can show its age) ----------------
#
# The alert email only fires when the backup RUNS and fails. A task that has
# been disabled, or a server that never runs it, alerts nobody — silence is
# indistinguishable from success. This record turns that silence into something
# visible: a stamp written on each success, which simply stops being updated if
# the backup stops happening, so the panel's "N days ago" grows until someone
# notices.
#
# A local file rather than a B2 query, because the panel must not depend on a
# network call to render. The trade-off is honest: it records that an upload
# succeeded from this server, not that the object is still in the bucket. The
# monthly `run_restore.py --list` check is what confirms the bucket itself.

BACKUP_STAMP_FILE = "last-backup.json"


def _backup_stamp_path(app):
    return os.path.join(os.path.dirname(_db_path(app)) or ".", BACKUP_STAMP_FILE)


def _record_backup_success(app, file_name, size):
    """Note that a backup succeeded. Never raises — a backup that uploaded but
    could not write its own stamp file has still succeeded, and must not be
    reported as a failure."""
    try:
        import json
        with open(_backup_stamp_path(app), "w") as fh:
            json.dump({
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "file_name":   file_name,
                "size":        size,
            }, fh)
    except Exception as e:
        app.logger.warning(f"Could not write last-backup stamp: {e}")


def last_backup_info(app):
    """When the last successful backup ran, for display in the staff panel.

    Returns None if no backup has ever been recorded, otherwise a dict of
    when (aware UTC datetime), age_hours, file_name, size, and `stale` — True
    once the nightly backup is overdue.
    """
    import json
    try:
        with open(_backup_stamp_path(app)) as fh:
            data = json.load(fh)
        when = datetime.fromisoformat(data["uploaded_at"])
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except Exception:
        return None

    age_hours = (datetime.now(timezone.utc) - when).total_seconds() / 3600.0
    return {
        "when":       when,
        "age_hours":  age_hours,
        "file_name":  data.get("file_name", ""),
        "size":       data.get("size", 0),
        "stale":      age_hours > _STALE_HOURS,
    }


# --- pre-change snapshots (local, immediate undo) ----------------------------
#
# Member syncs and batch uploads rewrite a lot of rows at once, and a wrong file
# is not obvious until afterwards. These copies make the undo local and instant:
# stop the site, copy one file back, reload. B2 remains the off-site safety net
# for the cases where the whole machine is gone.
#
# Deliberately NOT taken before migrations. Those are rarer and riskier, and the
# operator should be made to think rather than trust an automatic net.

PRE_CHANGE_DIR = "pre-change"

# rink-before-{label}-{YYYYMMDD-HHMMSS}.db — the stamp is the fixed-width part,
# so the label is whatever precedes it, hyphens and all.
_SNAPSHOT_NAME_RE = re.compile(r"^rink-before-(?P<label>.+)-\d{8}-\d{6}\.db$")


def snapshot_before_change(app, label):
    """Copy the live database aside before a bulk change. Returns the file path.

    `label` is a short tag naming the operation (e.g. "member-upload"), which ends
    up in the filename so a later reader can tell what was about to happen.

    Raises BackupError if the copy cannot be made or is unsound. Callers must let
    that abort the operation: proceeding with a bulk overwrite when the undo does
    not exist is exactly the situation this is here to prevent.
    """
    db_path = _db_path(app)
    if not os.path.exists(db_path):
        raise BackupError(f"database file not found: {db_path}")

    dest_dir = os.path.join(os.path.dirname(db_path) or ".", PRE_CHANGE_DIR)
    os.makedirs(dest_dir, exist_ok=True)

    safe_label = "".join(c if c.isalnum() or c in "-_" else "-" for c in label)[:40]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(dest_dir, f"rink-before-{safe_label}-{stamp}.db")

    _snapshot_database(db_path, dest)

    ok, detail = check_database_integrity(dest)
    if not ok:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise BackupError(
            f"pre-change snapshot failed its integrity check: {detail}. "
            "The upload has not been applied."
        )

    _prune_pre_change_snapshots(app, dest_dir)
    return dest


def _prune_pre_change_snapshots(app, dest_dir):
    """Delete old pre-change snapshots, by age AND by count.

    Two rules because they guard different things, and they are scoped
    differently for the same reason.

    The count bounds disk use, and it is applied PER LABEL — per kind of upload.
    A single shared cap looks tidier but couples the kinds together: membership
    uploads run far more often than anything else, so a shared cap lets them
    evict the league and match snapshots, and the undo depth for a rarely
    uploaded thing ends up decided by how often an unrelated thing is uploaded.
    Per label, each kind keeps its own depth regardless of its neighbours.

    The age rule stays GLOBAL and applies to every file. These snapshots contain
    every member's personal data, so 30 days is a retention limit and not merely
    a tidy-up; exempting the newest of each label would quietly keep one copy of
    every kind for ever.

    Pruning never raises: failing to tidy up is not a reason to refuse an upload
    whose snapshot was written successfully.
    """
    backup_cfg = app.config["APP_CONFIG"]["SETTINGS"].get("backup", {})
    max_days   = backup_cfg.get("pre_change_snapshot_retention_days", 30)
    max_files  = backup_cfg.get("pre_change_snapshot_max_files_per_label", 50)

    try:
        entries = sorted(
            (os.path.join(dest_dir, f) for f in os.listdir(dest_dir)
             if f.startswith("rink-before-") and f.endswith(".db")),
            key=os.path.getmtime,
            reverse=True,          # newest first
        )
    except OSError:
        return

    # Group by label. The label may itself contain hyphens (batch-mixed_drive),
    # so it cannot be split off — the trailing UTC stamp is the fixed part, and
    # anything that does not match falls into one catch-all group rather than
    # escaping pruning altogether and growing for ever.
    by_label: dict = {}
    for path in entries:                       # already newest-first
        m = _SNAPSHOT_NAME_RE.match(os.path.basename(path))
        by_label.setdefault(m.group("label") if m else None, []).append(path)

    doomed = set()
    for group in by_label.values():
        doomed.update(group[max_files:])

    cutoff = datetime.now(timezone.utc).timestamp() - max_days * 86400
    doomed.update(p for p in entries if os.path.getmtime(p) < cutoff)

    # Never delete the newest: it is the undo for the change being made right
    # now, whatever the settings say.
    doomed.discard(entries[0] if entries else None)

    for path in doomed:
        try:
            os.remove(path)
            app.logger.info(f"Pruned old pre-change snapshot: {os.path.basename(path)}")
        except OSError as e:
            app.logger.warning(f"Could not prune {path}: {e}")


# --- trash (safe disposal of downloaded backups) -----------------------------
#
# A restored backup is the club's entire membership in plain form, so it must
# not linger on the server — but a recovery runbook is no place for `rm -rf`.
# Under pressure, at a console, one stray space in that command deletes
# something that was never meant to go.
#
# So disposal is a MOVE, which is reversible, and the deleting is done by the
# daily task on a timer. Nobody has to remember, and nobody has to type a
# destructive command to do the right thing.

TRASH_DIR = "trash"


def discard_to_trash(app, path):
    """Move a file out of the way for later automatic deletion.

    Returns its new location. The file keeps its name with a timestamp prefix so
    two discards of the same name cannot collide.
    """
    if not os.path.exists(path):
        raise BackupError(f"nothing to discard — file not found: {path}")

    # The live database is one mistyped argument away from being moved into the
    # trash by someone working fast during a recovery — and now that --discard
    # accepts a directory, a single wrong argument could sweep it. It is a
    # reversible move, but a site that has lost its database mid-recovery is the
    # worst possible moment to find that out.
    if os.path.realpath(path) == os.path.realpath(_db_path(app)):
        raise BackupError(
            f"refusing to discard the live database ({path}). Only copies "
            "downloaded by --fetch are discarded this way."
        )

    trash_dir = os.path.join(os.path.dirname(_db_path(app)) or ".", TRASH_DIR)
    os.makedirs(trash_dir, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(trash_dir, f"{stamp}-{os.path.basename(path)}")

    # Two discards of the same filename within one second would otherwise
    # produce the same destination and the second would silently destroy the
    # first — the exact outcome this whole mechanism exists to avoid.
    n = 2
    while os.path.exists(dest):
        dest = os.path.join(trash_dir, f"{stamp}-{n}-{os.path.basename(path)}")
        n += 1

    # shutil.move rather than os.replace: the file being discarded may be on a
    # different filesystem from the database (a scratch directory, /tmp), where
    # os.replace fails.
    import shutil
    shutil.move(path, dest)
    # prune_trash goes by file age and a move keeps the old time: the week in
    # the trash runs from the discard (a file the move made a folder of is
    # left to its own times).
    if os.path.isfile(dest):
        os.utime(dest, None)
    return dest


def prune_trash(app):
    """Delete discarded files past their retention period. Called by the daily
    task, so disposal happens whether or not anyone remembers. Never raises."""
    trash_dir = os.path.join(os.path.dirname(_db_path(app)) or ".", TRASH_DIR)
    if not os.path.isdir(trash_dir):
        return 0

    days = app.config["APP_CONFIG"]["SETTINGS"].get("backup", {}).get(
        "trash_retention_days", 7)
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400

    removed = 0
    try:
        names = os.listdir(trash_dir)
    except OSError:
        return 0

    for name in names:
        path = os.path.join(trash_dir, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
                app.logger.info(f"Deleted discarded file past retention: {name}")
        except OSError as e:
            app.logger.warning(f"Could not delete {path}: {e}")
    return removed


# --- retrieval (shared with recover.py) --------------------------------------
#
# The bodies of these four live in recovery_core.py at the top of the repository.
# That module is standard library only and imports nothing from app/, so the
# recovery menu can run on the days this package will not import — which is when
# a recovery happens. They are wrapped here rather than copied, so the running
# site and the recovery program can never disagree about what a sound backup is.
#
# Recovery stays read-only on this side: these list and download, and verify what
# they downloaded. Nothing in this module ever writes db/rink.db.

def _b2_settings(app):
    """(key_id, application_key, bucket) from config, or raise BackupError."""
    cfg = app.config["APP_CONFIG"]
    key_id  = cfg.get("B2_KEY_ID", "")
    app_key = cfg.get("B2_APPLICATION_KEY", "")
    bucket  = cfg.get("B2_BUCKET_NAME", "")
    if not (key_id and app_key and bucket):
        raise BackupError(
            "B2 not configured (B2_KEY_ID / B2_APPLICATION_KEY / B2_BUCKET_NAME blank)"
        )
    return key_id, app_key, bucket


def list_b2_backups(app, prefix=DB_BACKUP_PREFIX, limit=1000):
    """List objects under `prefix`, newest first.

    Returns a list of dicts: file_name, size (bytes), uploaded (aware UTC
    datetime), age_hours (float). Raises BackupError if B2 is not configured.
    """
    key_id, app_key, bucket = _b2_settings(app)
    try:
        return recovery_core.list_b2_files(key_id, app_key, bucket,
                                           prefix=prefix, limit=limit)
    except recovery_core.RecoveryError as e:
        raise BackupError(str(e))


def download_from_b2(app, file_name, dest_path):
    """Download `file_name` from the configured bucket to `dest_path`.

    Streams to disk so a large database never has to fit in memory. Returns the
    number of bytes written. Refuses to overwrite an existing dest_path — at
    restore time an accidental overwrite could destroy the only copy of
    something.
    """
    key_id, app_key, bucket = _b2_settings(app)
    try:
        return recovery_core.download_b2_file(key_id, app_key, bucket,
                                              file_name, dest_path)
    except recovery_core.RecoveryError as e:
        raise BackupError(str(e))


# Re-exported under their own names because callers import them from here:
# app/backup.py itself checks every snapshot it takes, run_restore.py checks what
# it fetches, and tools/verify_runbook.py reads describe_database's labels.
check_database_integrity = recovery_core.check_database_integrity
describe_database        = recovery_core.describe_database


# --- failure alert -----------------------------------------------------------

def _send_failure_alert(app, error, code_archive=False):
    """Email the admin that the backup failed. Never raises.

    The two halves of the nightly run fail with very different consequences, and
    one alert worded for both would be worse than useless: told "backup FAILED"
    when the database is safely uploaded and only the code archive is missing,
    the natural reaction is to go looking for a lost database.
    """
    try:
        cfg   = app.config["APP_CONFIG"]
        admin = alert_recipient(cfg)
        club  = cfg.get("CLUB_NAME", "the booking system")
        when  = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        short = cfg.get("CLUB_SHORT_NAME", "Rink Booking")

        if code_archive:
            subject = f"[{short}] Code archive FAILED (database backup was OK)"
            body = (
                f"The nightly code archive for {club} failed at {when}.\n\n"
                f"Error: {error}\n\n"
                "IMPORTANT: tonight's DATABASE backup succeeded and is in Backblaze\n"
                "B2 as normal. The members' data is safe. What is missing is the\n"
                "copy of the program itself that is normally stored beside it.\n\n"
                "Nothing is urgent. The code also lives on GitHub and on the\n"
                "developer's machine, so this is a lost convenience rather than a\n"
                "lost backup: a rebuild would need GitHub access until it is fixed.\n"
                "Check the scheduled-task log on PythonAnywhere. The next run will\n"
                "try again automatically.\n"
            )
        else:
            subject = f"[{short}] Database backup FAILED"
            body = (
                f"The scheduled database backup for {club} failed at {when}.\n\n"
                f"Error: {error}\n\n"
                "No backup was uploaded to Backblaze B2 on this run. Please check the\n"
                "scheduled-task log on PythonAnywhere and the B2 credentials in\n"
                "secrets.toml. The next scheduled run will try again automatically.\n"
            )
        send_email(admin, subject, body)
    except Exception as e:  # alerting must never mask the original failure
        try:
            app.logger.error(f"Backup failure-alert email could not be sent: {e}")
        except Exception:
            pass


def alert_if_near_miss(app, what, file_name, retries):
    """Email when an upload succeeded only on its last attempt. Never raises.

    A single recovered retry is deliberately silent — that is the routine pod
    hiccup the retry exists to absorb, and mailing about it would train the
    reader to ignore backup mail. Needing the FINAL attempt is different: one
    more bad pod and there would have been no backup, and that is worth knowing
    before it becomes the night it actually fails.
    """
    if retries < _UPLOAD_ATTEMPTS - 1:
        return
    try:
        cfg   = app.config["APP_CONFIG"]
        admin = alert_recipient(cfg)
        club  = cfg.get("CLUB_NAME", "the booking system")
        short = cfg.get("CLUB_SHORT_NAME", "Rink Booking")
        when  = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        send_email(
            admin,
            f"[{short}] Backup succeeded, but only just",
            f"Tonight's {what} for {club} DID succeed at {when} and is safely in\n"
            f"Backblaze B2 as {file_name}. Nothing is missing and no action is\n"
            "needed today.\n\n"
            f"It is worth knowing because it took {retries + 1} attempts out of "
            f"{_UPLOAD_ATTEMPTS}.\n"
            "Backblaze hands out an upload address pointing at one of its storage\n"
            "machines, and a busy one is normal — the backup just asks for another\n"
            "and tries again. Tonight it used its last try.\n\n"
            "If this email is a one-off, ignore it. If it arrives several nights\n"
            "running, B2 is having a real problem and the backup is closer to\n"
            "failing than the successful runs suggest. The scheduled-task log on\n"
            "PythonAnywhere records each retry.\n",
        )
    except Exception as e:
        try:
            app.logger.error(f"Backup near-miss alert could not be sent: {e}")
        except Exception:
            pass


# --- nightly health check (does the backup still happen at all?) -------------
#
# Every alert above lives INSIDE the backup task, so all of them share one blind
# spot: they can only report a task that ran. A scheduled task that is disabled,
# expired, or lost in a server move fails silently and looks exactly like success.
#
# This check runs from the OTHER scheduled task (run_daily_tasks.py, 05:01 UTC),
# so the two watch each other: whichever one is still running reports the other's
# silence. It asks two independent questions —
#
#   1. the local stamp file: did the backup task run on this server?
#   2. the bucket itself:    did anything actually arrive in B2?
#
# — because either can be true without the other. The stamp proves the server
# believed it uploaded; only the bucket proves there is something to restore.

def run_backup_health_check(app):
    """Email the admin if the nightly backups have stopped arriving. Never raises.

    Silent when healthy. Called once a day from run_daily_tasks(), and by hand
    from a PythonAnywhere console to prove the alert path still reaches someone
    (see docs/deployment-pythonanywhere.txt, Step 12).

    Pushes its own app context. send_email() needs one, and this runs from two
    places with different assumptions: run_daily_tasks() has already entered a
    context, while a manual console call has not. Flask contexts nest safely, so
    establishing one here works for both rather than only the caller we happened
    to test.
    """
    try:
        with app.app_context():
            _run_backup_health_check(app)
    except Exception as e:
        try:
            app.logger.error(f"Backup health check itself failed: {e}")
        except Exception:
            pass


def _run_backup_health_check(app):
    """The health check proper. Requires an app context; see the wrapper above."""
    cfg = app.config["APP_CONFIG"]
    if not (cfg.get("B2_KEY_ID") and cfg.get("B2_APPLICATION_KEY")
            and cfg.get("B2_BUCKET_NAME")):
        if not _is_production(app):
            return  # B2 not wired up on a development copy — the same silence as the backup
        problems = _local_stamp_problems(app) + [
            "B2_KEY_ID, B2_APPLICATION_KEY or B2_BUCKET_NAME is blank in secrets.toml, "
            "so nothing can be backed up off-site"]
    else:
        problems = _local_stamp_problems(app) + _bucket_problems(app)
    if problems:
        _send_health_alert(app, problems)
    else:
        app.logger.info("Backup health check: backups are current.")


def _local_stamp_problems(app):
    """Problems visible from the local last-backup stamp, worst first."""
    info = last_backup_info(app)
    if info is None:
        return ["No backup has ever been recorded on this server "
                f"(no {BACKUP_STAMP_FILE}). The backup task may never have run."]
    # Deliberately not info["stale"], which carries the staff panel's looser
    # threshold. The badge and the alert ask the same question of the same file
    # but answer to different standards; see _HEALTH_STALE_HOURS.
    if info["age_hours"] > _HEALTH_STALE_HOURS:
        return [f"The last backup this server recorded was {info['age_hours']:.0f} "
                f"hours ago ({info['when']:%Y-%m-%d %H:%M UTC}). It should be under "
                f"{_HEALTH_STALE_HOURS}."]
    return []


def _bucket_problems(app):
    """Problems visible from B2 itself, worst first.

    A B2 that cannot be reached is NOT reported as a problem here. That is a fact
    about this check, not about the backups, and reporting it would cry wolf over
    exactly the transient hiccup the upload retry exists to absorb. It costs
    nothing to stay quiet: a real credential or bucket fault also breaks the
    upload an hour later, which alerts loudly through _send_failure_alert.
    """
    checks = [
        (DB_BACKUP_PREFIX,    "database backup"),
        (CODE_ARCHIVE_PREFIX, "code archive"),
        (SNAPSHOT_PREFIX,     "daily-sheet PDF snapshot"),
    ]
    problems = []
    for prefix, label in checks:
        try:
            files = list_b2_backups(app, prefix=prefix, limit=1)
        except Exception as e:
            app.logger.warning(
                f"Backup health check could not list {prefix} in B2 ({e}); "
                "not alerting — tonight's upload would report a real fault."
            )
            continue
        if not files:
            problems.append(f"There is no {label} in B2 at all (nothing under {prefix}).")
        elif files[0]["age_hours"] > _HEALTH_STALE_HOURS:
            problems.append(
                f"The newest {label} in B2 is {files[0]['age_hours']:.0f} hours old "
                f"({files[0]['file_name']}). It should be under {_HEALTH_STALE_HOURS}."
            )
    return problems


def _send_health_alert(app, problems):
    """Email the admin the list of backup problems found. Never raises."""
    try:
        cfg   = app.config["APP_CONFIG"]
        admin = alert_recipient(cfg)
        club  = cfg.get("CLUB_NAME", "the booking system")
        short = cfg.get("CLUB_SHORT_NAME", "Rink Booking")
        when  = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        listed = "\n".join(f"  - {p}" for p in problems)
        send_email(
            admin,
            f"[{short}] Backups are NOT up to date",
            f"The daily check at {when} found that {club}'s off-site backups are\n"
            "not current:\n\n"
            f"{listed}\n\n"
            "This check is deliberately separate from the backup task, so it still\n"
            "reports when the backup task is not running at all — which is the one\n"
            "failure that sends no email of its own.\n\n"
            "What to look at, in order:\n"
            "  1. PythonAnywhere -> Tasks. Is the 03:00 UTC backup task still\n"
            "     listed, enabled, and not expired? Check its log for the last run.\n"
            "  2. The B2 credentials in config/secrets.toml.\n"
            "  3. Run '~/.virtualenvs/rink-booking/bin/python run_restore.py --list' to see what is really in the\n"
            "     bucket.\n\n"
            "Until this is fixed there is no off-site copy newer than the dates\n"
            "above, and the bucket's retention window is still counting down on\n"
            "the copies you do have.\n",
        )
    except Exception as e:
        try:
            app.logger.error(f"Backup health alert could not be sent: {e}")
        except Exception:
            pass
