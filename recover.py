#!/usr/bin/env python3
# recover.py — the recovery menu. The program that does the typing in a recovery.
#
# Run it on PythonAnywhere from a Bash console, one line:
#
#     python3.12 ~/rink-booking/recover.py
#
# python3.12 and not python3: the plain python3 on a PythonAnywhere system image
# is not necessarily 3.12. There is no virtualenv path to type, because this
# program uses the standard library only — it has to run on the days the site
# does not, and a duplicate key in secrets.toml or a bad deploy stops anything
# that imports the app.
#
# WHO IT IS FOR. A deputy following docs/break-glass-recovery.txt, with Claude
# beside them. The document keeps the judgement — which procedure, which copy —
# and the browser steps. The commands live here.
#
# WHAT IT PROMISES, and these are the rules to keep when changing it:
#
#   * Before every action it prints the command that does the same thing, and
#     every action is also a plain command: recover.py status. The menu is a
#     front on the commands, not a replacement for them.
#   * Everything it prints is safe to paste into Claude. It never prints a
#     member's name, email address or card number, and never a line of
#     secrets.toml. That is what lets the document say one simple thing.
#   * A failure prints what it was doing, the command, the error, and "paste all
#     of this into Claude". No Python traceback reaches the screen.
#   * Every session is written to ~/recovery-log-YYYYMMDD.txt as well as to the
#     screen, for the deputy's notes and for the developer afterwards.
#   * Menu numbers and names are fixed for good. A new choice takes a new number;
#     an old number is never reused. The runbook and the briefing note cite them,
#     and tools/verify_runbook.py checks that they still exist here.
#
# The design, and the decisions taken on it, are in
# Claude-produced/recovery-menu-design.txt.

import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

if sys.version_info < (3, 11):
    sys.stderr.write(
        "This program needs Python 3.11 or newer, and is running on "
        f"{sys.version.split()[0]}.\n"
        "On PythonAnywhere, start it with python3.12:\n"
        "  python3.12 ~/rink-booking/recover.py\n")
    raise SystemExit(2)

sys.path.insert(0, str(Path(__file__).resolve().parent))

import recovery_core as core
from recovery_core import RecoveryError


LOG_PATH = Path(os.path.expanduser(
    datetime.now().strftime("~/recovery-log-%Y%m%d.txt")))


class Screen:
    """Everything the deputy sees, and the same text in the session log.

    One object rather than a bare print so that the log cannot drift from the
    screen: a step that printed without logging would be missing from exactly the
    record the developer reads afterwards.
    """

    def __init__(self, log_path=LOG_PATH):
        self.log_path = log_path
        self._log = None
        try:
            self._log = open(log_path, "a", encoding="utf-8")
        except OSError:
            # A log that cannot be opened is not a reason to stop a recovery.
            self.log_path = None

    def say(self, text=""):
        print(text)
        self._write(text)

    def rule(self, title=None):
        self.say()
        self.say(title if title else "-" * 64)
        if title:
            self.say("-" * len(title))

    def command(self, line):
        """The command that does the same thing as the step about to run."""
        self.say(f"  $ {line}")

    def ask(self, prompt):
        """Put a question, and record both the question and the answer."""
        self._write(prompt)
        try:
            answer = input(prompt)
        except EOFError:
            # No more input (a piped or closed console): every question from
            # here on comes back empty, and a list question comes back out.
            self.at_end = True
            answer = ""
        self._write(f"    [answered: {answer}]")
        return answer.strip()

    def banner(self, when):
        self.say("=" * 64)
        self.say("RECOVERY MENU — Palmerston Indoor Bowls Club booking system")
        self.say(f"{core.installed_version()}")
        self.say(f"Started {when}")
        if self.log_path:
            self.say(f"This session is being written to {self.log_path}")
        self.say("=" * 64)

    def _write(self, text):
        if not self._log:
            return
        try:
            self._log.write(text + "\n")
            self._log.flush()
        except OSError:
            pass


# --- 1 STATUS ----------------------------------------------------------------

def cmd_status(screen):
    """Where things stand. Changes nothing.

    Shown when the program starts as well as from the menu, so the first thing a
    deputy pastes to Claude describes the site. Each part is guarded on its own:
    a database that will not open, or a Backblaze key that is refused, is a thing
    STATUS is meant to REPORT, not a reason for it to stop.
    """
    screen.rule("1 STATUS — where things stand")
    screen.command(f"{core.self_command()} status")
    screen.say()

    _status_maintenance(screen)
    secrets = _status_secrets(screen)
    if secrets is not None:
        _status_database(screen, secrets)
        _status_pre_change(screen, secrets)
        _status_broken_copies(screen, secrets)
    _status_backups(screen, secrets)
    _status_restore_dir(screen)

    screen.say()
    screen.say("Nothing above changed anything. All of it is safe to paste into Claude.")
    return 0


def _status_maintenance(screen):
    on = core.MAINTENANCE_FILE.exists()
    screen.say("MAINTENANCE MODE")
    if on:
        screen.say("  ON — members see the \"Down for a short update\" page. Booking is blocked.")
    else:
        screen.say("  OFF — members are using the site normally.")
    screen.say()


def _status_secrets(screen):
    """Parse secrets.toml, reporting what is wrong with it rather than stopping."""
    screen.say("CONFIG/SECRETS.TOML")
    try:
        secrets = core.read_secrets()
    except RecoveryError as e:
        screen.say(f"  {e}")
        screen.say("  Everything that does not need it carries on below.")
        screen.say()
        return None
    screen.say("  Parses. The site can read its settings.")
    screen.say()
    return secrets


def _status_database(screen, secrets):
    screen.say("THE LIVE DATABASE")
    try:
        path = core.database_path(secrets)
    except RecoveryError as e:
        screen.say(f"  {e}")
        screen.say()
        return

    screen.say(f"  {path}")
    if not path.exists():
        screen.say("  NOT THERE. The site has no database to serve.")
        screen.say("  This is the case break-glass-recovery.txt calls a restore, P1.")
        screen.say()
        return

    screen.say(f"  Size: {core.human_size(path.stat().st_size)}")
    ok, detail = core.check_database_integrity(path)
    if ok:
        screen.say(_integrity_ok(detail))
    else:
        # The two lines below are still worth printing on a damaged file: SQLite
        # reads what it can, and a schema version or a date from a damaged
        # database is the difference between knowing which backup to go back to
        # and guessing. The caveat says where the figures came from.
        screen.say(f"  INTEGRITY CHECK FAILED: {detail}")
        screen.say("  Anything below is read from that damaged file.")

    chain, problem = core.migration_chain()
    if problem:
        screen.say(f"  Schema: {problem}")
    else:
        _, words = core.compare_schema(core.schema_version(path), chain)
        screen.say(f"  Schema: {words}")

    latest = core.latest_audit_entry(path)
    if latest is None:
        screen.say("  Latest booking-record entry: none.")
    else:
        screen.say(f"  Latest booking-record entry: {core.club_time(latest)} (club time).")
    screen.say()


def _status_pre_change(screen, secrets):
    """The copies taken before a bulk upload — what P0 chooses from."""
    screen.say("COPIES TAKEN BEFORE AN UPLOAD")
    try:
        folder = core.database_path(secrets).parent / core.PRE_CHANGE_DIRNAME
    except RecoveryError:
        screen.say("  Cannot be looked for: the database path is not readable.")
        screen.say()
        return
    # Through pre_change_copies, which is what choice 3 lists, so the two cannot
    # give the same file two different times. Reading the modification time here
    # did exactly that on the practice account: a copy named …-185902 was reported a
    # minute EARLIER than the moment its own name records. The copy is written by
    # the web worker and read from a console on another machine over
    # PythonAnywhere's network filesystem, so its mtime is not a clock. The name
    # is stamped by the code that takes the copy, and is.
    copies = core.pre_change_copies(secrets)
    if not copies:
        screen.say(f"  None in {folder}.")
    else:
        newest = copies[0]
        screen.say(f"  {len(copies)} in {folder}.")
        screen.say(f"  Newest: {newest['path'].name}")
        screen.say(f"          taken {core.club_time(newest['taken'])} club time, "
                   f"before the {newest['label']}.")
    screen.say()


def _status_broken_copies(screen, secrets):
    """Databases a previous recovery set aside. They are kept for a few days."""
    try:
        folder = core.database_path(secrets).parent
    except RecoveryError:
        return
    broken = sorted(folder.glob(core.BROKEN_PREFIX + "*.db")) if folder.is_dir() else []
    if not broken:
        return
    screen.say("SET ASIDE BY A PREVIOUS RECOVERY")
    for p in broken:
        screen.say(f"  {p.name} — {core.human_size(p.stat().st_size)}, set aside "
                   f"{core.club_time(core.broken_copy_time(p))} club time")
    screen.say("  Leave these for a few days. TIDY UP says when they go.")
    screen.say()


def _status_backups(screen, secrets):
    screen.say("OFF-SITE BACKUPS (BACKBLAZE)")
    if secrets is None:
        screen.say("  Cannot be looked at: config/secrets.toml did not parse.")
        screen.say()
        return
    try:
        key_id, app_key, bucket = core.b2_credentials(secrets)
        files = core.list_b2_files(key_id, app_key, bucket)
    except RecoveryError as e:
        screen.say(f"  {e}")
        screen.say()
        return

    if not files:
        screen.say(f"  NONE under {core.DB_BACKUP_PREFIX} in the bucket.")
        screen.say("  This is itself a serious finding — see docs/break-glass-recovery.txt.")
        screen.say()
        return

    newest = files[0]
    screen.say(f"  {len(files)} backups. Newest: {newest['file_name']}")
    screen.say(f"  Uploaded {core.club_time(newest['uploaded'])} (club time), "
               f"{core.human_age(newest['age_hours'])}, "
               f"{core.human_size(newest['size'])}.")
    if newest["age_hours"] > core.STALE_HOURS:
        screen.say(f"  THE NEWEST BACKUP IS {core.human_age(newest['age_hours']).upper()}. "
                   f"One is expected within {core.STALE_HOURS} hours.")
        screen.say("  The nightly backup task has stopped. Check the Tasks tab on "
                   "PythonAnywhere.")
        screen.say("  Restoring the newest is still better than nothing.")
    else:
        screen.say("  The nightly backup task is running.")
    screen.say()


def _status_restore_dir(screen):
    screen.say("DOWNLOADED DURING A RECOVERY")
    folder = core.FETCH_DIR
    downloads = sorted(p for p in folder.glob("*")
                       if p.is_file() and p.suffix in (".db", ".bundle")) \
        if folder.is_dir() else []
    if not downloads:
        screen.say(f"  Nothing in {folder}.")
    else:
        for p in downloads:
            screen.say(f"  {p.name} — {core.human_size(p.stat().st_size)}")
        screen.say("  These hold every member's details. TIDY UP clears them.")
    screen.say()


# --- asking, and the two shared steps ----------------------------------------

def _confirm(screen, question):
    """Yes, and only the word yes. Everything else means no.

    RULE 5 of the design: a guard sits only where a step cannot be undone, and
    where one does sit, nothing but "yes" passes it. Not "y" — the three extra
    letters are the whole point of the question.
    """
    return screen.ask(question + " (type yes) ").lower() == "yes"


def _pick(screen, count, what="one"):
    """A number from a numbered list, or None to come back out."""
    while True:
        answer = screen.ask(f"Type the number of the {what}, or 0 to come back out: ")
        if answer == "0" or (not answer and getattr(screen, "at_end", False)):
            return None
        if answer.isdigit() and 1 <= int(answer) <= count:
            return int(answer) - 1
        screen.say(f"  Type a number between 1 and {count}, or 0.")


def _secrets(screen):
    """config/secrets.toml, or stop the step with the reason."""
    return core.read_secrets()


def _ensure_maintenance(screen):
    """Maintenance mode must be on. Offer to turn it on rather than refusing.

    A refusal that sends the deputy back to the menu to do the obvious thing is
    two steps where one will do, and the second one is the one that gets typed
    wrongly.
    """
    if core.MAINTENANCE_FILE.exists():
        screen.say("Maintenance mode is on. Members are seeing the \"Down for a short update\" page.")
        return True
    screen.say("Maintenance mode is OFF, and members are still using the site.")
    if not _confirm(screen, "Turn it on now?"):
        screen.say("Left off. Nothing has been changed.")
        return False
    cmd_maintenance_on(screen)
    return core.MAINTENANCE_FILE.exists()


def _reload_web_app(screen):
    """Reload the web app by touching its WSGI file, and wait for it to say so.

    DECISION 4, settled by test on the practice account: touching
    /var/www/*_wsgi.py reloads a RUNNING web app. The wait is generous because
    the club's account takes about seventy seconds where the practice account
    takes eight — PythonAnywhere cycling a bigger worker, not our startup.
    """
    screen.say()
    screen.say("Reloading the web app, so it picks the database up.")
    before = core.startup_count()
    path = core.touch_wsgi()
    screen.command(f"touch {path}")
    screen.say(f"  Touched {path}. Watching the log for the app to start again.")

    waited = 0
    while waited < 150:
        time.sleep(5)
        waited += 5
        if core.startup_count() > before:
            screen.say(f"  The app started again after {waited} seconds.")
            return True
        if waited % 30 == 0:
            screen.say(f"  Still waiting, {waited} seconds so far. This is normal.")
    screen.say("  No new start has been logged after 150 seconds.")
    screen.say("  Press Reload on the Web page, and carry on when it finishes.")
    return False


def _install_and_finish(screen, source, secrets, description):
    """The tail both P0 and P1 share: install, check, upgrade if needed, reload.

    Everything before this differs — one chooses a copy on the server, the other
    fetches one from Backblaze — and everything from here is the same, including
    the guard, which is the one place in the menu where a step cannot be undone
    by doing something else.
    """
    screen.say()
    screen.say(f"About to install {description}")
    screen.say(f"  over the live database at {core.database_path(secrets)}")
    screen.say("The database that is there now is kept, not overwritten.")
    if not _confirm(screen, "Install it?"):
        screen.say("Nothing has been changed. The live database is as it was.")
        return 1

    screen.command(f"cp {source} {core.database_path(secrets)}")
    live, kept = core.install_over_live(source, secrets)
    if kept:
        screen.say(f"  The database that was there is kept as {kept.name}")
    else:
        screen.say("  There was no database to keep — the file was missing.")
    screen.say(f"  Installed. {live}")

    ok, detail = core.check_database_integrity(live)
    if not ok:
        screen.say(f"  THE INSTALLED FILE FAILED ITS INTEGRITY CHECK: {detail}")
        screen.say("  Paste all of this into Claude before going further.")
        return 2
    screen.say(_integrity_ok(detail))

    if not _upgrade_if_needed(screen, live):
        return 2

    _reload_web_app(screen)
    screen.say()
    screen.say("Next is the recovery check, which says what is now installed.")
    if _confirm(screen, "Run it now?"):
        cmd_recovery_check(screen)
    return 0


def _upgrade_if_needed(screen, live):
    """Bring the installed database to the schema the program is on.

    Returns True to carry on. The case that stops is a database on a revision
    this program has never heard of, which means the database is NEWER than the
    program: the program has been rolled back, and what to do about that is a
    decision taken with Claude and not a step in a menu.
    """
    chain, problem = core.migration_chain()
    if problem:
        screen.say(f"  Schema: {problem}")
        return True

    state, words = core.compare_schema(core.schema_version(live), chain)
    screen.say(f"  Schema: {words}")

    if state == "same":
        return True
    if state in ("unknown", "none"):
        screen.say()
        screen.say("STOPPING HERE. The program cannot upgrade this database.")
        screen.say("Paste all of this into Claude, and say which copy was installed.")
        return False

    screen.say()
    screen.say("The database needs upgrading to match the program.")
    if not _confirm(screen, "Upgrade it now?"):
        screen.say("Left as it is. The site will not run correctly until it is upgraded.")
        return True

    flask = core.virtualenv_program("flask")
    screen.command(f"{flask} --app rink_booking db upgrade")
    code, output = core.run_program([flask, "--app", "rink_booking", "db", "upgrade"])
    for line in output.strip().splitlines():
        screen.say(f"  {line}")
    if code != 0:
        screen.say(f"  The upgrade stopped with exit code {code}.")
        screen.say("  Paste all of this into Claude.")
        return False
    screen.say(f"  Upgraded. The database is now on {core.schema_version(live)}.")
    return True


# --- 2 MAINTENANCE ON, 6 MAINTENANCE OFF -------------------------------------

def cmd_maintenance_on(screen):
    """Put members on the "Down for a short update" page."""
    screen.rule("2 MAINTENANCE ON")
    screen.command(f"touch {core.MAINTENANCE_FILE}")
    if core.MAINTENANCE_FILE.exists():
        screen.say("  It was already on.")
    else:
        try:
            core.MAINTENANCE_FILE.touch()
        except OSError as e:
            raise RecoveryError(f"{core.MAINTENANCE_FILE} could not be created: {e}")
        screen.say(f"  Created {core.MAINTENANCE_FILE}")
    screen.say("  No Reload is needed: the site looks for this file on every visit.")
    _watch_public_site(screen, "maintenance",
                       "the \"Down for a short update\" page", seconds=60)
    return 0


def cmd_maintenance_off(screen):
    """Put members back on the site.

    The question is the guard. Lifting maintenance is what hands the site back to
    the club, so the answer to "did it look right" is the deputy's, taken with
    the grid in front of them, and anything but yes leaves the site where it is.
    """
    screen.rule("6 MAINTENANCE OFF")
    if not core.MAINTENANCE_FILE.exists():
        screen.say("  Maintenance mode is already off. Members are on the site.")
        return 0

    screen.say("Before members come back, two things from the document:")
    screen.say("  - the grid looked right, against the printed sheets;")
    screen.say("  - a test booking worked, and was then cancelled.")
    if not _confirm(screen, "Were both of those done, and both right?"):
        screen.say("Maintenance mode is left ON. Members still see the \"Down for a short update\" page.")
        return 1

    screen.command(f"rm {core.MAINTENANCE_FILE}")
    try:
        core.MAINTENANCE_FILE.unlink()
    except OSError as e:
        raise RecoveryError(f"{core.MAINTENANCE_FILE} could not be removed: {e}")
    screen.say(f"  Removed {core.MAINTENANCE_FILE}")
    _watch_public_site(screen, "live", "the normal site", seconds=120)
    return 0


def _watch_public_site(screen, wanted, description, seconds):
    """Fetch the public address until it shows what it should, or time runs out.

    DECISION 5: the program checks the site itself, so the deputy does not have
    to open a private window to find out whether members are seeing what they
    should. The lag is not symmetrical — the page appears in under half a minute
    and takes longer to go away — which is why this prints as it waits.
    """
    try:
        url = core.booking_url()
    except RecoveryError as e:
        screen.say(f"  {e}")
        return False

    screen.say(f"  Checking what a member gets from {url}")
    waited = 0
    while True:
        state, detail = core.public_site_state(url)
        if state == wanted:
            screen.say(f"  Members are seeing {description} ({detail}).")
            return True
        if state == "blocked":
            # A fact about the account, not about the site. Said once, and the
            # step carries on: the file is what switches the site over, and it
            # is already written.
            screen.say(f"  This account cannot fetch its own site from a console: {detail}")
            screen.say("  PythonAnywhere free accounts reach only the services on their")
            screen.say("  whitelist, which Backblaze is on and a club domain is not.")
            screen.say(f"  Look at {url} in a browser to see {description}.")
            return False
        if waited >= seconds:
            break
        if waited and waited % 15 == 0:
            screen.say(f"  Not yet: {detail}. {waited} seconds so far.")
        time.sleep(5)
        waited += 5

    screen.say(f"  After {seconds} seconds members are still not seeing {description}.")
    screen.say(f"  The last answer was: {detail}")
    screen.say("  Paste this into Claude before going further.")
    return False


# --- 3 UNDO AN UPLOAD --------------------------------------------------------

def cmd_undo_upload(screen):
    """Go back to the copy taken before a bulk upload. The runbook's P0."""
    screen.rule("3 UNDO AN UPLOAD")
    screen.command(f"{core.self_command()} undo")
    secrets = _secrets(screen)
    if not _ensure_maintenance(screen):
        return 1

    copies = core.pre_change_copies(secrets)
    if not copies:
        folder = core.database_path(secrets).parent / core.PRE_CHANGE_DIRNAME
        screen.say()
        screen.say(f"There are no copies in {folder}.")
        screen.say("One is taken automatically before every bulk upload, so a missing")
        screen.say("folder means no upload has been done on this server.")
        screen.say("A backup from Backblaze is the other way back — that is choice 4.")
        return 1

    screen.say()
    screen.say("The copies taken before an upload, newest first:")
    screen.say()
    for i, c in enumerate(copies, 1):
        screen.say(f"  {i}  {c['taken']:%Y-%m-%d %H:%M:%S} UTC   "
                   f"{core.club_time(c['taken'])} club time")
        screen.say(f"     before the {c['label']}, {core.human_size(c['size'])}")
    screen.say()
    screen.say("Take the newest copy that is before the upload that caused the trouble,")
    screen.say("not the oldest one that looks safe: everything after it is lost.")

    while True:
        choice = _pick(screen, len(copies), "copy")
        if choice is None:
            screen.say("Nothing has been changed.")
            return 1
        chosen = copies[choice]
        if _show_candidate(screen, chosen["path"]):
            break
        screen.say("Choose another copy.")

    return _install_and_finish(
        screen, chosen["path"], secrets,
        f"the copy taken before the {chosen['label']} "
        f"at {core.club_time(chosen['taken'])} club time")


def _show_candidate(screen, path):
    """Check a file and show what is in it. False means do not install this one."""
    screen.say()
    screen.say(f"Checking {Path(path).name}")
    ok, detail = core.check_database_integrity(path)
    if not ok:
        screen.say(f"  INTEGRITY CHECK FAILED: {detail}")
        screen.say("  This file must not be installed.")
        return False
    screen.say(_integrity_ok(detail))
    screen.say("  What is in it:")
    figures = core.describe_database(path)
    for label, value in figures:
        screen.say(f"    {label:<22} {value}")
    latest = core.latest_audit_entry(path)
    if latest:
        screen.say(f"    {'Latest booking entry':<22} {core.club_time(latest)} club time")
    # The self-test's own test of a backup: a file with no members is not the
    # club's database, however sound it is.
    members = dict(figures).get("Members", "0")
    if not members.isdigit() or int(members) < 1:
        screen.say(f"  It holds {members} members, so it is not the club's database.")
        screen.say("  This file must not be installed.")
        return False
    return True


# --- 4 RESTORE A BACKUP ------------------------------------------------------

def cmd_restore_backup(screen):
    """Bring a backup down from Backblaze and install it. The runbook's P1."""
    screen.rule("4 RESTORE A BACKUP")
    screen.command(f"{core.self_command()} restore")
    secrets = _secrets(screen)
    if not _ensure_maintenance(screen):
        return 1

    key_id, app_key, bucket = core.b2_credentials(secrets)
    screen.say()
    screen.say("Asking Backblaze what backups there are.")
    files = core.list_b2_files(key_id, app_key, bucket)
    if not files:
        screen.say(f"  There is nothing under {core.DB_BACKUP_PREFIX} in the bucket.")
        screen.say("  This is itself a serious finding — paste it into Claude.")
        return 2

    if files[0]["age_hours"] > core.STALE_HOURS:
        screen.say()
        screen.say(f"  THE NEWEST BACKUP IS {core.human_age(files[0]['age_hours']).upper()}. "
                   f"One is expected within {core.STALE_HOURS} hours.")
        screen.say("  The nightly backup task has stopped. Restoring the newest is")
        screen.say("  still better than nothing.")

    damage = _ask_when_damage_began(screen)
    suggested = _suggest_backup(files, damage)

    screen.say()
    screen.say("The backups, newest first:")
    screen.say()
    for i, f in enumerate(files[:30], 1):
        mark = "  <- suggested" if i - 1 == suggested else ""
        screen.say(f"  {i}  {f['uploaded']:%Y-%m-%d %H:%M:%S} UTC   "
                   f"{core.club_time(f['uploaded'])} club time   "
                   f"{core.human_size(f['size'])}{mark}")
    if len(files) > 30:
        screen.say(f"  ... and {len(files) - 30} older.")
    if damage and suggested is None and files:
        screen.say()
        screen.say("  No backup is from before the time you gave. The oldest is number")
        screen.say(f"  {min(len(files), 30)}. Ask Claude before installing any of them.")
    elif suggested is not None:
        screen.say()
        if damage:
            screen.say("  The suggested one is the newest backup taken BEFORE the time")
            screen.say("  you gave, so it is the most recent copy without the damage.")
        else:
            screen.say("  The suggested one is the newest of all, which is right when the")
            screen.say("  database file itself is damaged.")

    while True:
        choice = _pick(screen, min(len(files), 30), "backup")
        if choice is None:
            screen.say("Nothing has been changed, and nothing has been downloaded.")
            return 1
        chosen = files[choice]
        local = _fetch_backup(screen, secrets, chosen)
        if local and _show_candidate(screen, local):
            break
        screen.say("Choose another backup — the next one down is the usual answer.")

    return _install_and_finish(
        screen, local, secrets,
        f"the backup taken {core.club_time(chosen['uploaded'])} club time")


def _integrity_ok(detail):
    """The line for a file that passed, with the note when an unfinished write
    beside it was rolled back on a copy for the check."""
    line = "  Integrity: ok (SQLite reports no corruption)."
    if detail != "ok":
        line += "\n  " + detail.removeprefix("ok — ").capitalize() + "."
        line += "\n  The site's next open rolls it back on the real file."
    return line


def _ask_when_damage_began(screen):
    """When the trouble started, in club time, or None for a damaged file."""
    screen.say()
    screen.say("When did the damage begin, in club time? Type it as 18 Sep 14:00,")
    screen.say("or press Enter if the database file itself is damaged.")
    for _ in range(3):
        answer = screen.ask("  When: ")
        if not answer:
            return None
        when = core.parse_club_time(answer)
        if when and when > datetime.now(timezone.utc):
            screen.say(f"  That reads as {core.club_time(when)} club time, which has not")
            screen.say("  happened yet. Type when the damage began, as 18 Sep 14:00.")
            continue
        if when:
            screen.say(f"  Reading that as {core.club_time(when)} club time.")
            return when
        screen.say("  That could not be read. Type it as 18 Sep 14:00.")
    screen.say("  Carrying on as though the database file itself is damaged.")
    return None


def _suggest_backup(files, damage):
    """Which backup to point at: newest before the damage, else newest of all."""
    if not files:
        return None
    if damage is None:
        return 0
    for i, f in enumerate(files):
        if f["uploaded"] < damage:
            return i
    return None


def _fetch_backup(screen, secrets, chosen):
    """Download one backup, or reuse the copy already downloaded. Path or None."""
    key_id, app_key, bucket = core.b2_credentials(secrets)
    dest = core.FETCH_DIR / Path(chosen["file_name"]).name
    screen.say()
    if dest.exists():
        screen.say(f"Already downloaded: {dest}")
        screen.say("  That is the same backup, so it is used rather than fetched again.")
        return dest
    screen.command(f"{core.self_command()} fetch {chosen['file_name']}")
    screen.say(f"Downloading {chosen['file_name']}")
    screen.say(f"         to {dest}")
    size = core.download_b2_file(key_id, app_key, bucket, chosen["file_name"], dest)
    screen.say(f"  Downloaded {core.human_size(size)}.")
    return dest


# --- 5 RECOVERY CHECK --------------------------------------------------------

def cmd_recovery_check(screen):
    """What is installed now. The console half of CHECK YOU ARE REALLY RECOVERED."""
    screen.rule("5 RECOVERY CHECK")
    screen.command(f"{core.self_command()} check")
    secrets = _secrets(screen)
    live = core.database_path(secrets)

    screen.say()
    screen.say(f"The live database: {live}")
    if not live.exists():
        screen.say("  NOT THERE. Nothing is installed.")
        return 2

    ok, detail = core.check_database_integrity(live)
    screen.say(_integrity_ok(detail) if ok
               else f"  INTEGRITY CHECK FAILED: {detail}")

    chain, problem = core.migration_chain()
    if problem:
        screen.say(f"  Schema: {problem}")
    else:
        _, words = core.compare_schema(core.schema_version(live), chain)
        screen.say(f"  Schema: {words}")

    screen.say("  What is in it:")
    for label, value in core.describe_database(live):
        screen.say(f"    {label:<22} {value}")

    latest = core.latest_audit_entry(live)
    screen.say()
    if latest:
        screen.say(f"The latest booking-record entry is {core.club_time(latest)} club time.")
        screen.say("Everything members did after this time was lost. Write this time down.")
    else:
        screen.say("There is no booking-record entry in this database at all.")

    screen.say()
    screen.say("The rest of the check is in the document: the grid against the printed")
    screen.say("sheets, a test booking, and the member view.")
    return 0 if ok else 2


# --- 7 TIDY UP ---------------------------------------------------------------

def cmd_tidy_up(screen):
    """Clear the downloads, take a backup, and say what is left behind."""
    screen.rule("7 TIDY UP")
    screen.command(f"{core.self_command()} tidy")
    secrets = _secrets(screen)

    screen.say()
    screen.say("CLEARING WHAT WAS DOWNLOADED")
    downloads = core.downloaded_files()
    if not downloads:
        screen.say(f"  Nothing in {core.FETCH_DIR}.")
    else:
        for p in downloads:
            dest = core.move_to_trash(p, secrets)
            screen.say(f"  Moved {p.name}")
            screen.say(f"     to {dest}")
        screen.say("  These hold members' details. The daily task deletes them on a timer;")
        screen.say("  until then they can be moved back out.")

    screen.say()
    screen.say("TAKING A BACKUP NOW")
    _take_a_backup(screen, secrets)

    screen.say()
    screen.say("LEFT BEHIND ON PURPOSE")
    broken = core.broken_copies(secrets)
    if not broken:
        screen.say("  Nothing. No database was set aside during this recovery.")
    else:
        for p in broken:
            screen.say(f"  {p.name} — {core.human_size(p.stat().st_size)}, set aside "
                       f"{core.club_time(core.broken_copy_time(p))} club time")
        screen.say("  Leave these for a few days, in case a question comes back about")
        screen.say("  what the site held. Then run TIDY UP again, leave the menu with 0,")
        screen.say("  and paste each line below into the console on its own. It puts")
        screen.say("  that copy where the daily task deletes it:")
        for p in broken:
            screen.command(f"{core.self_command()} discard {p}")
    return 0


def _say_program_output(screen, output):
    """Print what a program said, without letting a Python traceback through.

    The header of this file promises that a failure shows what it was doing, the
    command and the error, and no traceback — and then TIDY UP printed one
    verbatim, because it passed run_backup.py's output straight to the screen.
    The exception line itself is the useful part and is kept; the frames above it
    are not, and they are in the application's own log.
    """
    dropped = False
    skipping = False
    for line in output.strip().splitlines():
        if line.startswith("Traceback (most recent call last):"):
            skipping = dropped = True
            continue
        if skipping:
            if line[:1].isspace():
                continue
            skipping = False
        screen.say(f"  {line}")
    if dropped:
        screen.say("  (The Python frames are left out. The line above is the error,")
        screen.say("   and logs/ holds the rest.)")


def _take_a_backup(screen, secrets):
    """Run the app's own backup, through its own virtualenv.

    This is the application's code and not the menu's, so it runs the way the
    nightly task runs it. On the practice account it stops with an authorisation
    error, because that account's key cannot write to the club's bucket, and that
    is the expected answer there rather than a fault.
    """
    # NOT on the practice instance, and not because its key happens to be
    # read-only. A practice account's secrets.toml names the CLUB's bucket — that
    # is how it fetches the club's backups to restore — so a backup taken here
    # is filed among the club's own, under a name of the same shape, and Object
    # Lock holds it there for thirty days. After the rehearsal's own exercises
    # the practice database is deliberately wrong, and that is what would go up.
    # On 20 September 2026 the attempt was made and stopped only by Backblaze
    # refusing a read-only key.
    where, detail = core.which_instance(secrets)
    if where == "other":
        screen.say(f"  No backup is taken here: {detail}.")
        screen.say("  A backup taken from this instance goes into the club's own")
        screen.say("  bucket, under a name of the same shape as the club's, and stays")
        screen.say("  there for thirty days.")
        screen.say("  On the club's system this step takes a backup of what has just")
        screen.say("  been recovered.")
        _report_bucket(screen, secrets)
        return
    if where == "unknown":
        screen.say(f"  Which system this is could not be told: {detail}.")
        screen.say("  A backup taken from anything but the club's own system goes")
        screen.say("  into the club's bucket among its backups.")
        if not _confirm(screen, "  Is this the club's own booking system?"):
            screen.say("  No backup is taken. Paste all of this into Claude.")
            return

    try:
        python = core.virtualenv_program("python")
    except RecoveryError as e:
        screen.say(f"  {e}")
        screen.say("  Take the backup from the Tasks tab instead.")
        return
    screen.command(f"{python} run_backup.py")
    started = datetime.now(timezone.utc)
    code, output = core.run_program([python, "run_backup.py"])
    _say_program_output(screen, output)
    screen.say(f"  run_backup.py finished with exit code {code}.")

    # Not "the backup was taken" on the strength of that exit code. run_backup.py
    # exits 0 when it SKIPS the upload — a blank Backblaze key is a warning, not a
    # failure — so what proves a backup exists is the backup being in the bucket.
    _report_newest_copies(screen, secrets, started)


def _report_bucket(screen, secrets):
    """What is newest in the bucket, when no backup was attempted from here."""
    _report_newest_copies(screen, secrets, None)


def _report_newest_copies(screen, secrets, started):
    """The newest database backup and code archive in the bucket, and their dates.

    `started` is when the backup was attempted, and the question asked of the
    bucket is whether the backup from THIS run reached it. Asking only whether
    the newest is from today answers a different question, and answers it
    reassuringly: the nightly one is from today whatever happened just now.

    `started` is None where no backup was attempted, and then the listing is
    shown for what it is and nothing is concluded from it.
    """
    try:
        key_id, app_key, bucket = core.b2_credentials(secrets)
        newest = {}
        for label, prefix in (("database backup", core.DB_BACKUP_PREFIX),
                              ("code archive",    core.CODE_ARCHIVE_PREFIX)):
            found = core.list_b2_files(key_id, app_key, bucket, prefix=prefix, limit=1)
            newest[label] = found[0] if found else None
    except RecoveryError as e:
        screen.say(f"  {e}")
        screen.say("  On the practice account that is expected: its key cannot write to")
        screen.say("  the club's bucket. On the club's account, paste this into Claude.")
        return

    arrived = False
    for label, f in newest.items():
        if f is None:
            screen.say(f"  There is no {label} in the bucket at all.")
            continue
        screen.say(f"  Newest {label}: {f['file_name']}")
        screen.say(f"    {core.club_time(f['uploaded'])} club time, "
                   f"{core.human_age(f['age_hours'])}")
        if label == "database backup" and started and f["uploaded"] >= started:
            arrived = True

    if started is None:
        return
    screen.say()
    if arrived:
        screen.say("  The backup taken just now is in the bucket.")
        return
    screen.say("  THE BACKUP TAKEN JUST NOW DID NOT REACH THE BUCKET. The newest one")
    screen.say("  there is the one above, from before this recovery started.")
    screen.say("  Paste this into Claude. What has been recovered is sound; it is")
    screen.say("  tonight's backup of it that is in question.")


# --- list and fetch (not menu choices) ---------------------------------------
#
# RULE 2: every action the menu takes is also a plain command. These two are the
# ones RESTORE A BACKUP is built from, and they are what run_restore.py's --list
# and --fetch become.

def cmd_list(screen, args):
    """What is in the bucket, newest first."""
    prefix = args[0] if args else core.DB_BACKUP_PREFIX
    if not prefix.endswith("/"):
        prefix += "/"
    screen.rule(f"WHAT IS IN {prefix}")
    screen.command(f"{core.self_command()} list {prefix}")
    secrets = _secrets(screen)
    key_id, app_key, bucket = core.b2_credentials(secrets)
    files = core.list_b2_files(key_id, app_key, bucket, prefix=prefix)
    if not files:
        screen.say(f"  There is nothing under {prefix} in the bucket.")
        return 1
    screen.say()
    for i, f in enumerate(files[:30], 1):
        screen.say(f"  {i}  {f['uploaded']:%Y-%m-%d %H:%M:%S} UTC   "
                   f"{core.club_time(f['uploaded'])} club time   "
                   f"{core.human_size(f['size'])}  {f['file_name']}")
    if len(files) > 30:
        screen.say(f"  ... and {len(files) - 30} older.")
    screen.say()
    if files[0]["age_hours"] > core.STALE_HOURS:
        screen.say(f"  THE NEWEST IS {core.human_age(files[0]['age_hours']).upper()}. "
                   f"One is expected within {core.STALE_HOURS} hours.")
    else:
        screen.say(f"  The newest is {core.human_age(files[0]['age_hours'])}, "
                   "so the nightly task is running.")
    screen.say()
    if prefix == core.CODE_ARCHIVE_PREFIX:
        screen.say("The club's database backups are in the same bucket, and are")
        screen.say("listed the same way:")
        screen.command(f"{core.self_command()} list {core.DB_BACKUP_PREFIX}")
    else:
        screen.say("The club's program code is backed up in the same bucket, and is")
        screen.say("listed the same way:")
        screen.command(f"{core.self_command()} list {core.CODE_ARCHIVE_PREFIX}")
    return 0


def cmd_fetch(screen, names):
    """Download one file from the bucket and check it. Installs nothing."""
    screen.rule("FETCH ONE BACKUP")
    if not names:
        screen.say("Name the backup to fetch. To see the names:")
        screen.command(f"{core.self_command()} list")
        return 2
    secrets = _secrets(screen)
    key_id, app_key, bucket = core.b2_credentials(secrets)
    name = names[0]
    dest = core.FETCH_DIR / Path(name).name
    screen.command(f"{core.self_command()} fetch {name}")
    if dest.exists():
        screen.say(f"  Already downloaded: {dest}")
    else:
        screen.say(f"  Downloading {name}")
        screen.say(f"           to {dest}")
        size = core.download_b2_file(key_id, app_key, bucket, name, dest)
        screen.say(f"  Downloaded {core.human_size(size)}.")
    if dest.suffix == ".bundle":
        screen.say()
        screen.say("This is the club's program code, not a database, so it is not")
        screen.say("checked as one. It holds no member data and no passwords.")
        screen.say("To turn it back into a working copy of the code:")
        screen.command(f"git clone {dest} rink-booking")
        return 0
    if not _show_candidate(screen, dest):
        return 2
    screen.say()
    screen.say("Nothing has been installed. RESTORE A BACKUP — choice 4 — installs")
    screen.say("one, and it uses this download rather than fetching it again.")
    screen.say()
    screen.say("The printed runbook has you install it by hand instead. That line is")
    screen.say("below, and it does NOT keep the database that is there now — choice 4")
    screen.say("does. Copy it rather than typing it:")
    screen.command(f"cp {dest} {core.database_path(secrets)}")
    return 0


# --- discard (not a menu choice) ---------------------------------------------

def cmd_discard(screen, paths):
    """Move a named copy where the daily task will delete it on a timer.

    Not a menu choice, because it is used days after a recovery rather than
    during one: TIDY UP prints the exact line for each copy it left behind, and
    the deputy keeps those lines with their notes. It is a move and not a
    deletion, so nothing in a recovery ever asks anyone to type rm.
    """
    screen.rule("DISCARD A COPY")
    secrets = _secrets(screen)
    if not paths:
        screen.say("Name the file to discard. TIDY UP prints the line for each one.")
        return 2
    worst = 0
    for raw in paths:
        path = Path(os.path.expanduser(raw))
        screen.command(f"{core.self_command()} discard {path}")
        try:
            dest = core.move_to_trash(path, secrets)
        except RecoveryError as e:
            screen.say(f"  {e}")
            worst = 2
            continue
        screen.say(f"  Moved {path.name}")
        screen.say(f"     to {dest}")
    if worst == 0:
        screen.say()
        screen.say("The daily task deletes these on a timer. Until then they can be")
        screen.say("moved back out.")
    return worst


# --- selftest (not a menu choice) --------------------------------------------
#
# RULE 3 of the design: a broken menu is found the next morning, not at the next
# incident. This runs every night from the daily task, as a SEPARATE PROGRAM in
# the way a deputy runs it — python3.12 in a subprocess — so what is tested is
# the real path and not an import of it.
#
# It ends with a real test restore: last night's backup is downloaded to a
# temporary folder of its own, opened read-only, checked and read, then deleted.
# That is what turns "a backup arrived" into "a backup opens and still holds the
# club". db/rink.db is never opened by it, and the download never goes to
# ~/restore/, which belongs to a recovery in progress.

# Tighter than STALE_HOURS, and deliberately: 27 hours is slack for a badge on a
# screen, but a whole missed night fits inside it, so a check that used it would
# stay quiet until the SECOND night in a row went missing.
SELFTEST_STALE_HOURS = 24


def cmd_selftest(argv=()):
    """Check everything the menu depends on. Returns an exit code, 0 = all well.

    Silent when everything passes and the output is going somewhere nobody reads
    — a log, or the daily task. Run by hand at a console it prints every check,
    because a deputy who sees nothing cannot tell a pass from a program that did
    not run.
    """
    loud = sys.stdout.isatty() or "--verbose" in argv
    results = []

    def check(name, fn):
        try:
            detail = fn()
            results.append((True, name, detail or "ok"))
        except RecoveryError as e:
            results.append((False, name, str(e)))
        except Exception as e:
            results.append((False, name, f"{type(e).__name__}: {e}"))

    check("python3.12 and tomllib", _st_python)
    check("config/secrets.toml parses and holds the Backblaze key", _st_secrets)
    check("the migrations folder gives one head", _st_migrations)
    check("the folders the menu expects are there", _st_folders)
    check("the club's timezone data is installed", _st_timezone)
    check("the program's own virtualenv is there", _st_virtualenv)
    check("Backblaze answers, and last night's backup is recent", _st_backups)
    check("last night's backup downloads, opens and holds the club", _st_test_restore)

    failed = [r for r in results if not r[0]]
    if loud:
        print(f"recover.py selftest — {core.installed_version()}")
        for ok, name, detail in results:
            print(f"  [{'ok  ' if ok else 'FAIL'}] {name}")
            if detail and detail != "ok":
                print(f"         {detail}")
        print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed.")
    elif failed:
        print("recover.py selftest FAILED. The recovery menu may not work.")
        for _ok, name, detail in failed:
            print(f"  FAILED: {name}")
            print(f"          {detail}")
    return 1 if failed else 0


def _st_python():
    if sys.version_info < (3, 12):
        raise RecoveryError(
            f"running on Python {sys.version.split()[0]}; the menu is documented "
            "as python3.12")
    return f"Python {sys.version.split()[0]}"


def _st_secrets():
    secrets = core.read_secrets()
    core.b2_credentials(secrets)
    db = core.database_path(secrets)
    if not db.exists():
        raise RecoveryError(f"DATABASE_URL names {db}, which is not there")
    return f"parses, names {db.name}, and holds a Backblaze key"


def _st_migrations():
    chain, problem = core.migration_chain()
    if problem:
        raise RecoveryError(problem)
    return f"{len(chain)} revisions, head {chain[0]}"


def _st_folders():
    secrets = core.read_secrets()
    db_dir = core.database_path(secrets).parent
    if not db_dir.is_dir():
        raise RecoveryError(f"not there: {db_dir}")
    # The pre-change folder is made by the first bulk upload, so its absence is
    # a fact about this server and not a fault. Saying so beats failing over it
    # every night on an account that has never had an upload.
    pre = db_dir / core.PRE_CHANGE_DIRNAME
    note = "" if pre.is_dir() else f", no {pre.name}/ yet (made by the first upload)"
    # ~/restore/ is made by the first download, so its absence is normal. What
    # matters is that it could be made when a recovery needs it.
    if core.FETCH_DIR.exists() and not core.FETCH_DIR.is_dir():
        raise RecoveryError(f"{core.FETCH_DIR} exists but is not a folder")
    if not os.access(core.FETCH_DIR.parent, os.W_OK):
        raise RecoveryError(f"{core.FETCH_DIR.parent} cannot be written to")
    return f"{db_dir}{note}"


def _st_timezone():
    from zoneinfo import ZoneInfo
    name = core.club_timezone()
    try:
        ZoneInfo(name)
    except Exception as e:
        raise RecoveryError(f"{name} is not available on this machine: {e}")
    return name


def _st_virtualenv():
    return str(core.virtualenv_program("flask"))


def _st_backups():
    secrets = core.read_secrets()
    key_id, app_key, bucket = core.b2_credentials(secrets)
    files = core.list_b2_files(key_id, app_key, bucket)
    if not files:
        raise RecoveryError(f"nothing under {core.DB_BACKUP_PREFIX} in the bucket")
    newest = files[0]
    if newest["age_hours"] > SELFTEST_STALE_HOURS:
        raise RecoveryError(
            f"the newest backup is {core.human_age(newest['age_hours'])} "
            f"({newest['file_name']}); one is expected within "
            f"{SELFTEST_STALE_HOURS} hours")
    return f"{len(files)} backups, newest {core.human_age(newest['age_hours'])}"


def _st_test_restore():
    """Download last night's backup, prove it opens and holds the club, delete it.

    The download holds every member's details, so it goes to a temporary folder
    of its own and is deleted in the same breath — not moved to the trash, which
    would leave it sitting there for the retention period every single night.
    """
    import shutil
    import tempfile

    secrets = core.read_secrets()
    key_id, app_key, bucket = core.b2_credentials(secrets)
    files = core.list_b2_files(key_id, app_key, bucket, limit=1)
    if not files:
        raise RecoveryError(f"nothing under {core.DB_BACKUP_PREFIX} in the bucket")
    newest = files[0]

    folder = Path(tempfile.mkdtemp(prefix="recover-selftest-"))
    try:
        dest = folder / Path(newest["file_name"]).name
        size = core.download_b2_file(key_id, app_key, bucket, newest["file_name"], dest)
        ok, detail = core.check_database_integrity(dest)
        if not ok:
            raise RecoveryError(f"{newest['file_name']} downloaded but {detail}")
        figures = dict(core.describe_database(dest))
        members = figures.get("Members", "0")
        if not members.isdigit() or int(members) < 1:
            raise RecoveryError(
                f"{newest['file_name']} opens but holds {members} members")
        return (f"{newest['file_name']}, {core.human_size(size)}, "
                f"{members} members, schema {figures.get('Schema version', '—')}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# --- the menu ----------------------------------------------------------------

# Fixed for good: a new choice takes a new number, an old number is never reused.
# The runbook and deputy-claude-briefing.md cite "menu N — NAME" from this table.
MENU = [
    (1, "STATUS",           "where things stand. Changes nothing.", cmd_status),
    (2, "MAINTENANCE ON",   "members see the \"Down for a short update\" page", cmd_maintenance_on),
    (3, "UNDO AN UPLOAD",   "go back to a copy taken before an upload (P0)", cmd_undo_upload),
    (4, "RESTORE A BACKUP", "bring a backup down from Backblaze and install it (P1)", cmd_restore_backup),
    (5, "RECOVERY CHECK",   "check what is now installed", cmd_recovery_check),
    (6, "MAINTENANCE OFF",  "put members back on the site", cmd_maintenance_off),
    (7, "TIDY UP",          "clear the downloads and take a backup", cmd_tidy_up),
]

# The same choices as plain commands: recover.py status, recover.py restore.
COMMANDS = {
    "status":      1,
    "maintenance-on":  2,
    "undo":        3,
    "restore":     4,
    "check":       5,
    "maintenance-off": 6,
    "tidy":        7,
}


def _handler(number):
    for n, _name, _blurb, fn in MENU:
        if n == number:
            return fn
    return None


def show_menu(screen):
    screen.rule("WHAT WOULD YOU LIKE TO DO?")
    for n, name, blurb, _fn in MENU:
        screen.say(f"  {n}  {name:<18} {blurb}")
    screen.say("  0  QUIT")
    screen.say()


def menu_loop(screen):
    while True:
        show_menu(screen)
        choice = screen.ask("Type a number, then Enter: ")
        if choice in ("0", "quit", "q") or (not choice and getattr(screen, "at_end", False)):
            screen.say()
            screen.say("Stopped. If a step above ended in STOPPED, paste all of this into Claude.")
            if screen.log_path:
                screen.say(f"This session is written down in {screen.log_path}")
            return 0
        if not choice.isdigit() or _handler(int(choice)) is None:
            screen.say()
            screen.say(f"There is no choice {choice!r}. Type one of the numbers above.")
            continue
        _run(screen, _handler(int(choice)))


def _run(screen, handler):
    """Run one menu choice, turning any failure into something pasteable."""
    try:
        return handler(screen)
    except RecoveryError as e:
        screen.say()
        screen.say(f"STOPPED: {e}")
        screen.say("Paste all of this into Claude.")
        return 2
    except KeyboardInterrupt:
        screen.say()
        screen.say("Stopped on Ctrl-C. Start the menu again, run 1 STATUS, and paste")
        screen.say("all of it into Claude before anything else.")
        return 130
    except Exception as e:
        screen.say()
        screen.say(f"STOPPED, and this was not expected: {type(e).__name__}: {e}")
        screen.say("Paste all of this into Claude.")
        return 2


def main(argv):
    # Before anything else, and without a Screen: the self-test runs every night
    # from the daily task, and a session log written each night would bury the
    # one that matters.
    if len(argv) > 1 and argv[1].lower().lstrip("-") == "selftest":
        return cmd_selftest(argv[2:])

    screen = Screen()
    started = datetime.now(timezone.utc)
    screen.banner(core.club_time(started) + " (club time)")

    if len(argv) > 1:
        name = argv[1].lower().lstrip("-")
        if name in ("help", "h"):
            show_menu(screen)
            screen.say("Run any choice on its own, for example:")
            screen.say(f"  {core.self_command()} status")
            screen.say()
            screen.say("And these, which are not menu choices:")
            screen.say(f"  {core.self_command()} list [folder]     what is in the "
                       "Backblaze bucket")
            screen.say(f"  {core.self_command()} fetch <name>      download one backup "
                       "and check it")
            screen.say(f"  {core.self_command()} discard <file>   put one copy where the "
                       "daily task deletes it")
            screen.say(f"  {core.self_command()} selftest         check the menu still "
                       "works (runs nightly)")
            return 0
        if name == "discard":
            return _run(screen, lambda sc: cmd_discard(sc, argv[2:]))
        if name == "list":
            return _run(screen, lambda sc: cmd_list(sc, argv[2:]))
        if name == "fetch":
            return _run(screen, lambda sc: cmd_fetch(sc, argv[2:]))
        if name not in COMMANDS:
            screen.say()
            screen.say(f"There is no command called {argv[1]!r}.")
            screen.say(f"To see what there is:  {core.self_command()} help")
            return 2
        return _run(screen, _handler(COMMANDS[name]))

    # No command: STATUS first, so the deputy — and Claude — start from a
    # description of the site rather than from a bare menu.
    _run(screen, cmd_status)
    if not sys.stdin.isatty():
        screen.say()
        screen.say("The menu needs a console to type into. STATUS is above.")
        return 0
    return menu_loop(screen)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
