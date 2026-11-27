#!/usr/bin/env python3
"""Probe the live site from outside, on a fixed cadence, and record where the time goes.

Run it on a machine that stays on at home — NOT on PythonAnywhere, and not at the
club (the point is to be a normal member on a normal connection):

    nohup python3 tools/probe_site.py --out ~/probe.csv > ~/probe.out 2>&1 &

It hits three endpoints in turn, every cycle, for as long as it runs:

    /healthz          no database, tiny body
    /healthz/db       one trivial query, tiny body
    /healthz/payload  no database, body the size of a real grid response

Identical cadence, so all three get the same exposure to whatever is happening on
the server. They differ in one variable each, so a stall that hits all three is
not caused by our query or our payload — and a stall that hits only one names its
own cause.

Per request it records four numbers that split the round trip:

    connect_ms   DNS + TCP + TLS            — the network to PythonAnywhere
    ttfb_ms      request sent -> headers    — queueing for a worker + the view
    total_ms     to the last byte           — the above plus transferring the body
    app_ms       X-App-Ms, measured inside the view by our own code

So an entry with app_ms=15 and ttfb_ms=40000 puts 40 seconds somewhere between
PythonAnywhere's front door and our code starting — which is not something the
application can fix. app_ms=40000 puts it in our code, which is.

Summarise a file collected earlier with:

    python3 tools/probe_site.py --summarise ~/probe.csv
"""

import argparse
import atexit
import csv
import fcntl
import os
import socket
import ssl
import sys
import time
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPSConnection
from urllib.parse import urlparse

FIELDS = ["started", "url", "status", "connect_ms", "ttfb_ms", "total_ms", "bytes", "app_ms", "error"]


def single_instance(lockpath):
    """Exit quietly if another copy is already probing.

    This is what makes an @reboot line safe: starting the probe by hand and
    starting it again after a reboot cannot produce two copies writing to the
    same CSV. Deliberately duplicated in probe_storage.py rather than shared —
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


def probe_once(url, timeout):
    """One request on a fresh connection. Returns a row dict; never raises."""
    u = urlparse(url)
    started = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    row = {"started": started, "url": url, "status": "", "connect_ms": "",
           "ttfb_ms": "", "total_ms": "", "bytes": "", "app_ms": "", "error": ""}
    t0 = time.perf_counter()
    conn = None
    try:
        port = u.port or (443 if u.scheme == "https" else 80)
        if u.scheme == "https":
            conn = HTTPSConnection(u.hostname, port, timeout=timeout, context=ssl.create_default_context())
        else:
            conn = HTTPConnection(u.hostname, port, timeout=timeout)
        conn.connect()
        t_conn = time.perf_counter()
        # skip_host / skip_accept_encoding: putrequest adds both by default, and
        # adding them again sends each twice. A duplicate Host header is rejected
        # by nginx with a 400 before the request reaches the application at all —
        # which Flask's development server accepts happily, so this only shows up
        # against the real site.
        conn.putrequest("GET", u.path + (("?" + u.query) if u.query else ""),
                        skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", u.hostname)
        conn.putheader("User-Agent", "rink-booking-probe/1")
        conn.putheader("Accept-Encoding", "identity")   # measure the real body size
        conn.putheader("Connection", "close")
        conn.endheaders()
        resp = conn.getresponse()
        t_ttfb = time.perf_counter()
        body = resp.read()
        t_end = time.perf_counter()
        row.update(
            status=resp.status,
            connect_ms=round((t_conn - t0) * 1000, 1),
            ttfb_ms=round((t_ttfb - t_conn) * 1000, 1),
            total_ms=round((t_end - t0) * 1000, 1),
            bytes=len(body),
            app_ms=resp.getheader("X-App-Ms", ""),
        )
    except (socket.timeout, TimeoutError):
        row.update(error="timeout", total_ms=round((time.perf_counter() - t0) * 1000, 1))
    except Exception as e:                                  # noqa: BLE001 — a probe must not die
        row.update(error=f"{type(e).__name__}: {e}"[:120],
                   total_ms=round((time.perf_counter() - t0) * 1000, 1))
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                               # noqa: BLE001
                pass
    return row


def in_skip_window(now, window):
    """True while the local link is known to be busy (e.g. the nightly backup).

    window is 'HH:MM-HH:MM' in local time and may wrap past midnight.
    """
    if not window:
        return False
    start_s, end_s = window.split("-")
    start = tuple(int(x) for x in start_s.split(":"))
    end = tuple(int(x) for x in end_s.split(":"))
    cur = (now.hour, now.minute)
    if start <= end:
        return start <= cur < end
    return cur >= start or cur < end                        # wraps past midnight


def run(args):
    _lock = single_instance(args.lock)                      # noqa: F841 — held for the run
    urls = [args.base.rstrip("/") + p for p in ("/healthz", "/healthz/db", "/healthz/payload")]
    new = not os.path.exists(args.out) or os.path.getsize(args.out) == 0
    print(f"probing {', '.join(urls)}\nevery {args.interval}s -> {args.out}\n"
          f"printing anything slower than {args.report}s"
          + (f"; paused {args.skip_between} local time" if args.skip_between else "")
          + ". Ctrl-C to stop.", flush=True)
    paused = False
    checked = False
    with open(args.out, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        while True:
            cycle = time.time()
            if in_skip_window(datetime.now(), args.skip_between):
                if not paused:
                    print(f"{datetime.now():%H:%M} paused — local link busy", flush=True)
                    paused = True
                time.sleep(min(60, args.interval))
                continue
            if paused:
                print(f"{datetime.now():%H:%M} resumed", flush=True)
                paused = False
            cycle_rows = []
            for url in urls:
                row = probe_once(url, args.timeout)
                cycle_rows.append(row)
                w.writerow(row)
                fh.flush()
                slow = row["error"] or (row["total_ms"] and float(row["total_ms"]) >= args.report * 1000)
                if slow:
                    print(f"{row['started']}  {url:60} status={row['status']} "
                          f"connect={row['connect_ms']} ttfb={row['ttfb_ms']} "
                          f"total={row['total_ms']} app={row['app_ms']} {row['error']}", flush=True)
            if not checked:
                checked = True
                bad = [r for r in cycle_rows if r["status"] != 200 or r["app_ms"] == ""]
                if bad:
                    print("\n  *** THIS PROBE IS COLLECTING NOTHING USEFUL ***", flush=True)
                    for r in bad:
                        why = (f"HTTP {r['status']}" if r["status"] != 200
                               else "200 but no X-App-Ms header")
                        print(f"      {urlparse(r['url']).path:20} {why}  {r['error']}", flush=True)
                    print("  A 404 means the probe endpoints are not deployed: pull and Reload\n"
                          "  on PythonAnywhere. A 200 without X-App-Ms means the pull happened\n"
                          "  but the Reload did not. Stop this, fix it, and start again — 48\n"
                          "  hours of 404s is 48 hours wasted.\n", flush=True)
                else:
                    print("  first cycle OK — all three answered 200 with X-App-Ms.", flush=True)
            sleep = args.interval - (time.time() - cycle)
            if sleep > 0:
                time.sleep(sleep)


def summarise(path, threshold):
    with open(path, newline="") as fh:
        rows = [r for r in csv.DictReader(fh)]
    if not rows:
        sys.exit("empty file")
    print(f"{len(rows)} probes, {rows[0]['started']} -> {rows[-1]['started']}\n")
    by_url = {}
    for r in rows:
        by_url.setdefault(r["url"], []).append(r)
    print(f"{'endpoint':46} {'n':>5} {'stalls':>7} {'med total':>10} {'max total':>10} {'max app':>9}")
    print(f"{'-' * 46} {'-' * 5} {'-' * 7} {'-' * 10} {'-' * 10} {'-' * 9}")
    for url, rs in by_url.items():
        tot = sorted(float(r["total_ms"]) for r in rs if r["total_ms"])
        apps = [float(r["app_ms"]) for r in rs if r["app_ms"]]
        stalls = [r for r in rs if r["error"] or (r["total_ms"] and float(r["total_ms"]) >= threshold * 1000)]
        med = tot[len(tot) // 2] if tot else 0
        print(f"{urlparse(url).path:46} {len(rs):5} {len(stalls):7} {med:10.0f} "
              f"{(max(tot) if tot else 0):10.0f} {(max(apps) if apps else 0):9.0f}")
    # connect_ms is DNS + TCP + TLS, all of it handled by their front end before a
    # worker is involved. A saturated local uplink inflates it along with everything
    # else; a stall on the server does not touch it. So it separates "this house was
    # busy" from "that server was stuck", which matters because the two look
    # identical in total_ms alone.
    conns = sorted(float(r["connect_ms"]) for r in rows if r["connect_ms"])
    base = conns[len(conns) // 2] if conns else 0
    suspect_at = max(5 * base, 200)

    stalls = [r for r in rows
              if r["error"] or (r["total_ms"] and float(r["total_ms"]) >= threshold * 1000)]
    local = [r for r in stalls if r["connect_ms"] and float(r["connect_ms"]) >= suspect_at]

    print(f"\nnormal connect time {base:.0f} ms; a stall with connect over {suspect_at:.0f} ms "
          f"is marked LOCAL\n")
    print(f"stalls at or over {threshold}s, in time order:")
    for r in stalls:
        flag = "LOCAL?" if r in local else "      "
        print(f"  {flag} {r['started']}  {urlparse(r['url']).path:20} connect={r['connect_ms']:>8} "
              f"ttfb={r['ttfb_ms']:>9} total={r['total_ms']:>9} app={r['app_ms']:>8} {r['error']}")

    if stalls:
        print(f"\n  {len(stalls) - len(local)} of {len(stalls)} stalls had a normal connect time.")
        print( "  Those are the real ones: the connection was established at the usual")
        print( "  speed and then nothing came back, which a busy link here cannot cause.")
        if local:
            print(f"  The other {len(local)} were slow from the first packet — treat as this")
            print( "  end being busy unless the PythonAnywhere storage probe stalled at the")
            print( "  same moment, which settles it either way.")
    print("\nReading it: stalls on all three endpoints at the same moment = the server,")
    print("nothing to do with our query or our payload. Big ttfb with small app = time")
    print("spent before our code ran. Big total with small ttfb = transferring the body.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="https://booking.palmerston-bowls.club", help="site root")
    ap.add_argument("--out", default="probe.csv", help="CSV to append to")
    ap.add_argument("--interval", type=float, default=20.0, help="seconds between cycles (default 20)")
    ap.add_argument("--timeout", type=float, default=120.0, help="per-request timeout (default 120)")
    ap.add_argument("--report", type=float, default=3.0, help="print anything this slow, in seconds")
    ap.add_argument("--lock", default="~/.probe_site.lock", help="lock file; a second copy exits quietly")
    ap.add_argument("--skip-between", metavar="HH:MM-HH:MM", default="",
                    help="pause while the local link is busy, e.g. 03:45-04:45 for the nightly backup")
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
