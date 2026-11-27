#!/usr/bin/env python3
"""Locate the grid stalls in PythonAnywhere's access log.

Run it on PythonAnywhere, where the logs are:

    python3 tools/analyse_access_log.py

The access log records, for every request, the second it completed and how long
it took. That is enough to reconstruct when each request *started* (completion
minus duration) and therefore which requests were in flight at the same moment —
which is the question that matters and the one a minute-resolution reading of the
log cannot answer.

Four things it reports, in the order they change the conclusion:

  1. OVERLAP. During a stall, was anything else being served normally? If fast
     requests keep completing while a request is stuck, the server is fine and
     that one request is stuck on something of its own. If nothing completes for
     the whole stall and then several finish together, requests are being
     serialised behind a shared resource.

  2. EPISODES. Stalls grouped into overlapping clusters, with the spread of
     completion times inside each. A cluster that releases within one second is
     a queue draining, not three independent slow requests.

  3. EXPOSURE. Stall rate per endpoint, next to that endpoint's share of the
     hours of the day it actually has traffic in. The grid endpoints are the
     only ones anything polls, so they are the only ones exposed to a stall that
     arrives at an arbitrary moment. Comparing raw percentages between a polled
     endpoint and a human-driven one is the mistake this table exists to stop.

  4. CLOCK BIAS. Stalls per minute-of-hour, against requests per minute-of-hour.
     "Stalls happen at :01, :10, :20 and :52" only means something if requests
     are not also concentrated there.

Nothing here writes anything or needs the app; it only reads log files.
"""

import argparse
import glob
import gzip
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta

# 1.2.3.4 - - [02/Aug/2026:09:12:31 +0000] "GET /grid-data?date=... HTTP/1.1" 200 12345 ...
LINE_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] '
    r'"(?P<method>[A-Z]+) (?P<path>[^"]*?) HTTP/[\d.]+" '
    r'(?P<status>\d{3}) (?P<bytes>\d+|-)'
)
RT_RE = re.compile(r'response-time=(?P<rt>[\d.]+)')
TS_FMT = "%d/%b/%Y:%H:%M:%S %z"


class Req:
    __slots__ = ("end", "rt", "start", "method", "path", "endpoint", "status", "bytes", "ip")

    def __init__(self, end, rt, method, path, status, nbytes, ip):
        self.end = end
        self.rt = rt
        self.start = end - timedelta(seconds=rt)
        self.method = method
        self.path = path
        self.endpoint = path.split("?", 1)[0]
        self.status = status
        self.bytes = nbytes
        self.ip = ip

    def __repr__(self):
        return f"{self.end:%Y-%m-%d %H:%M:%S} {self.rt:7.3f}s {self.status} {self.endpoint}"


def parse(paths):
    reqs, skipped, unmatched_sample = [], 0, []
    for p in paths:
        opener = gzip.open if p.endswith(".gz") else open
        with opener(p, "rt", errors="replace") as fh:
            for line in fh:
                m = LINE_RE.match(line)
                rt = RT_RE.search(line)
                if not m or not rt:
                    skipped += 1
                    if len(unmatched_sample) < 3 and line.strip():
                        unmatched_sample.append(line.rstrip()[:200])
                    continue
                try:
                    end = datetime.strptime(m.group("ts"), TS_FMT)
                except ValueError:
                    skipped += 1
                    continue
                nbytes = m.group("bytes")
                reqs.append(Req(
                    end, float(rt.group("rt")), m.group("method"), m.group("path"),
                    int(m.group("status")), int(nbytes) if nbytes.isdigit() else 0,
                    m.group("ip"),
                ))
    reqs.sort(key=lambda r: r.start)
    return reqs, skipped, unmatched_sample


def overlapping(reqs, lo, hi):
    """Every request whose [start, end] intersects [lo, hi]."""
    return [r for r in reqs if r.start <= hi and r.end >= lo]


def report_overlap(reqs, slow, threshold, fast_max, limit):
    print(f"\n{'=' * 78}\n1. OVERLAP — what else was the server doing during each stall?\n{'=' * 78}")
    print(f"   'fast' below means a request that itself took under {fast_max}s.\n")
    if not slow:
        print("   No stalls in this log.")
        return
    clean = 0
    for s in slow[:limit]:
        others = [r for r in overlapping(reqs, s.start, s.end) if r is not s]
        fast = [r for r in others if r.rt < fast_max]
        alsoslow = [r for r in others if r.rt >= threshold]
        if not fast:
            clean += 1
        print(f"   {s.end:%d %b %H:%M:%S} {s.rt:6.1f}s {s.endpoint}")
        print(f"      in flight {s.start:%H:%M:%S} -> {s.end:%H:%M:%S}: "
              f"{len(fast)} fast, {len(alsoslow)} also stalled")
        if fast:
            span = f"{min(r.end for r in fast):%H:%M:%S}-{max(r.end for r in fast):%H:%M:%S}"
            kinds = ", ".join(f"{k} x{v}" for k, v in Counter(r.endpoint for r in fast).most_common(4))
            print(f"      fast completions {span}: {kinds}")
    if len(slow) > limit:
        print(f"   ... {len(slow) - limit} more stalls not shown (--limit to raise)")
    shown = min(len(slow), limit)
    print(f"\n   VERDICT INPUT: {clean} of the {shown} stalls shown had nothing else complete "
          f"while stuck.")
    print( "   All of them  -> requests are serialised behind one shared resource.")
    print( "   None of them -> the server kept serving; the stall is specific to")
    print( "                   those requests, not to the server as a whole.")
    print( "   ⚠ On a near-idle site this test has little power: 'nothing else")
    print( "   completed' is trivially true when nothing else was being asked for.")
    print( "   Weigh the episodes with SEVERAL requests in section 2 instead — those")
    print( "   are the ones where something else was in flight and could have shown")
    print( "   the server was fine.")


def report_episodes(slow, limit):
    print(f"\n{'=' * 78}\n2. EPISODES — stalls that overlap each other, and how they end\n{'=' * 78}\n")
    if not slow:
        print("   None.")
        return
    episodes, cur = [], [slow[0]]
    for r in slow[1:]:
        if r.start <= max(x.end for x in cur):
            cur.append(r)
        else:
            episodes.append(cur)
            cur = [r]
    episodes.append(cur)
    print(f"   {len(slow)} stalls form {len(episodes)} episode{'s' if len(episodes) != 1 else ''}.\n")
    for ep in episodes[:limit]:
        lo, hi = min(r.start for r in ep), max(r.end for r in ep)
        spread = (max(r.end for r in ep) - min(r.end for r in ep)).total_seconds()
        kinds = ", ".join(f"{k} x{v}" for k, v in Counter(r.endpoint for r in ep).most_common(5))
        ips = len({r.ip for r in ep})
        print(f"   {lo:%d %b %H:%M:%S} -> {hi:%H:%M:%S} ({(hi - lo).total_seconds():5.1f}s)  "
              f"{len(ep)} requests, {ips} client IP(s)")
        print(f"      completions spread over {spread:.1f}s   {kinds}")
    if len(episodes) > limit:
        print(f"   ... {len(episodes) - limit} more episodes not shown")
    print( "\n   VERDICT INPUT: a spread near 0s with several requests means they were")
    print( "   released together — a queue draining. Spread similar to the episode")
    print( "   length means they were slow independently.")


def report_exposure(reqs, threshold):
    print(f"\n{'=' * 78}\n3. EXPOSURE — stall rate per endpoint, and how exposed each one is\n{'=' * 78}\n")
    by_ep = defaultdict(list)
    for r in reqs:
        by_ep[r.endpoint].append(r)
    total_hours = len({(r.end.date(), r.end.hour) for r in reqs}) or 1
    print(f"   {'endpoint':32} {'reqs':>6} {'stalls':>7} {'rate':>7} {'hours seen':>11} {'med bytes':>10}")
    print(f"   {'-' * 32} {'-' * 6} {'-' * 7} {'-' * 7} {'-' * 11} {'-' * 10}")
    for ep, rs in sorted(by_ep.items(), key=lambda kv: -len(kv[1])):
        if len(rs) < 3:
            continue
        st = [r for r in rs if r.rt >= threshold]
        hours = len({(r.end.date(), r.end.hour) for r in rs})
        sizes = sorted(r.bytes for r in rs)
        med = sizes[len(sizes) // 2]
        print(f"   {ep[:32]:32} {len(rs):6} {len(st):7} {100 * len(st) / len(rs):6.1f}% "
              f"{hours:5}/{total_hours:<5} {med:10}")
    print( "\n   VERDICT INPUT: an endpoint present in few hours has had few chances to")
    print( "   meet a stall. Only compare rates between endpoints with similar")
    print( "   'hours seen'. If none is comparable, this log cannot tell you whether")
    print( "   the stalls are endpoint-specific — the probes are what answer that.")

    print( "\n   Stalled vs normal response size, same endpoint (payload theory):")
    for ep, rs in sorted(by_ep.items(), key=lambda kv: -len(kv[1]))[:6]:
        st = [r.bytes for r in rs if r.rt >= threshold]
        fa = [r.bytes for r in rs if r.rt < threshold]
        if st and fa:
            print(f"   {ep[:32]:32} stalled avg {sum(st) / len(st):9.0f} B   "
                  f"normal avg {sum(fa) / len(fa):9.0f} B")


def report_by_day(reqs, threshold):
    print(f"\n{'=' * 78}\n5. BY DAY — is it still happening, and is it getting better or worse?\n{'=' * 78}\n")
    by_day = defaultdict(list)
    for r in reqs:
        by_day[r.start.date()].append(r)
    print(f"   {'date':12} {'reqs':>6} {'stalls':>7} {'rate':>7} {'worst':>8} {'over 60s':>9}")
    print(f"   {'-' * 12} {'-' * 6} {'-' * 7} {'-' * 7} {'-' * 8} {'-' * 9}")
    for d in sorted(by_day):
        rs = by_day[d]
        st = [r for r in rs if r.rt >= threshold]
        worst = max((r.rt for r in rs), default=0)
        over60 = sum(1 for r in rs if r.rt >= 60)
        bar = "#" * min(30, round(100 * len(st) / len(rs)))
        print(f"   {d:%d %b %Y}  {len(rs):6} {len(st):7} {100 * len(st) / len(rs):6.1f}% "
              f"{worst:7.0f}s {over60:9}  {bar}")
    print( "\n   VERDICT INPUT: this is the row that decides a launch, not a diagnosis.")
    print( "   A rate that is falling towards zero over the last few days is a problem")
    print( "   being fixed by somebody. A flat rate is a problem nobody is fixing, and")
    print( "   the only question then is whose problem it is.")


def report_clock(reqs, slow):
    print(f"\n{'=' * 78}\n4. CLOCK BIAS — do stalls prefer certain minutes, allowing for traffic?\n{'=' * 78}\n")
    if not slow:
        print("   No stalls.")
        return
    all_min = Counter(r.start.minute for r in reqs)
    slow_min = Counter(r.start.minute for r in slow)
    rate = len(slow) / len(reqs)
    rows = []
    for m in range(60):
        n = all_min.get(m, 0)
        if n < 5:
            continue
        obs = slow_min.get(m, 0)
        exp = n * rate
        rows.append((obs - exp, m, obs, exp, n))
    rows.sort(reverse=True)
    print(f"   overall stall rate {100 * rate:.1f}%  (expected column = that rate applied)")
    print(f"   {'minute':>7} {'requests':>9} {'stalls':>7} {'expected':>9} {'excess':>8}")
    for excess, m, obs, exp, n in rows[:8]:
        print(f"   :{m:02d}    {n:9} {obs:7} {exp:9.1f} {excess:+8.1f}")
    print( "\n   VERDICT INPUT: a minute with several stalls where under one was")
    print( "   expected is a real periodic event, and periodic events at fixed")
    print( "   minutes past the hour are not generated by club members.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("logs", nargs="*", help="access log files (default: /var/log/*.access.log*)")
    ap.add_argument("--threshold", type=float, default=5.0, help="seconds; a request at or above this is a stall (default 5)")
    ap.add_argument("--fast", type=float, default=1.0, help="seconds; a request below this is 'fast' (default 1)")
    ap.add_argument("--limit", type=int, default=15, help="how many stalls/episodes to print (default 15)")
    args = ap.parse_args()

    paths = args.logs or sorted(glob.glob("/var/log/*.access.log*"))
    if not paths:
        sys.exit("No access logs found. Pass paths explicitly, e.g.\n"
                 "  python3 tools/analyse_access_log.py /var/log/*.access.log*")

    reqs, skipped, sample = parse(paths)
    if not reqs:
        print("Parsed no requests. The log format is not what this script expects.")
        for s in sample:
            print("  unmatched:", s)
        sys.exit(1)

    slow = [r for r in reqs if r.rt >= args.threshold]
    span_lo, span_hi = reqs[0].start, max(r.end for r in reqs)
    print(f"{len(reqs)} requests from {len(paths)} file(s), {span_lo:%d %b %H:%M} -> {span_hi:%d %b %H:%M}")
    print(f"{skipped} lines unparsed" + (f"  (e.g. {sample[0]})" if skipped and sample else ""))
    buckets = [(0, 1), (1, 5), (5, 10), (10, 20), (20, 60), (60, 1e9)]
    print("\n   duration distribution:")
    for lo, hi in buckets:
        n = sum(1 for r in reqs if lo <= r.rt < hi)
        label = f"{lo:g}-{hi:g}s" if hi < 1e9 else f"{lo:g}s+"
        print(f"   {label:>10} {n:6}  {'#' * min(60, n * 60 // max(1, len(reqs)))}")

    report_overlap(reqs, slow, args.threshold, args.fast, args.limit)
    report_episodes(slow, args.limit)
    report_exposure(reqs, args.threshold)
    report_by_day(reqs, args.threshold)
    report_clock(reqs, slow)


if __name__ == "__main__":
    main()
