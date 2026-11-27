#!/usr/bin/env python3
"""Delete aged files from the temp-delete-later folders.

    python3 tools/prune_temp.py --dry-run     # say what would go, delete nothing
    python3 tools/prune_temp.py               # do it
    python3 tools/prune_temp.py --create      # make the folders, then do it

The practice this serves: a throwaway file goes into a folder whose NAME states
how long it is kept, and nothing ever has to be examined again to decide whether
it is still needed. The name is the decision, made once, at the moment the file
is written and the reason for it is still in your head.

    temp-delete-later/1week/     kept 7 days
    temp-delete-later/1month/    kept 30 days
    temp-delete-later/3months/   kept 90 days

The retention lives in the folder name and nowhere else, so a new period needs a
mkdir and no change here. Any of these forms parses, singular or plural:
Nday, Nweek, Nmonth. A month is 30 days and a year is not offered, because
"about a month" is what the practice is for and anything needing real calendar
arithmetic is not a throwaway file.

WHAT IT WILL NOT DO. This is the one piece of automation in the tree whose whole
job is deleting things, so it refuses to work anywhere it has not been pointed
at deliberately:

  - Every folder it prunes must sit directly inside a directory named
    temp-delete-later, and must itself be named as a period. A folder it cannot
    parse is reported and skipped, never guessed at.
  - A period folder that is itself a SYMLINK is skipped. os.walk does not follow
    links it meets, but it does follow the root it is handed, so a symlinked
    1week would have been walked into its target and files deleted there --
    outside temp-delete-later entirely, which is the one thing this must never
    do. Found by review on 20 Aug 2026, the day the script was written.
  - Files only. Directories left empty afterwards are removed, which cannot lose
    data; nothing else is.
  - Symlinks inside a period folder are unlinked as links and never followed,
    whether they point at a file or a directory, so one cannot reach out of the
    folder and take its target with it.

Age is modification time. A file that is touched starts its period again, which
is the behaviour you want: touching it is the closest thing to saying you still
care about it.

Runs on PythonAnywhere from the daily scheduled task, and at home from the 4am
DailyScript. One script, both machines, arriving by git pull.

Prints a line for every folder even when it deletes nothing. If it only spoke
when it had something to say, an empty daily log would mean either "nothing was
old enough yet" or "this stopped running weeks ago", and there would be no way
to tell which. Output means it ran; silence means it did not.
"""

import argparse
import os
import re
import sys
import time
from pathlib import Path

ROOT_NAME = "temp-delete-later"

# The folders made by --create, and the README that states the contract to
# anyone who opens the directory without having read this file.
DEFAULT_PERIODS = ("1week", "1month", "3months")

README = """Files here are deleted automatically once they reach the age in the
folder name, by tools/prune_temp.py.

Put a file in the folder matching how long you want to keep it. Nothing in here
is ever examined before deletion, so do not put anything here that you would
have to think about later. That is the entire point: the thinking happens once,
when you save the file.

Age is counted from the file's modification time, so touching a file gives it a
fresh period.
"""

_UNIT_DAYS = {"day": 1, "week": 7, "month": 30}
_PERIOD_RE = re.compile(r"^(\d+)(day|week|month)s?$")


def parse_period_days(name):
    """Days of retention encoded in a folder name, or None if it is not one."""
    m = _PERIOD_RE.match(name)
    if not m:
        return None
    count = int(m.group(1))
    if count < 1:
        return None
    return count * _UNIT_DAYS[m.group(2)]


def human(n_bytes):
    for unit in ("B", "KB", "MB", "GB"):
        if n_bytes < 1024 or unit == "GB":
            return f"{n_bytes:.0f}{unit}" if unit == "B" else f"{n_bytes:.1f}{unit}"
        n_bytes /= 1024


def prune_folder(folder, days, dry_run, now):
    """Delete files under one period folder older than `days`. Returns a summary."""
    cutoff = now - days * 86400
    removed = kept = 0
    freed = 0
    victims = []

    # topdown=False so a directory is visited after its contents, which is what
    # lets an emptied directory be removed on the same pass.
    for dirpath, dirnames, filenames in os.walk(folder, topdown=False):
        # A symlink to a directory is listed in dirnames, not filenames, and is
        # never descended into (topdown=False, no followlinks), so without this
        # it would be neither aged out nor removed -- a link that lives for ever
        # in a folder whose whole promise is that nothing does.
        entries = filenames + [d for d in dirnames if (Path(dirpath) / d).is_symlink()]
        for fname in entries:
            path = Path(dirpath) / fname
            try:
                # lstat, not stat: a symlink is judged and removed as itself.
                st = path.lstat()
            except OSError as e:
                print(f"    ! could not read {path}: {e}", file=sys.stderr)
                continue
            if st.st_mtime >= cutoff:
                kept += 1
                continue
            victims.append(path.relative_to(folder))
            freed += st.st_size
            removed += 1
            if not dry_run:
                try:
                    path.unlink()
                except OSError as e:
                    print(f"    ! could not delete {path}: {e}", file=sys.stderr)
                    removed -= 1
                    freed -= st.st_size

        if not dry_run and Path(dirpath) != folder and not Path(dirpath).is_symlink():
            try:
                Path(dirpath).rmdir()      # only ever succeeds when empty
            except OSError:
                pass

    return removed, kept, freed, victims


def main():
    ap = argparse.ArgumentParser(
        description="Delete aged files from the temp-delete-later folders.")
    ap.add_argument("--root", default=None,
                    help=f"the {ROOT_NAME} directory (default: beside this repo)")
    ap.add_argument("--dry-run", action="store_true",
                    help="list what would be deleted and delete nothing")
    ap.add_argument("--create", action="store_true",
                    help=f"create {ROOT_NAME} and the standard period folders first")
    ap.add_argument("--verbose", action="store_true",
                    help="name every file, not just the counts")
    args = ap.parse_args()

    root = Path(args.root).expanduser() if args.root else \
        Path(__file__).resolve().parent.parent / ROOT_NAME
    root = root.resolve() if root.exists() else root

    # The safety that makes this comfortable to run unattended on two machines.
    # Pointed anywhere else -- by a mistyped --root, or by a caller that has
    # been edited -- it stops rather than deleting a single file.
    if root.name != ROOT_NAME:
        print(f"REFUSED: {root} is not named '{ROOT_NAME}'. This script only "
              f"ever prunes a directory with that name.", file=sys.stderr)
        return 2

    if args.create:
        for name in DEFAULT_PERIODS:
            (root / name).mkdir(parents=True, exist_ok=True)
        (root / "README.txt").write_text(README)
        print(f"created {root} with {', '.join(DEFAULT_PERIODS)}")

    if not root.is_dir():
        # Not an error. Nothing to prune is a perfectly good state, and saying
        # so beats a traceback in a daily task's output.
        print(f"prune_temp: {root} does not exist, nothing to do")
        return 0

    now = time.time()
    total_removed = total_freed = 0
    verb = "would delete" if args.dry_run else "deleted"

    for child in sorted(root.iterdir()):
        if child.is_file():
            continue                      # the README, and anything beside it
        if child.is_symlink():
            # is_file() is False for a link to a directory, and the name would
            # parse, so without this the walk would leave temp-delete-later
            # entirely and delete files in the target.
            print(f"  {child.name}/ — skipped, it is a symlink")
            continue
        days = parse_period_days(child.name)
        if days is None:
            print(f"  {child.name}/ — skipped, not a period folder name")
            continue

        removed, kept, freed, victims = prune_folder(child, days, args.dry_run, now)
        total_removed += removed
        total_freed += freed
        # The "older than N days, N freed" tail earns its place only when
        # something actually went. On a quiet day it is the same three lines of
        # unchanging detail every morning, which is how a log stops being read.
        detail = f" (older than {days} days, {human(freed)} freed)" if removed else ""
        print(f"  {child.name}/ — {verb} {removed}, kept {kept}{detail}")
        if args.verbose or args.dry_run:
            for v in victims:
                print(f"      {v}")

    print(f"prune_temp: {verb} {total_removed} file(s), {human(total_freed)}"
          f"{' (dry run)' if args.dry_run else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
