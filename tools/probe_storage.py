#!/usr/bin/env python3
"""Time PythonAnywhere's file storage directly, with no web app in the path.

Run it ON PythonAnywhere, in a Bash console:

    cd ~/rink-booking && nohup python3 tools/probe_storage.py --out ~/storage.csv > ~/storage.out 2>&1 &

PythonAnywhere staff described the July 2026 EU incident as "issues related to
file access on one of the EU file servers". The home directory — and therefore
db/rink.db — is an NFS mount, so every read of the database crosses the network
to that file server. An NFS client blocks *inside* the syscall when the server is
slow to answer: no error, no timeout, no log line, the process simply stops.

That is the claim this script tests. Each cycle it times four things:

    cpu      a fixed arithmetic loop, touching no disk   -- the control
    stat     os.stat() on the database file
    read     4 KB from a random offset of the database   -- a real network read
    sqlite   opening the database read-only and counting one small table

If cpu stays flat while stat/read/sqlite spike together, the CPU and the process
are fine and the file server is not answering. That is PythonAnywhere's problem,
not the application's, and no application change can prevent it. If cpu spikes
too, the container itself is starved and the diagnosis is different.

The database is opened read-only (mode=ro) and never written. The optional
--writes flag additionally times a small append + fsync to a scratch file, which
is worth having because the worst stall seen so far was a write, and a hung
booking is far more damaging to a member than a hung page.

--reads-only exists to close a hole in the above. The four operations run in
sequence, so when the sqlite call blocks for a minute the loop is stuck inside
it and takes no further samples: every stat and read in the file was therefore
recorded *outside* an episode. That makes their clean record worth nothing as
evidence -- it cannot distinguish "plain reads are unaffected" from "plain reads
were never once sampled while it mattered". A --reads-only copy does no sqlite
work and so never blocks, sampling straight through an episode that the main
probe is frozen inside. Run the two together, then ask whether the reads stalled
during the windows the main probe reports (a window starts at its timestamp and
runs for sqlite_ms). It has its own CSV and lock file, so it will not disturb a
probe already running:

    cd ~/rink-booking && nohup python3 tools/probe_storage.py --reads-only --interval 1 > ~/storage-reads.out 2>&1 &

The distinction matters because it is the difference between a fault in the data
path, which only leaving their filesystem can fix, and one in NFS byte-range
locking, for which SQLite has a documented workaround (the unix-dotfile VFS) that
would be a connection-string change and no move at all.

Summarise a file collected earlier with:

    python3 tools/probe_storage.py --summarise ~/storage.csv
"""

import argparse
import atexit
import csv
import fcntl
import os
import random
import sqlite3
import sys
import time
from datetime import datetime, timezone

FIELDS = ["started", "cpu_ms", "stat_ms", "read_ms", "sqlite_ms", "write_ms", "rows", "error"]


def single_instance(lockpath):
    """Exit quietly if another copy is already probing.

    A PythonAnywhere console dies without warning, so restarting this by hand is
    routine; the lock means a restart cannot leave two copies appending to the
    same CSV. Deliberately duplicated in probe_site.py rather than shared —
    either script must still work when copied somewhere on its own.
    """
    lockpath = os.path.expanduser(lockpath)
    fh = open(lockpath, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"another probe holds {lockpath} — leaving it to run.")
        sys.exit(0)
    fh.write(f"{os.getpid()}\n")
    fh.flush()
    atexit.register(fh.close)
    return fh  # held open for the life of the process; closing releases the lock


def timed(fn):
    """Run fn, return (milliseconds, result_or_None, error_or_empty)."""
    t0 = time.perf_counter()
    try:
        result = fn()
        return round((time.perf_counter() - t0) * 1000, 2), result, ""
    except Exception as e:                                  # noqa: BLE001 — a probe must not die
        return round((time.perf_counter() - t0) * 1000, 2), None, f"{type(e).__name__}: {e}"[:120]


def cpu_control():
    """Touches no disk. Roughly a millisecond of arithmetic."""
    total = 0
    for i in range(20000):
        total += i * i
    return total


def read_random_block(path, size):
    """4 KB from a random offset, on a fresh descriptor, to defeat caching."""
    fd = os.open(path, os.O_RDONLY)
    try:
        offset = random.randrange(0, max(1, size - 4096))
        os.lseek(fd, offset, os.SEEK_SET)
        return len(os.read(fd, 4096))
    finally:
        os.close(fd)


def sqlite_count(path, table):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def append_and_fsync(path):
    with open(path, "a") as fh:
        fh.write(f"{time.time()}\n")
        fh.flush()
        os.fsync(fh.fileno())
    return 1


def run(args):
    _lock = single_instance(args.lock)                      # noqa: F841 — held for the run
    db = os.path.abspath(args.db)
    if not os.path.exists(db):
        sys.exit(f"database not found: {db}")
    size = os.path.getsize(db)
    scratch = os.path.expanduser(args.scratch)
    new = not os.path.exists(args.out) or os.path.getsize(args.out) == 0
    mode = ("reads only — nothing here can block, which is the point"
            if args.reads_only else
            f"writes {'ON -> ' + scratch if args.writes else 'off'}")
    print(f"probing {db} ({size} bytes) every {args.interval}s -> {args.out}\n"
          f"{mode}; printing anything over {args.report}s. Ctrl-C to stop.", flush=True)
    with open(args.out, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        while True:
            cycle = time.time()
            started = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            cpu_ms, _, e1 = timed(cpu_control)
            stat_ms, _, e2 = timed(lambda: os.stat(db))
            read_ms, _, e3 = timed(lambda: read_random_block(db, size))
            if args.reads_only:
                sql_ms, rows, e4 = "", None, ""
            else:
                sql_ms, rows, e4 = timed(lambda: sqlite_count(db, args.table))
            if args.writes and not args.reads_only:
                write_ms, _, e5 = timed(lambda: append_and_fsync(scratch))
            else:
                write_ms, e5 = "", ""
            row = {"started": started, "cpu_ms": cpu_ms, "stat_ms": stat_ms,
                   "read_ms": read_ms, "sqlite_ms": sql_ms, "write_ms": write_ms,
                   "rows": rows if rows is not None else "",
                   "error": "; ".join(x for x in (e1, e2, e3, e4, e5) if x)}
            w.writerow(row)
            fh.flush()
            worst = max(x for x in (cpu_ms, stat_ms, read_ms, sql_ms, write_ms)
                        if x != "")
            if row["error"] or worst >= args.report * 1000:
                def ms(v):
                    """Skipped measurements are '' — a float format would blow up on them."""
                    return f"{v:9.1f}" if v != "" else f"{'-':>9}"
                print(f"{started}  cpu={cpu_ms:8.1f} stat={ms(stat_ms)} read={ms(read_ms)} "
                      f"sqlite={ms(sql_ms)} write={ms(write_ms)} {row['error']}", flush=True)
            sleep = args.interval - (time.time() - cycle)
            if sleep > 0:
                time.sleep(sleep)


def summarise(path, threshold):
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        sys.exit("empty file")
    print(f"{len(rows)} cycles, {rows[0]['started']} -> {rows[-1]['started']}\n")
    cols = ["cpu_ms", "stat_ms", "read_ms", "sqlite_ms", "write_ms"]
    print(f"{'measurement':12} {'n':>6} {'median':>9} {'p95':>9} {'max':>10} {'over ' + str(threshold) + 's':>10}")
    print(f"{'-' * 12} {'-' * 6} {'-' * 9} {'-' * 9} {'-' * 10} {'-' * 10}")
    for c in cols:
        vals = sorted(float(r[c]) for r in rows if r[c])
        if not vals:
            continue
        over = sum(1 for v in vals if v >= threshold * 1000)
        print(f"{c:12} {len(vals):6} {vals[len(vals) // 2]:9.1f} "
              f"{vals[int(len(vals) * 0.95)]:9.1f} {vals[-1]:10.1f} {over:10}")

    stalls = [r for r in rows
              if r["error"] or any(r[c] and float(r[c]) >= threshold * 1000 for c in cols)]
    print(f"\n{len(stalls)} cycles at or over {threshold}s:")
    for r in stalls[:40]:
        print(f"  {r['started']}  cpu={r['cpu_ms']:>8} stat={r['stat_ms']:>9} "
              f"read={r['read_ms']:>9} sqlite={r['sqlite_ms']:>9} write={r['write_ms']:>9} {r['error']}")
    if len(stalls) > 40:
        print(f"  ... {len(stalls) - 40} more")

    if stalls:
        cpu_ok = sum(1 for r in stalls if r["cpu_ms"] and float(r["cpu_ms"]) < 100)
        print(f"\n  {cpu_ok} of {len(stalls)} stalled cycles had normal CPU (<100 ms).")
        print( "  All of them  -> the process was healthy and the file server was not")
        print( "                  answering. That is the host's storage, not our code.")
        print( "  Few of them  -> the container itself was starved; different diagnosis.")
    else:
        print("\n  No stalls. Storage answered normally for the whole run.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="db/rink.db", help="database file to read (never written)")
    ap.add_argument("--table", default="slots", help="table to count (default slots)")
    ap.add_argument("--out", help="CSV to append to (default storage.csv, or storage-reads.csv)")
    ap.add_argument("--interval", type=float, default=10.0, help="seconds between cycles (default 10)")
    ap.add_argument("--report", type=float, default=1.0, help="print any cycle this slow, in seconds")
    ap.add_argument("--writes", action="store_true", help="also time an append + fsync to a scratch file")
    ap.add_argument("--reads-only", action="store_true",
                    help="stat and read only, no sqlite and no writes — samples right through "
                         "an episode instead of being stuck inside one")
    ap.add_argument("--scratch", default="~/storage-probe-scratch.txt", help="scratch file for --writes")
    ap.add_argument("--lock", help="lock file; a second copy exits quietly")
    ap.add_argument("--summarise", metavar="CSV", help="summarise a file instead of probing")
    args = ap.parse_args()
    # Separate defaults per mode, so a reads-only probe runs alongside the main one
    # rather than being turned away by its lock or appending to its CSV.
    if args.out is None:
        args.out = "storage-reads.csv" if args.reads_only else "storage.csv"
    if args.lock is None:
        args.lock = "~/.probe_storage_reads.lock" if args.reads_only else "~/.probe_storage.lock"
    if args.summarise:
        summarise(args.summarise, args.report)
    else:
        try:
            run(args)
        except KeyboardInterrupt:
            print("\nstopped")


if __name__ == "__main__":
    main()
