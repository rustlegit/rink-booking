# app/calendar.py — the club website's calendar, read from the booking system.
#
# The Calendar page on palmerston-bowls.club holds an empty placeholder and one
# line loading /calendar.js from this site (main/routes.py). The script carries
# the entries in it and fills the placeholder with the matches table, so the
# page shows the bookings as they stand when it is opened.
#
# A booking is on the calendar when its on_calendar is set: from the workbook's
# On calendar column for Club Matches, Friendly Matches and Other, or by staff
# on an Other booking made on the grid. The table's look is the club website's
# stylesheet (the cal-* classes); this file writes class names only.

import json
from datetime import datetime, time as time_type

# The booking types whose workbooks carry the Start Time and On calendar
# columns. Staff set the same two on the grid for Other only: Match and Friendly
# Match come from the workbooks.
CALENDAR_TYPES = ("match", "friendly_match", "other")


def parse_time(value):
    """A start time as typed in a workbook cell or a form, as a number like
    session_time (930, 1815).

    Returns (time or None, error or None). Blank is (None, None).
    Accepts an Excel time, 9:30, 09.30, 930, 9:30 am, 2pm, 18:15.
    """
    if value is None:
        return None, None
    if isinstance(value, datetime):
        # A real time cell arrives as a time. A number of 1 or more in a
        # time-formatted cell (14, 2, 1.5) arrives as a datetime, whose time
        # part is midnight or noon — not what was typed.
        return None, "not a time"
    if isinstance(value, time_type):
        return value.hour * 100 + value.minute, None
    if isinstance(value, bool):
        return None, "not a time"
    if isinstance(value, (int, float)) and 0 <= value < 1:
        # Excel holds a time as a fraction of a day.
        mins = round(value * 24 * 60)
        return (mins // 60) * 100 + mins % 60, None
    text = str(value).strip().lower().replace(" ", "").replace(".", ":")
    if not text:
        return None, None
    suffix = None
    for s in ("am", "pm"):
        if text.endswith(s):
            suffix, text = s, text[:-2]
    if ":" in text:
        h, _, m = text.partition(":")
    elif text.isdigit() and len(text) in (3, 4):
        h, m = text[:-2], text[-2:]
    else:
        h, m = text, "00"
    if not (h.isdigit() and m.isdigit() and len(m) == 2):
        return None, "not a time"
    h, m = int(h), int(m)
    if suffix:
        if not 1 <= h <= 12:
            return None, "not a time"
        if suffix == "pm" and h != 12:
            h += 12
        if suffix == "am" and h == 12:
            h = 0
    if h > 23 or m > 59:
        return None, "not a time"
    return h * 100 + m, None


def format_time(t):
    """930 -> '9:30 am', 1815 -> '6:15 pm', as the calendar has always shown."""
    h, m = divmod(t, 100)
    period = "am" if h < 12 else "pm"
    h = h % 12 or 12
    return f"{h}:{m:02d} {period}"


def entries(today):
    """The calendar's rows from today on: one per event, gathering the rinks
    that share a date, start time and card text. Cancelled bookings, the
    second and later sessions of a multi-session booking, and the rinks a pool
    event grew are left out."""
    from app.models import Slot

    slots = (Slot.query
             .filter(Slot.on_calendar.is_(True),
                     Slot.cancelled_at.is_(None),
                     Slot.is_double_continuation.is_(False),
                     Slot.auto_allocated.is_(False),
                     Slot.date >= today)
             .all())
    seen = {}
    for s in slots:
        t = s.calendar_time if s.calendar_time is not None else s.session_time
        key = (s.date, t, s.line1 or "", s.line2 or "", s.line3 or "")
        seen.setdefault(key, None)
    rows = sorted(seen, key=lambda k: (k[0], k[1], k[2].lower(), k[3].lower(), k[4].lower()))
    return [{"date": d.isoformat(), "time": format_time(t),
             "category": l1, "competition": l2, "visitors": l3}
            for d, t, l1, l2, l3 in rows]


# The script the website loads. %ENTRIES% is replaced with the JSON list. The
# browser drops entries dated before its own today, so a copy held in a cache
# past midnight still starts at today.
_SCRIPT = r"""// Palmerston Indoor Bowls Club — the matches table on the club calendar.
// Served by the booking system (booking.palmerston-bowls.club), which holds
// the bookings. The look of the table is set by the club website's stylesheet.
(function () {
  var box = document.getElementById("club-calendar");
  if (!box) return;
  var entries = %ENTRIES%;
  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c];
    });
  }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  var days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var now = new Date();
  var today = now.getFullYear() + "-" + pad(now.getMonth() + 1) + "-" + pad(now.getDate());
  var rows = entries.filter(function (e) { return e.date >= today; }).map(function (e) {
    var p = e.date.split("-"), d = new Date(+p[0], +p[1] - 1, +p[2]);
    var label = days[d.getDay()] + " " + pad(d.getDate()) + " " + months[d.getMonth()];
    return '<tr><td class="fw-semibold cal-date">' + label +
      '</td><td class="cal-time">' + esc(e.time) +
      '</td><td class="cal-cat">' + esc(e.category) +
      '</td><td class="cal-comp">' + esc(e.competition) +
      '</td><td class="cal-vis">' + esc(e.visitors) + '</td></tr>';
  }).join("");
  box.innerHTML =
    '<div class="table-responsive col- col-sm-12 mx-auto">' +
    '<table class="table table-sm border-dark table-striped table-responsive-sm calendar">' +
    '<thead><tr><th class="col-sm-2">Date</th><th class="col-sm-1">Time</th>' +
    '<th class="col-sm-3">Category</th><th class="col-sm-3">Competition</th>' +
    '<th class="col-sm-3">Visitors</th></tr></thead><tbody>' +
    (rows || '<tr><td colspan="5">No matches are arranged at present.</td></tr>') +
    '</tbody></table></div>';
})();
"""


def script(today):
    # "</" is escaped so no entry's text can close a <script> element early.
    data = json.dumps(entries(today), ensure_ascii=False).replace("</", "<\\/")
    return _SCRIPT.replace("%ENTRIES%", data)
