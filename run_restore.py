#!/usr/bin/env python3
# run_restore.py — kept so that everything naming it goes on working.
#
# THIS IS A SHIM. The recovery tool is now recover.py, which holds the whole
# recovery — listing, fetching, installing, the checks and the tidy-up — as a
# numbered menu. This file passes its three options straight to it:
#
#   --list [--prefix code-archives/]   ->  recover.py list [code-archives/]
#   --fetch NAME                       ->  recover.py fetch NAME
#   --discard PATH [PATH ...]          ->  recover.py discard PATH [PATH ...]
#
# WHY IT SURVIVES. run_restore.py is named in the printed runbook kept offline
# with the credentials, in the rehearsal copy a deputy has already worked
# through, and in the orientation. Those are on paper; a deputy typing what the
# paper says has to get what the paper describes. It goes when the documents
# naming it have all been reissued, and no sooner — a year from September 2026.
#
# It carries no logic of its own. Anything it appeared to do is in recover.py
# and recovery_core.py, where the menu does the same job with the same code.
#
# Usage is unchanged, including the long interpreter path the runbook prints:
#
#   ~/.virtualenvs/rink-booking/bin/python run_restore.py --list
#
# recover.py itself needs no virtualenv — python3.12 ~/rink-booking/recover.py —
# which is one of the reasons it exists.

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import recover


def main(argv):
    args = list(argv[1:])
    prefix = None
    if "--prefix" in args:
        i = args.index("--prefix")
        if i + 1 < len(args):
            prefix = args[i + 1]
            del args[i:i + 2]
        else:
            print("--prefix needs a folder name, e.g. --prefix code-archives/")
            return 2

    # --to was a rarely-used override of where a download landed. recover.py
    # always fetches to ~/restore/, which is what every document says it does.
    if "--to" in args:
        i = args.index("--to")
        del args[i:i + 2]
        print("Note: --to is no longer used. The download goes to ~/restore/.\n")
    if "--limit" in args:
        i = args.index("--limit")
        del args[i:i + 2]

    if "--list" in args:
        return recover.main(["recover.py", "list"] + ([prefix] if prefix else []))
    if "--fetch" in args:
        i = args.index("--fetch")
        if i + 1 >= len(args):
            print("--fetch needs the name of a backup. To see the names:")
            print("  python3.12 ~/rink-booking/recover.py list")
            return 2
        return recover.main(["recover.py", "fetch", args[i + 1]])
    if "--discard" in args:
        i = args.index("--discard")
        paths = args[i + 1:]
        if not paths:
            print("--discard needs a file to discard.")
            return 2
        # The old tool took the whole ~/restore/ directory to clear everything
        # downloaded during a recovery. That is TIDY UP — menu choice 7 — which
        # also takes a backup and says what was left behind.
        if len(paths) == 1 and Path(paths[0].rstrip("/")).is_dir():
            print("Clearing the whole folder is now TIDY UP, which also takes a")
            print("backup and lists what a recovery left behind. One line:")
            print("  python3.12 ~/rink-booking/recover.py tidy")
            return 2
        return recover.main(["recover.py", "discard"] + paths)

    print("run_restore.py passes --list, --fetch and --discard to recover.py.")
    print("The recovery menu itself is one line, and needs no virtualenv:")
    print("  python3.12 ~/rink-booking/recover.py")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
