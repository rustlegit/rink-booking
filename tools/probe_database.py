#!/usr/bin/env python3
"""Time a socket-reached database on PythonAnywhere against their file storage.

Run it ON PythonAnywhere, in a Bash console:

    cd ~/rink-booking && nohup python3 tools/probe_database.py --out ~/database.csv > ~/database.out 2>&1 &

This answers one question and no other: **if the database were reached over a
socket instead of read as a file, would the stalls go away?**

The 16 days of access log say the dividing line is whether a request reads
db/rink.db from PythonAnywhere's network filesystem — endpoints that touch the
database stall at around 11%, static files and cached templates at 0-2%. Their
own staff describe an unresolved EU incident as "issues related to file access
on one of the EU file servers". If that is the whole mechanism, then a MySQL or
PostgreSQL server — a socket to a different machine, not a file in the home
directory — removes it, and we can stay on PythonAnywhere.

Each cycle times four things, in one process, within the same second:

    cpu       a fixed arithmetic loop, touching nothing        -- the control
    file      4 KB from a random offset of db/rink.db          -- their NFS
    connect   opening a fresh database connection              -- the socket
    query     SELECT 1 on a long-lived connection              -- the socket

The database needs no tables and no data: create an empty one on the Databases
tab and point this at it. Nothing is migrated and the application is untouched,
so a negative result costs one month's fee at worst.

The decision rule, registered here before the data is seen:

    file spikes, connect+query stay flat   -> moving the database off the file
                                              server fixes it. Postgres on PA is
                                              a real option and the host can stay.
    file and query both spike              -> the fault is wider than file access.
                                              Changing engine buys nothing; the
                                              question becomes the host.
    cpu spikes too                         -> our container is starved, which is a
                                              different diagnosis from either.

Credentials never go on the command line, where `ps` would show them. Put them
in ~/.probe_db_creds as key=value lines (chmod 600):

    host=<username>.mysql.pythonanywhere-services.com
    user=<username>
    password=...
    database=<username>$probe

Environment variables PROBE_DB_HOST, PROBE_DB_USER, PROBE_DB_PASSWORD,
PROBE_DB_NAME and PROBE_DB_PORT override the file if you prefer.

Summarise a file collected earlier with:

    python3 tools/probe_database.py --summarise ~/database.csv
"""

import argparse
import atexit
import csv
import fcntl
import os
import random
import sys
import time
from datetime import datetime, timezone

FIELDS = ["started", "cpu_ms", "file_ms", "connect_ms", "query_ms", "error"]

DEFAULT_PORTS = {"mysql": 3306, "postgres": 5432}


def single_instance(lockpath):
    """Exit quietly if another copy is already probing.

    A PythonAnywhere console dies without warning, so restarting this by hand is
    routine; the lock means a restart cannot leave two copies appending to the
    same CSV. Deliberately duplicated from probe_storage.py rather than shared —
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


def load_driver(engine):
    """First driver that imports wins. PythonAnywhere ships several."""
    candidates = {"mysql": ("pymysql", "MySQLdb"), "postgres": ("psycopg2", "psycopg")}[engine]
    for name in candidates:
        try:
            return __import__(name), name
        except ImportError:
            continue
    sys.exit(f"no {engine} driver found — try: pip3 install --user {candidates[0]}")


def read_credentials(path):
    """key=value lines. Absent file is fine if the environment supplies everything."""
    cfg = {}
    path = os.path.expanduser(path)
    if os.path.exists(path):
        mode = os.stat(path).st_mode & 0o777
        if mode & 0o077:
            print(f"warning: {path} is mode {mode:o}; chmod 600 it.", flush=True)
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, value = line.partition("=")
                    cfg[key.strip().lower()] = value.strip()
    for key in ("host", "user", "password", "database", "port"):
        env = os.environ.get(f"PROBE_DB_{'NAME' if key == 'database' else key.upper()}")
        if env:
            cfg[key] = env
    return cfg


def connect(driver, driver_name, cfg, timeout):
    """Normalise the three drivers' differing keyword names."""
    common = {"host": cfg["host"], "user": cfg["user"], "port": int(cfg["port"]),
              "connect_timeout": timeout}
    if driver_name == "MySQLdb":
        return driver.connect(passwd=cfg["password"], db=cfg["database"], **common)
    if driver_name == "pymysql":
        return driver.connect(password=cfg["password"], database=cfg["database"], **common)
    return driver.connect(password=cfg["password"], dbname=cfg["database"], **common)


def run(args):
    _lock = single_instance(args.lock)                      # noqa: F841 — held for the run
    cfg = read_credentials(args.creds)
    cfg.setdefault("port", DEFAULT_PORTS[args.engine])
    missing = [k for k in ("host", "user", "password", "database") if not cfg.get(k)]
    if missing:
        sys.exit(f"missing credentials: {', '.join(missing)} — see the docstring at the top.")

    driver, driver_name = load_driver(args.engine)
    db = os.path.abspath(args.db)
    if not os.path.exists(db):
        sys.exit(f"database file not found: {db}")
    size = os.path.getsize(db)

    # Proven before the loop starts, so a typo in the credentials fails now rather
    # than filling a CSV with identical connection errors overnight.
    try:
        probe = connect(driver, driver_name, cfg, args.timeout)
    except Exception as e:                                  # noqa: BLE001 — report it, don't traceback
        sys.exit(f"could not connect to {cfg['host']}:{cfg['port']}/{cfg['database']} "
                 f"as {cfg['user']} — {type(e).__name__}: {e}\n"
                 f"Check the credentials on the Databases tab. Nothing was written.")
    print(f"{args.engine} via {driver_name} at {cfg['host']}:{cfg['port']}/{cfg['database']} — connected.\n"
          f"file control: {db} ({size} bytes, read-only)\n"
          f"every {args.interval}s -> {args.out}; printing anything over {args.report}s. Ctrl-C to stop.",
          flush=True)

    new = not os.path.exists(args.out) or os.path.getsize(args.out) == 0
    with open(args.out, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        while True:
            cycle = time.time()
            started = datetime.now(timezone.utc).isoformat(timespec="milliseconds")

            cpu_ms, _, e1 = timed(cpu_control)
            file_ms, _, e2 = timed(lambda: read_random_block(db, size))

            fresh, e3, connect_ms = None, "", None
            connect_ms, fresh, e3 = timed(lambda: connect(driver, driver_name, cfg, args.timeout))
            if fresh is not None:
                try:
                    fresh.close()
                except Exception:                           # noqa: BLE001 — closing must not end the run
                    pass

            def select_one():
                """Reconnect if the server dropped an idle connection, then time the query."""
                nonlocal probe
                if probe is None:
                    probe = connect(driver, driver_name, cfg, args.timeout)
                cur = probe.cursor()
                try:
                    cur.execute("SELECT 1")
                    return cur.fetchone()[0]
                finally:
                    cur.close()

            query_ms, _, e4 = timed(select_one)
            if e4:
                try:
                    probe.close()
                except Exception:                           # noqa: BLE001
                    pass
                probe = None                                # next cycle reconnects

            row = {"started": started, "cpu_ms": cpu_ms, "file_ms": file_ms,
                   "connect_ms": connect_ms, "query_ms": query_ms,
                   "error": "; ".join(x for x in (e1, e2, e3, e4) if x)}
            w.writerow(row)
            fh.flush()

            worst = max(cpu_ms, file_ms, connect_ms, query_ms)
            if row["error"] or worst >= args.report * 1000:
                print(f"{started}  cpu={cpu_ms:8.1f} file={file_ms:9.1f} "
                      f"connect={connect_ms:9.1f} query={query_ms:9.1f} {row['error']}", flush=True)

            sleep = args.interval - (time.time() - cycle)
            if sleep > 0:
                time.sleep(sleep)


def summarise(path, threshold):
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        sys.exit("empty file")
    print(f"{len(rows)} cycles, {rows[0]['started']} -> {rows[-1]['started']}\n")

    cols = ["cpu_ms", "file_ms", "connect_ms", "query_ms"]
    print(f"{'measurement':12} {'n':>6} {'median':>9} {'p95':>9} {'max':>10} {'over ' + str(threshold) + 's':>10}")
    print(f"{'-' * 12} {'-' * 6} {'-' * 9} {'-' * 9} {'-' * 10} {'-' * 10}")
    counts = {}
    for c in cols:
        vals = sorted(float(r[c]) for r in rows if r[c])
        if not vals:
            continue
        counts[c] = sum(1 for v in vals if v >= threshold * 1000)
        print(f"{c:12} {len(vals):6} {vals[len(vals) // 2]:9.1f} "
              f"{vals[int(len(vals) * 0.95)]:9.1f} {vals[-1]:10.1f} {counts[c]:10}")

    stalls = [r for r in rows
              if r["error"] or any(r[c] and float(r[c]) >= threshold * 1000 for c in cols)]
    print(f"\n{len(stalls)} cycles at or over {threshold}s:")
    for r in stalls[:40]:
        print(f"  {r['started']}  cpu={r['cpu_ms']:>8} file={r['file_ms']:>9} "
              f"connect={r['connect_ms']:>9} query={r['query_ms']:>9} {r['error']}")
    if len(stalls) > 40:
        print(f"  ... {len(stalls) - 40} more")

    verdict(counts, stalls, threshold)


def verdict(counts, stalls, threshold):
    """The rule registered in the docstring, applied to the counts."""
    print("\n" + "=" * 66)
    if not stalls:
        print("No stalls in this run. Storage and database both answered normally")
        print("throughout, so the run caught none of the fault and settles nothing.")
        print("Check it covered hours when the access log shows stalls — the :09")
        print("and :00 minutes past the hour are the densest.")
        return

    file_n = counts.get("file_ms", 0)
    db_n = counts.get("connect_ms", 0) + counts.get("query_ms", 0)
    cpu_n = counts.get("cpu_ms", 0)

    print(f"file {file_n} · database {db_n} · cpu {cpu_n} cycles over {threshold}s.\n")
    if cpu_n and cpu_n >= file_n / 2:
        print("CPU stalled about as often as the file server. The container itself is")
        print("being starved, which is a different diagnosis from either option —")
        print("neither a database engine nor a host move follows from this.")
    elif file_n and db_n == 0:
        print("The file server stalled and the database never did. That is the result")
        print("that matters: moving the database off their filesystem removes the")
        print("stall path, so Postgres on PythonAnywhere is a real fix and the host")
        print("can stay. Weigh it against losing the one-file restore story.")
    elif file_n and db_n:
        print("Both stalled. The fault reaches further than file access, so changing")
        print("database engine buys little and the question is the host, not the")
        print("engine. Check whether they stalled in the SAME cycles below.")
    elif db_n and not file_n:
        print("The database stalled and the file server did not — the reverse of the")
        print("hypothesis. Suspect the database service or the network to it, and do")
        print("not read this as support for moving off SQLite.")

    both = [r for r in stalls
            if r["file_ms"] and float(r["file_ms"]) >= threshold * 1000
            and ((r["query_ms"] and float(r["query_ms"]) >= threshold * 1000)
                 or (r["connect_ms"] and float(r["connect_ms"]) >= threshold * 1000))]
    if file_n:
        print(f"\n{len(both)} of the {file_n} file stalls had the database stall in the "
              f"same cycle.")
        if not both:
            print("None did — the cleanest form of the good result: the database answered")
            print("normally at the very moments the file server did not.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", choices=("mysql", "postgres"), default="mysql",
                    help="MySQL costs nothing on a paid account, so probe with it (default)")
    ap.add_argument("--creds", default="~/.probe_db_creds", help="key=value credentials file, chmod 600")
    ap.add_argument("--db", default="db/rink.db", help="file read as the NFS control (never written)")
    ap.add_argument("--out", default="database.csv", help="CSV to append to")
    ap.add_argument("--interval", type=float, default=10.0, help="seconds between cycles (default 10)")
    ap.add_argument("--report", type=float, default=1.0, help="print any cycle this slow, in seconds")
    ap.add_argument("--timeout", type=int, default=30, help="connection timeout in seconds")
    ap.add_argument("--lock", default="~/.probe_database.lock", help="lock file; a second copy exits quietly")
    ap.add_argument("--summarise", metavar="CSV", help="summarise a file instead of probing")
    args = ap.parse_args()
    if args.summarise:
        summarise(args.summarise, args.report)
    else:
        try:
            run(args)
        except KeyboardInterrupt:
            print("\nstopped")


if __name__ == "__main__":
    main()
