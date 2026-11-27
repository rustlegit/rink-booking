# app/staff/workbook.py — batch bookings as Excel workbooks.
#
# One workbook per booking type, one sheet per batch. The system builds the
# workbook fresh on every download from what it holds, admin edits it in Excel
# or LibreOffice, and uploads it. Every sheet that changed goes through the
# same diff, conflict check and apply as a single batch did (batch_upload.py);
# one review screen covers them all.
#
# The booking system is the record. A workbook is never edited by the system,
# only built: opening and saving the club's own workbooks with openpyxl drops
# colour scales, some conditional formatting and the print settings.
#
# A hidden sheet carries the booking type and the time the workbook was made.
# The upload refuses a workbook made before the last upload of its type (it
# would put back what that upload changed), and flags each batch with a grid
# change made after it.
#
# The league upload is not here: its file comes from the league system and
# stays CSV (league_upload.py).

import io
from datetime import date as date_type, datetime, time as time_type

from app.calendar import CALENDAR_TYPES, parse_time
from app.staff.batch_upload import _MAX_LINE_LEN, _get_session_times, _continuation_times

# (booking type key, workbook title), in the order the staff panel offers them.
WORKBOOK_TYPES = [
    ("match",          "Club Matches"),
    ("friendly_match", "Friendly Matches"),
    ("other",          "Other"),
    ("mixed_drive",    "Mixed Drive"),
    ("ladder",         "Ladder"),
    ("closed",         "Closed"),
]
WORKBOOK_TITLES = dict(WORKBOOK_TYPES)

NEW_SHEET    = "New"       # the empty sheet every download carries
INFO_SHEET   = "System"    # hidden: booking type and made-at time
FORMAT       = 1
# To the microsecond, as Batch.uploaded_at is: a download in the same second as
# an upload is still after it.
MADE_AT_FORMAT = "%Y-%m-%d %H:%M:%S.%f"

# Card lines 1-3, as the workbook heads them. A column appears only for a line
# the type takes from the file (line{N}_source = "text").
TEXT_HEADERS = {1: "Category", 2: "Competition", 3: "Visitors"}

H_DATE, H_SESSION, H_NUM_SESSIONS, H_NUM_RINKS = (
    "Date", "First Session", "No of Sessions", "No of Rinks")

# The club website's calendar (app/calendar.py), last on the sheet for the
# types in CALENDAR_TYPES. A blank Start Time is the session's own time.
H_START, H_ON_CAL = "Start Time", "On calendar"
_YES = {"yes", "y", "x", "1", "true"}
_NO  = {"no", "n", "0", "false"}

# Excel's own rules for a sheet name, plus the two names the workbook uses.
_BAD_SHEET_CHARS = set('[]:*?/\\')
_RESERVED = {NEW_SHEET.lower(), INFO_SHEET.lower(), "history"}

# What shows on one line of a grid card before it is cut with an ellipsis,
# measured 1 Nov 2026 on the members' grid (the columns are a fixed width on
# every screen; the kiosk's larger cards show a few more). A bold line holds
# fewer. Advice in the heading's note only: the upload stores up to
# batch_upload._MAX_LINE_LEN.
CARD_CHARS_BOLD  = 15
CARD_CHARS_PLAIN = 19


def card_chars(bt_cfg, n):
    """Advised length of card line n for a type. Line 1 is always bold on the
    grid; another line is bold where its line{n}_style says so."""
    bold = n == 1 or bt_cfg.get(f"line{n}_style", "") == "bold"
    return CARD_CHARS_BOLD if bold else CARD_CHARS_PLAIN

# Rows formatted ready for typing, below the last booking on each sheet.
_SPARE_ROWS = 60


def text_lines(bt_cfg):
    """The card lines (1-3) this booking type takes from the workbook."""
    return [n for n in (1, 2, 3) if bt_cfg.get(f"line{n}_source", "none") == "text"]


def sheet_name_problem(name):
    """Why name cannot be a batch's sheet, or None."""
    if not name or not name.strip():
        return "a sheet name cannot be blank"
    if len(name) > 31:
        return "Excel allows at most 31 characters in a sheet name"
    if set(name) & _BAD_SHEET_CHARS:
        return "Excel does not allow [ ] : * ? / \\ in a sheet name"
    if name.startswith("'") or name.endswith("'"):
        return "Excel does not allow a sheet name to start or end with '"
    if name.lower() in _RESERVED:
        return f"'{name}' is a name the workbook keeps for itself"
    return None


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

def _batch_rows(type_key, today):
    """{batch: [row dict]} for every batch holding live bookings of this type
    from today on. A row is one line of the sheet: the rinks that share a date,
    session, length and card text. Rinks the system grew for a pool event and
    the continuation halves of a multi-session booking are not rows."""
    from app.models import Slot

    slots = (Slot.query
             .filter(Slot.batch_id.isnot(None),
                     Slot.booking_type_key == type_key,
                     Slot.cancelled_at.is_(None),
                     Slot.is_double_continuation.is_(False),
                     Slot.auto_allocated.is_(False),
                     Slot.date >= today)
             .all())
    grouped = {}
    for s in slots:
        key = (s.date, s.session_time, s.num_sessions or 1, s.line1, s.line2, s.line3,
               bool(s.on_calendar), s.calendar_time)
        grouped.setdefault(s.batch, {}).setdefault(key, set()).add(s.rink.number)
    out = {}
    for batch, rows in grouped.items():
        out[batch] = [
            {"date": k[0], "session_time": k[1], "num_sessions": k[2],
             "lines": (k[3], k[4], k[5]), "on_calendar": k[6], "calendar_time": k[7],
             "rinks": sorted(r)}
            for k, r in sorted(rows.items(),
                               key=lambda kv: (kv[0][0], kv[0][1], min(kv[1])))
        ]
    return out


def build_workbook(type_key, cfg, made_at, today):
    """Build the workbook for one booking type.

    made_at — naive UTC datetime, written to the hidden sheet.
    Returns (xlsx bytes, problems). problems is a list of reasons the workbook
    cannot be made; when it is not empty the bytes are None.
    """
    from openpyxl import Workbook

    bt_cfg    = cfg["BOOKING_TYPES"][type_key]
    num_rinks = cfg["NUM_RINKS"]
    lines     = text_lines(bt_cfg)
    calendar  = type_key in CALENDAR_TYPES
    batches   = _batch_rows(type_key, today)

    problems = []
    seen = {}
    for batch in batches:
        why = sheet_name_problem(batch.batch_id)
        if why:
            problems.append(f"Batch '{batch.batch_id}': {why}.")
        low = batch.batch_id.lower()
        if low in seen:
            problems.append(f"Batches '{seen[low]}' and '{batch.batch_id}' differ only in "
                            "capitals, which Excel treats as the same sheet name.")
        seen[low] = batch.batch_id

    sc_cache = {}
    sheets = []
    for batch in sorted(batches, key=lambda b: b.batch_id.lower()):
        rows = []
        for r in batches[batch]:
            times = _get_session_times(r["date"], sc_cache)
            if r["session_time"] not in times:
                problems.append(
                    f"Batch '{batch.batch_id}', {r['date']:%d %b %Y}: the booking at "
                    f"{r['session_time']} is not at one of that day's session times.")
                continue
            rows.append({**r, "session": times.index(r["session_time"]) + 1})
        sheets.append((batch.batch_id, rows))
    if problems:
        return None, problems

    from app.models import SessionConfig
    max_sessions = max([len(sc.session_times.split(",")) for sc in SessionConfig.query.all()] + [1])
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets:
        _write_sheet(wb.create_sheet(name), rows, lines, bt_cfg, num_rinks, max_sessions,
                     made_at, calendar)
    _write_sheet(wb.create_sheet(NEW_SHEET), [], lines, bt_cfg, num_rinks, max_sessions,
                 made_at, calendar)

    info = wb.create_sheet(INFO_SHEET)
    info["A1"] = "The booking system reads this sheet. Leave it as it is."
    info["A3"], info["B3"] = "Booking type", type_key
    info["A4"], info["B4"] = "Made at (UTC)", made_at.strftime(MADE_AT_FORMAT)
    info["A5"], info["B5"] = "Format", FORMAT
    info.sheet_state = "hidden"
    wb.active = 0

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), []


def _headers(lines, num_rinks, calendar):
    return ([H_DATE, H_SESSION, H_NUM_SESSIONS]
            + list(range(1, num_rinks + 1))
            + [TEXT_HEADERS[n] for n in lines]
            + ([H_START, H_ON_CAL] if calendar else []))


def _write_sheet(ws, rows, lines, bt_cfg, num_rinks, max_sessions, made_at, calendar):
    from openpyxl.comments import Comment
    from openpyxl.formatting.rule import CellIsRule, ColorScaleRule
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    headers = _headers(lines, num_rinks, calendar)
    first_rink_col = 4
    last_rink_col  = 3 + num_rinks
    rink_l0, rink_l1 = get_column_letter(first_rink_col), get_column_letter(last_rink_col)
    last_text_col = last_rink_col + len(lines)
    start_col, cal_col = last_text_col + 1, last_text_col + 2
    last_col = len(headers)
    last_row = len(rows) + 1 + _SPARE_ROWS

    head_font = Font(bold=True)
    head_fill = PatternFill("solid", fgColor="DDDDDD")
    for c, h in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=c, value=h)
        cell.font = head_font
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
    ws.cell(row=1, column=2).comment = Comment(
        f"1-{max_sessions}",
        "Booking system")
    for j, n in enumerate(lines):
        ws.cell(row=1, column=last_rink_col + 1 + j).comment = Comment(
            f"Maximum {card_chars(bt_cfg, n)} characters",
            "Booking system")
    if calendar:
        ws.cell(row=1, column=start_col).comment = Comment(
            "The time shown on the club calendar, such as 10:00. "
            "Leave empty for the session's own time.", "Booking system")
        ws.cell(row=1, column=cal_col).comment = Comment(
            "Yes to show the row on the club website's calendar.", "Booking system")

    for i, r in enumerate(rows, start=2):
        ws.cell(row=i, column=1, value=r["date"])
        ws.cell(row=i, column=2, value=r["session"])
        ws.cell(row=i, column=3, value=r["num_sessions"])
        for rn in r["rinks"]:
            ws.cell(row=i, column=3 + rn, value=1)
        for j, n in enumerate(lines):
            c = ws.cell(row=i, column=last_rink_col + 1 + j, value=r["lines"][n - 1])
            # Card text is text: openpyxl would store "=..." as a formula.
            if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
                c.data_type = "s"
        if calendar:
            if r["calendar_time"] is not None:
                h, m = divmod(r["calendar_time"], 100)
                ws.cell(row=i, column=start_col, value=time_type(h, m))
            ws.cell(row=i, column=cal_col, value="Yes" if r["on_calendar"] else None)

    for i in range(2, last_row + 1):
        ws.cell(row=i, column=1).number_format = "ddd dd/mm/yy"
        for c in range(first_rink_col, last_col + 1):
            ws.cell(row=i, column=c).alignment = Alignment(
                horizontal="center" if c <= last_rink_col else "left")
        for c in range(last_rink_col + 1, last_text_col + 1):
            ws.cell(row=i, column=c).number_format = "@"
        if calendar:
            ws.cell(row=i, column=start_col).number_format = "h:mm"
            ws.cell(row=i, column=start_col).alignment = Alignment(horizontal="center")
            ws.cell(row=i, column=cal_col).alignment = Alignment(horizontal="center")

    # Colouring: the dates shade from light to darker through the sheet, and a
    # booked rink is filled.
    ws.conditional_formatting.add(
        f"A2:A{last_row}",
        ColorScaleRule(start_type="min", start_color="FFFFFF",
                       end_type="max", end_color="9BC2E6"))
    ws.conditional_formatting.add(
        f"{rink_l0}2:{rink_l1}{last_row}",
        CellIsRule(operator="equal", formula=["1"],
                   fill=PatternFill("solid", fgColor="A9D08E")))

    # Checks Excel makes as a value is typed.
    dv_rink = DataValidation(type="whole", operator="equal", formula1="1", allow_blank=True,
                             showErrorMessage=True, errorTitle="Rink",
                             error="Put 1 in a rink's column to book it, or leave it empty.")
    dv_rink.add(f"{rink_l0}2:{rink_l1}{last_row}")
    dv_session = DataValidation(type="whole", operator="between", formula1="1",
                                formula2=str(max_sessions), allow_blank=True,
                                showErrorMessage=True, errorTitle="First Session",
                                error=f"A session number from 1 to {max_sessions}.")
    dv_session.add(f"B2:B{last_row}")
    dv_count = DataValidation(type="whole", operator="greaterThanOrEqual", formula1="1",
                              allow_blank=True, showErrorMessage=True,
                              errorTitle="No of Sessions", error="A whole number, 1 or more.")
    dv_count.add(f"C2:C{last_row}")
    dv_date = DataValidation(type="date", operator="greaterThan", formula1="36526",
                             allow_blank=True, showErrorMessage=True, errorTitle="Date",
                             error="A date, such as 14/11/26.")
    dv_date.add(f"A2:A{last_row}")
    for dv in (dv_rink, dv_session, dv_count, dv_date):
        ws.add_data_validation(dv)
    if calendar:
        sl, cl = get_column_letter(start_col), get_column_letter(cal_col)
        dv_start = DataValidation(type="time", operator="between", formula1="0",
                                  formula2="0.999988", allow_blank=True, showErrorMessage=True,
                                  errorTitle="Start Time", error="A time, such as 10:00 or 18:15.")
        dv_start.add(f"{sl}2:{sl}{last_row}")
        dv_cal = DataValidation(type="list", formula1='"Yes,No"', allow_blank=True,
                                showErrorMessage=True, errorTitle="On calendar",
                                error="Yes, No, or leave it empty for No.")
        dv_cal.add(f"{cl}2:{cl}{last_row}")
        for dv in (dv_start, dv_cal):
            ws.add_data_validation(dv)

    ws.column_dimensions["A"].width = 14
    for col in ("B", "C"):
        ws.column_dimensions[col].width = 9
    for c in range(first_rink_col, last_rink_col + 1):
        ws.column_dimensions[get_column_letter(c)].width = 4
    for c in range(last_rink_col + 1, last_text_col + 1):
        ws.column_dimensions[get_column_letter(c)].width = 24
    if calendar:
        ws.column_dimensions[get_column_letter(start_col)].width = 10
        ws.column_dimensions[get_column_letter(cal_col)].width = 11
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "B2"

    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "1:1"
    ws.print_options.gridLines = True
    ws.oddHeader.center.text = "&A"
    from app.utils import to_local
    ws.oddFooter.left.text = f"Downloaded {to_local(made_at):%d %b %Y %H:%M}"
    ws.oddFooter.right.text = "Page &P of &N"


# ---------------------------------------------------------------------------
# Upload — reading
# ---------------------------------------------------------------------------

class NotAWorkbook(Exception):
    """The file is not a workbook this system made."""


def _blank(v):
    return v is None or (isinstance(v, str) and not v.strip())


def _whole(v):
    """A cell value as a whole number, or None if it is not one."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


def _as_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date_type):
        return v
    if isinstance(v, str):
        parts = v.strip().split(None, 1)
        text = parts[1] if len(parts) == 2 else parts[0]
        for fmt in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                pass
    return None


def _as_text(v):
    if _blank(v):
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def read_workbook(file_bytes, cfg):
    """Read an uploaded workbook.

    Returns (type_key, made_at, sheets, errors, warnings):
        sheets — [(sheet name, [row dict])], in the workbook's order, the New
                 sheet left out. Each row dict is one booking on one rink, keyed
                 as batch_upload.build_diff expects, plus 'where' for messages:
                 {date (ISO), session (1-based index), num_sessions, rink_number,
                  line1, line2, line3, where}
    Raises NotAWorkbook when the file is not one this system made.
    """
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(file_bytes), data_only=True)
    except Exception as e:
        raise NotAWorkbook(f"The file could not be read as an Excel workbook ({e}).")

    info = next((ws for ws in wb.worksheets if ws.title == INFO_SHEET), None)
    if info is None or info["B3"].value not in WORKBOOK_TITLES:
        raise NotAWorkbook("This is not a workbook downloaded from the booking system.")
    type_key = info["B3"].value
    try:
        made_at = datetime.strptime(str(info["B4"].value).strip(), MADE_AT_FORMAT)
    except ValueError:
        raise NotAWorkbook("The workbook's hidden System sheet has been changed. "
                           "Download a fresh workbook and make the changes in that.")

    bt_cfg    = cfg["BOOKING_TYPES"][type_key]
    num_rinks = cfg["NUM_RINKS"]
    lines     = text_lines(bt_cfg)
    calendar  = type_key in CALENDAR_TYPES

    errors, warnings, sheets = [], [], []
    names_seen = set()
    for ws in wb.worksheets:
        name = ws.title
        if name == INFO_SHEET:
            continue
        rows, sheet_errors, sheet_warnings, used = _read_sheet(ws, lines, num_rinks, calendar)
        if name.strip().lower() == NEW_SHEET.lower():
            if used:
                errors.append(
                    f"The '{name}' sheet has bookings on it. Give the sheet the batch's name "
                    "(right-click its tab, then Rename) and upload again. The next download "
                    "carries a fresh empty New sheet.")
            continue
        why = sheet_name_problem(name)
        if why:
            errors.append(f"Sheet '{name}': {why}.")
            continue
        if name.lower() in names_seen:
            errors.append(f"Two sheets are named '{name}'.")
            continue
        names_seen.add(name.lower())
        errors.extend(sheet_errors)
        warnings.extend(sheet_warnings)
        sheets.append((name, rows))
    return type_key, made_at, sheets, errors, warnings


def _read_sheet(ws, lines, num_rinks, calendar):
    """Returns (rows, errors, warnings, used). used is True if any row holds
    anything at all."""
    name = ws.title
    errors, warnings, rows = [], [], []

    header = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
    col = {}
    for i, h in enumerate(header):
        if _blank(h):
            continue
        n = _whole(h)
        key = n if n is not None else str(h).strip().lower()
        col.setdefault(key, i)
    wanted = _headers(lines, num_rinks, calendar)
    missing = [str(w) for w in wanted
               if (w if isinstance(w, int) else w.lower()) not in col]
    # Workbooks downloaded before 1 Nov 2026 evening carry a No of Rinks
    # formula column. It is not read.
    skip_cols = {col.get(H_NUM_RINKS.lower())}
    # A row with nothing but On calendar filled in (the column filled down
    # past the bookings) is an empty row.
    if calendar:
        skip_cols.add(col.get(H_ON_CAL.lower()))

    used = False
    blank_run = 0
    for r, values in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        cells = [v for i, v in enumerate(values) if i not in skip_cols]
        if all(_blank(v) for v in cells):
            blank_run += 1
            if blank_run >= 1000:
                break
            continue
        blank_run = 0
        used = True
        if missing:
            continue

        def get(key):
            i = col[key if isinstance(key, int) else key.lower()]
            return values[i] if i < len(values) else None

        where = f"Sheet '{name}', row {r}"

        d = _as_date(get(H_DATE))
        if d is None:
            shown = _as_text(get(H_DATE))
            errors.append(f"{where}: the date '{shown}' is not a date." if shown
                          else f"{where}: the row has no date.")
            continue
        where = f"Sheet '{name}', row {r} ({d:%a %d/%m/%y})"

        session = _whole(get(H_SESSION))
        if session is None or session < 1:
            errors.append(f"{where}: First Session must be a session number, 1 or more.")
            continue

        raw_n = get(H_NUM_SESSIONS)
        num_sessions = 1 if _blank(raw_n) else _whole(raw_n)
        if num_sessions is None or num_sessions < 1:
            errors.append(f"{where}: No of Sessions must be a whole number, 1 or more.")
            continue

        rinks, bad = [], []
        for rn in range(1, num_rinks + 1):
            v = get(rn)
            if _blank(v):
                continue
            if _whole(v) == 1:
                rinks.append(rn)
            else:
                bad.append(f"rink {rn} holds '{_as_text(v)}'")
        if bad:
            errors.append(f"{where}: {', '.join(bad)}. Put 1 in a rink's column to book it, "
                          "or leave it empty.")
            continue
        if not rinks:
            errors.append(f"{where}: no rink has a 1 in its column.")
            continue

        text = {1: None, 2: None, 3: None}
        for n in lines:
            v = _as_text(get(TEXT_HEADERS[n]))
            if v and len(v) > _MAX_LINE_LEN:
                warnings.append(f"{where}: {TEXT_HEADERS[n]} is longer than {_MAX_LINE_LEN} "
                                "characters and has been cut short.")
                v = v[:_MAX_LINE_LEN]
            text[n] = v

        on_cal, cal_time = False, None
        if calendar:
            cal_time, bad_time = parse_time(get(H_START))
            if bad_time:
                errors.append(f"{where}: the Start Time '{_as_text(get(H_START))}' is not a "
                              "time. Type it as 10:00 or 18:15, or leave it empty.")
                continue
            raw_cal = _as_text(get(H_ON_CAL))
            if raw_cal is not None and raw_cal.lower() not in _YES | _NO:
                errors.append(f"{where}: On calendar holds '{raw_cal}'. Put Yes, No, "
                              "or leave it empty for No.")
                continue
            on_cal = raw_cal is not None and raw_cal.lower() in _YES

        for rn in rinks:
            rows.append({
                "date":         d.isoformat(),
                "session":      session,
                "num_sessions": num_sessions,
                "rink_number":  rn,
                "line1":        text[1],
                "line2":        text[2],
                "line3":        text[3],
                "on_calendar":  on_cal,
                "calendar_time": cal_time,
                "where":        where,
            })

    if missing and used:
        errors.append(f"Sheet '{name}': the heading row has no column "
                      f"{', '.join(missing)}. Copy the headings from another sheet.")
    return rows, errors, warnings, used


# ---------------------------------------------------------------------------
# Upload — checking and diffing
# ---------------------------------------------------------------------------

def _resolve_sessions(rows, type_key, lf_allowed):
    """Turn each row's session number into the session's start time.

    Returns (rows, errors, late_finish_notes). A row running exactly one session
    past the end of the day is a late finish (except Closed); further is an error.
    """
    from app.main.routes import _format_session_time

    sc_cache, errors, out, late = {}, [], [], {}
    for row in rows:
        d = date_type.fromisoformat(row["date"])
        times = _get_session_times(d, sc_cache)
        idx, n = row["session"], row["num_sessions"]
        if not times:
            errors.append(f"{row['where']}: the system has no session times for this date.")
            continue
        if idx > len(times):
            errors.append(f"{row['where']}: First Session is {idx}, and this day has "
                          f"{len(times)} sessions.")
            continue
        last_idx = idx + n - 1
        is_late = (last_idx == len(times) + 1 and n > 1
                   and type_key != "closed" and lf_allowed)
        if last_idx > len(times) and not is_late:
            errors.append(f"{row['where']}: {n} sessions from session {idx} run past the "
                          f"last session of the day ({len(times)}).")
            continue
        row = {**row, "session": times[idx - 1]}
        if is_late:
            late[(row["date"], row["session"])] = late.get((row["date"], row["session"]), 0) + 1
        out.append(row)

    notes = []
    for (iso, st), count in sorted(late.items()):
        when = f"{date_type.fromisoformat(iso):%-d %b %Y} {_format_session_time(st)}"
        notes.append(f"{when} ({count} rink{'s' if count != 1 else ''}): late finish — "
                     "the chief steward is emailed about new ones.")
    return out, errors, notes


def _overlaps(rows_by_sheet):
    """Errors for two rows of the workbook on the same rink at the same time,
    counting every session a multi-session row covers."""
    sc_cache, taken, errors = {}, {}, []
    for _name, rows in rows_by_sheet:
        for row in rows:
            d = date_type.fromisoformat(row["date"])
            for st in [row["session"]] + _continuation_times(d, row["session"],
                                                             row["num_sessions"], sc_cache):
                key = (row["date"], st, row["rink_number"])
                if key in taken:
                    errors.append(f"{row['where']}: rink {row['rink_number']} is also booked by "
                                  f"{taken[key]}, at the same time.")
                else:
                    taken[key] = row["where"]
    return errors


def _batch_type_keys(batch):
    from app.models import Slot
    return {k for (k,) in (Slot.query.with_entities(Slot.booking_type_key)
                           .filter(Slot.batch_id == batch.id,
                                   Slot.cancelled_at.is_(None))
                           .distinct().all())}


def _grid_changes(batch, made_at):
    """What was done on the grid to this batch's bookings after the workbook
    was made — the upload puts each one back as the workbook has it."""
    from app.models import BookingAudit, Slot
    from app.utils import to_local

    ids = [i for (i,) in Slot.query.with_entities(Slot.id)
           .filter(Slot.batch_id == batch.id, Slot.auto_allocated.is_(False)).all()]
    if not ids:
        return []
    names = {"move": "Moved", "cancel": "Cancelled", "reinstate": "Reinstated",
             "edit": "Edited", "book": "Booked"}
    rows = (BookingAudit.query
            .filter(BookingAudit.slot_id.in_(ids),
                    BookingAudit.action.in_(list(names)),
                    BookingAudit.timestamp > made_at)
            .order_by(BookingAudit.timestamp).all())
    return [f"{to_local(a.timestamp):%a %d %b %H:%M} — {names[a.action]}: {a.detail or ''}"
            for a in rows]


def prepare_upload(file_bytes, cfg, today):
    """Read, check and diff an uploaded workbook. Nothing is written.

    Returns (payload, errors). errors refuse the whole upload; payload is None
    then. The payload is what the review screen shows and confirm applies:
        {kind, booking_type_key, workbook_title, has_calendar, made_at,
         batches: [{batch_id_str, is_new_batch, existing_batch_db_id, deleted,
                    diff, anomalies, late_finish_notes, pool_events,
                    grid_changes}],
         unchanged: [sheet names]}
    Deleted sheets come first in batches: confirm applies them first, so a
    renamed sheet's rows can take the rinks the old name held.
    """
    from app.models import Batch, Rink, Slot
    from app.utils import to_local
    from app.staff.batch_upload import (build_diff, check_conflicts, diff_is_empty,
                                        summarize_pool_events, batch_may_reallocate)

    type_key, made_at, sheets, errors, warnings = read_workbook(file_bytes, cfg)
    bt_cfg = cfg["BOOKING_TYPES"][type_key]
    title  = WORKBOOK_TITLES[type_key]

    # An older workbook than the last upload of this type would undo that upload.
    from sqlalchemy import func
    from app.models import db
    last_upload = (db.session.query(func.max(Batch.uploaded_at))
                   .join(Slot, Slot.batch_id == Batch.id)
                   .filter(Slot.booking_type_key == type_key).scalar())
    if last_upload is not None and last_upload > made_at:
        return None, [
            f"This {title} workbook was downloaded {to_local(made_at):%d %b %Y at %H:%M}, "
            f"before the last {title} upload ({to_local(last_upload):%d %b %Y at %H:%M}). "
            "Download a fresh workbook and make the changes in that."]

    # A sheet must not take the name of a batch of another type.
    batches_by_name = {b.batch_id.lower(): b for b in Batch.query.all()}
    for name, _rows in sheets:
        b = batches_by_name.get(name.lower())
        if b is None:
            continue
        if b.batch_id != name:
            errors.append(f"Sheet '{name}': a batch is already called '{b.batch_id}'. "
                          "Use that spelling, or another name.")
            continue
        others = _batch_type_keys(b) - {type_key}
        if others:
            shown = ", ".join(sorted(cfg["BOOKING_TYPES"][k]["display_name"] for k in others))
            errors.append(f"Sheet '{name}': a {shown} batch already has this name. "
                          "Give the sheet another name.")

    # Rows the type cannot have.
    lf_allowed = cfg["SETTINGS"].get("late_finish", {}).get("late_finish_allowed", True)
    resolved = []
    for name, rows in sheets:
        if type_key in ("match", "other"):
            blank = [r for r in rows if not (r["line1"] or r["line2"] or r["line3"])]
            seen = set()
            for r in blank:
                if r["where"] not in seen:
                    errors.append(f"{r['where']}: the card text is empty.")
                    seen.add(r["where"])
            rows = [r for r in rows if r not in blank]
        rows, errs, notes = _resolve_sessions(rows, type_key, lf_allowed)
        errors.extend(errs)
        past = sorted({r["where"] for r in rows if date_type.fromisoformat(r["date"]) < today})
        sheet_warnings = [w for w in warnings if w.startswith(f"Sheet '{name}',")]
        sheet_warnings += [f"{w}: the date has passed, so the row is left as it was."
                           for w in past]
        resolved.append((name, rows, notes, sheet_warnings))

    errors.extend(_overlaps([(n, r) for n, r, _x, _y in resolved]))
    if errors:
        # A row on several rinks or sessions repeats the same message.
        return None, list(dict.fromkeys(errors))

    rinks_by_number = {r.number: r for r in Rink.query.filter_by(active=True).all()}
    may_realloc = batch_may_reallocate(bt_cfg)
    is_pool     = bool(bt_cfg.get("pool_booking"))

    def _existing_slots(batch):
        if batch is None:
            return []
        return Slot.query.filter(
            Slot.batch_id == batch.id,
            Slot.cancelled_at.is_(None),
            Slot.is_double_continuation.is_(False),
            Slot.auto_allocated.is_(False),
        ).all()

    # Deleted sheets: batches of this type with bookings from today on that the
    # workbook no longer has a sheet for.
    sheet_names = {n.lower() for n, *_ in resolved}
    deleted = []
    future_ids = {bid for (bid,) in Slot.query.with_entities(Slot.batch_id)
                  .filter(Slot.batch_id.isnot(None),
                          Slot.booking_type_key == type_key,
                          Slot.cancelled_at.is_(None),
                          Slot.auto_allocated.is_(False),
                          Slot.date >= today).distinct().all()}
    for b in Batch.query.filter(Batch.id.in_(future_ids)).order_by(Batch.batch_id).all():
        if b.batch_id.lower() not in sheet_names:
            deleted.append(b)

    entries, unchanged = [], []
    deleted_removed_ids = []

    for b in deleted:
        diff = build_diff([], _existing_slots(b), today=today, booking_type_key=type_key)
        deleted_removed_ids += [e["slot_id"] for e in diff["removed_slots"]]
        entries.append((b, b.batch_id, True, diff, [], []))

    for name, rows, notes, sheet_warnings in resolved:
        b = batches_by_name.get(name.lower())
        diff = build_diff(rows, _existing_slots(b), today=today, booking_type_key=type_key)
        if diff_is_empty(diff):
            unchanged.append(name)
            continue
        entries.append((b, name, False, diff, sheet_warnings, notes))

    batches = []
    for b, name, is_deleted, diff, sheet_warnings, notes in entries:
        # Changes made before the download are in the workbook already, so the
        # "modified since upload" marks would mislead. The grid changes that
        # matter are the ones made since the download.
        diff["admin_modified_ids"] = []
        for e in diff["removed_slots"]:
            e["admin_modified"] = False
        for row in diff["new_slots"]:
            row.pop("where", None)
        check_conflicts(diff, rinks_by_number,
                        batch_db_id=b.id if b else None,
                        is_pool=is_pool, may_reallocate=may_realloc,
                        extra_removed_ids=() if is_deleted else deleted_removed_ids)
        batches.append({
            "batch_id_str":         name,
            "is_new_batch":         b is None,
            "existing_batch_db_id": b.id if b else None,
            "deleted":              is_deleted,
            "diff":                 diff,
            "anomalies":            sheet_warnings,
            "late_finish_notes":    notes,
            "pool_events":          summarize_pool_events(diff, b.id if b else None, bt_cfg),
            "grid_changes":         _grid_changes(b, made_at) if b else [],
        })

    return {
        "kind":             "workbook",
        "booking_type_key": type_key,
        "workbook_title":   title,
        "has_calendar":     type_key in CALENDAR_TYPES,
        "made_at":          made_at.strftime(MADE_AT_FORMAT),
        "made_at_local":    f"{to_local(made_at):%d %b %Y at %H:%M}",
        "batches":          batches,
        "unchanged":        unchanged,
    }, []
