# app/staff/member_sync.py — membership CSV parsing and diff engine.
#
# This module is intentionally free of Flask and SQLAlchemy imports so that
# it can be tested independently. The route layer passes in the data it needs.
#
# Membership category classification
# -----------------------------------
# CAN_BOOK     : FULL, JUNIOR, LIFE
# CANNOT_BOOK  : FULL ON HOLD, PENDING, SOCIAL, STAFF, and blank (blank is always present
#                in the export — it is a known artefact of the membership software,
#                not an anomaly)
# DEACTIVATED  : CANCELLED, DECEASED
#
# The three lists live in club_settings.toml and every category the export can
# carry belongs in one of them. A category in none of the three is 'unknown', and
# the route refuses the whole file on it — see classify().
#
# Cannot-book rows are silently skipped and do not appear in the change report.
# If an active DB member appears in the CSV as cannot_book (e.g. FULL ON HOLD),
# they are deactivated so that booking access matches their membership status.
#
# CSV parsing uses column positions (1-based integers from club_settings.toml),
# not column headings. skip_rows controls how many top rows are discarded; the
# last of them is the heading row, and the heading at each configured position
# must be the one club_settings.toml expects or the file is refused.
#
# Reportable movements
# ---------------------
# Any transition between the CAN_BOOK group and any other classification
# (cannot-book or deactivated), in either direction. Movements within the
# can-book group or within the cannot-book group are not reported.

import csv
import io
import os
import re
from datetime import datetime

# A move to one of these categories sends the member no email. PENDING is an
# applicant not yet approved: one put through as FULL by mistake is corrected
# back to PENDING, and has not lost a membership. Bookings they hold are still
# cancelled, and the other players on them are still told.
NO_EMAIL_CATEGORIES = {"PENDING"}

# ---------------------------------------------------------------------------
# Category classification
# ---------------------------------------------------------------------------

def classify(category, cfg):
    """Return 'can_book', 'deactivated', 'cannot_book', or 'unknown'.

    Every category the membership software emits belongs in exactly one of the
    three lists in club_settings.toml. A value in none of them returns 'unknown'
    rather than falling back to 'cannot_book': what the club means by a new
    category is not something this function can work out, and the two possible
    meanings lead opposite ways — one leaves the member booking, the other
    cancels their bookings and scrubs their account.

    cfg — the MEMBER_SYNC config dict (from current_app.config["MEMBER_SYNC"]).
    """
    cat = category.strip().upper()
    if cat in cfg["can_book"]:
        return "can_book"
    if cat in cfg["deactivated"]:
        return "deactivated"
    if cat in cfg["known_cannot_book"]:
        return "cannot_book"
    return "unknown"


# ---------------------------------------------------------------------------
# CSV parsing
# ---------------------------------------------------------------------------

def _col(row, cfg_key, cfg):
    """Return the value at the 1-based column position named by cfg_key, or ''."""
    idx = cfg[cfg_key] - 1  # convert 1-based to 0-based
    return row[idx].strip() if idx < len(row) else ""


_COLUMN_KEYS = (
    "column_person_id", "column_forename", "column_surname",
    "column_email", "column_member_number", "column_membership_category",
)


class HeadingMismatch(Exception):
    """The file's heading row does not carry the expected heading at one or more
    of the configured column positions.

    mismatches — list of (position, expected, found) in config order; found is
    '' where the heading row is shorter than the position.
    """
    def __init__(self, mismatches):
        super().__init__("membership file headings are not where expected")
        self.mismatches = mismatches


def _heading_mismatches(heading_row, cfg):
    """Compare the heading row against the heading_* settings.

    The data rows are read by position alone, so an export whose columns arrive
    in another order parses without complaint into the wrong fields. The
    heading row is the one place the file says what each column is.
    """
    mismatches = []
    for key in _COLUMN_KEYS:
        expected = cfg[key.replace("column_", "heading_", 1)]
        found = _col(heading_row, key, cfg)
        if found.casefold() != expected.strip().casefold():
            mismatches.append((cfg[key], expected, found))
    return mismatches


def parse_csv(file_bytes, cfg):
    """Parse a membership CSV export.

    Raises HeadingMismatch, before reading any data row, when the heading row
    (the last of the skip_rows skipped rows) differs from the heading_* settings
    at any configured column position. Not checked when skip_rows is 0.

    Accepts bytes (from request.files read).
    cfg — the MEMBER_SYNC config dict (from current_app.config["MEMBER_SYNC"]).
    Returns a tuple:
        (csv_rows, anomalies, cannot_book_pids, unknown_categories)

    csv_rows — list of dicts, one per importable row (can_book and deactivated):
        {
            'person_id':      str,
            'name':           str,   # "Forename Surname"
            'email':          str or None,
            'card_number':    str or None,
            'category':       str,   # original category string
            'classification': str,   # 'can_book' or 'deactivated'
        }

    anomalies — list of str describing rows that could not be parsed or
    contained unexpected values.

    cannot_book_pids — dict of person_id to category (stripped, uppercased) for
    known cannot_book rows (e.g. FULL ON HOLD). Used by build_diff to give
    accurate deactivation notes when an active member has transitioned to a
    cannot_book category, and to send no email on a move to PENDING.

    unknown_categories — dict of category string (stripped and uppercased, the
    form club_settings.toml must carry) to the list of file row numbers carrying
    it, in first-seen order.
    Non-empty means the route refuses the file: see _unknown_category_message in
    app/staff/routes.py. The rows are left out of csv_rows, so a caller that
    ignored this would be diffing the file with those members missing from it.
    """
    text = file_bytes.decode("utf-8-sig")  # strip BOM if present
    reader = csv.reader(io.StringIO(text))

    skip = cfg["skip_rows"]

    csv_rows           = []
    anomalies          = []
    cannot_book_pids   = {}
    unknown_categories = {}

    for i, row in enumerate(reader, start=1):
        if i <= skip:
            if i == skip:
                mismatches = _heading_mismatches(row, cfg)
                if mismatches:
                    raise HeadingMismatch(mismatches)
            continue

        data_row_num = i  # actual file row number

        category = _col(row, "column_membership_category", cfg)
        classification = classify(category, cfg)

        # A category in none of the three lists: collected by value so the route
        # can name every one of them at once, and the admin adds them to
        # club_settings.toml in a single edit rather than a list at a time.
        if classification == "unknown":
            # Keyed uppercase, the form classify() matches and the form
            # club_settings.toml has to carry, so 'Associate' and 'ASSOCIATE' are
            # one value needing one list entry rather than two of each. The
            # anomaly line below keeps the spelling as written, which is what
            # finding it in the file needs.
            unknown_categories.setdefault(category.strip().upper(), []).append(data_row_num)
            anomalies.append(
                f"Row {data_row_num}: membership category '{category}' is in none of "
                f"can_book, deactivated or known_cannot_book in club_settings.toml."
            )
            continue

        # Cannot-book rows are skipped: they hold no bookable membership and so
        # have nothing to sync. The person_id is tracked so that build_diff can
        # give an accurate deactivation note if this member was previously active.
        if classification == "cannot_book":
            pid = _col(row, "column_person_id", cfg)
            if pid:
                cannot_book_pids[pid] = category.strip().upper()
            continue

        person_id = _col(row, "column_person_id", cfg)
        if not person_id:
            anomalies.append(f"Row {data_row_num}: blank Person ID — row skipped.")
            continue

        forename = _col(row, "column_forename", cfg).split()[0] if _col(row, "column_forename", cfg) else ""
        surname  = _col(row, "column_surname", cfg)
        name = f"{forename} {surname}".strip()
        if not name:
            anomalies.append(
                f"Row {data_row_num} (Person ID {person_id}): blank name — row skipped."
            )
            continue

        # Normalise email to lowercase: all login/activation/reset lookups
        # lowercase the typed input before an exact (case-sensitive on SQLite)
        # match, so a stored mixed-case address can never be logged into or
        # activated. Lowercasing here also stops a case-only difference being
        # flagged as an email change on every subsequent sync.
        email       = (_col(row, "column_email", cfg) or "").strip().lower() or None
        card_number = _col(row, "column_member_number", cfg) or None

        csv_rows.append({
            "person_id":      person_id,
            "name":           name,
            "email":          email,
            "card_number":    card_number,
            "category":       category.strip(),
            "classification": classification,
        })

    return csv_rows, anomalies, cannot_book_pids, unknown_categories


# ---------------------------------------------------------------------------
# Diff engine
# ---------------------------------------------------------------------------

def build_diff(csv_rows, existing_members, cannot_book_pids=None):
    """Compare incoming CSV rows against current members table.

    existing_members  — list of Member ORM objects (active and inactive).
    cannot_book_pids  — dict of person_id to category from known cannot_book rows
                        (returned by parse_csv). Used to give accurate deactivation
                        notes for members whose category has moved to cannot_book.

    Returns a dict:
        {
            'new_members':   [...],  # can_book rows not in DB
            'reactivations': [...],  # deactivated in DB, now can_book in CSV
            'name_changes':  [...],
            'email_changes': [...],
            'card_changes':  [...],
            'deactivations': [...],  # active in DB, now deactivated/cannot_book in CSV
            'absent':        [...],  # active in DB but absent from CSV — suspected truncation
            'warnings':      [...],  # can_book member with no card number
            'no_change':     int,    # count of records with nothing to report
        }

    Deactivations carry a 'reason' of 'cancelled', 'deceased', or 'cannot_book',
    and 'email_member': False for a move to a category in NO_EMAIL_CATEGORIES.
    Members absent from the CSV entirely go in 'absent' rather than 'deactivations':
    an active member vanishing from the export usually means a truncated file, so
    the route layer warns, and blocks the commit when more than
    [member_sync] max_absent_members are absent alongside other changes.
    """
    existing = {m.person_id: m for m in existing_members}

    incoming_can_book = {
        r["person_id"]: r for r in csv_rows if r["classification"] == "can_book"
    }
    incoming_deactivated = {
        r["person_id"]: r for r in csv_rows if r["classification"] == "deactivated"
    }

    result = {
        "new_members":   [],
        "reactivations": [],
        "name_changes":  [],
        "email_changes": [],
        "card_changes":  [],
        "deactivations": [],
        "absent":        [],
        "warnings":      [],
        "no_change":     0,
    }

    # One card number on two bookable members: the kiosk identifies a member
    # by the number alone and takes whichever comes first.
    by_card = {}
    for pid, row in incoming_can_book.items():
        if row["card_number"]:
            by_card.setdefault(row["card_number"], []).append((pid, row["name"]))
    for card, holders in by_card.items():
        if len(holders) > 1:
            for pid, name in holders:
                others = ", ".join(f"{n} ({p})" for p, n in holders if p != pid)
                result["warnings"].append({
                    "person_id": pid,
                    "name":      name,
                    "issue":     f"Card number {card} is also given to {others}. "
                                 "At the kiosk the number identifies only one of them.",
                    "label":     "Warning - shared card number",
                })

    # --- Pass 1: process every incoming can_book row ---
    for pid, row in incoming_can_book.items():
        if not row["card_number"]:
            result["warnings"].append({
                "person_id": pid,
                "name":      row["name"],
                "issue":     "No card number — member cannot use the kiosk until a card is assigned.",
            })

        if pid not in existing:
            result["new_members"].append(row)
            continue

        member = existing[pid]

        if not member.active:
            result["reactivations"].append({
                "person_id":       pid,
                "name":            row["name"],
                "email":           row["email"],
                "card_number":     row["card_number"],
                "previous_reason": member.deactivation_reason,
            })
            continue

        changed = False

        if member.name != row["name"]:
            result["name_changes"].append({
                "person_id": pid,
                "old_name":  member.name,
                "new_name":  row["name"],
            })
            changed = True

        # Blank is stored two ways: an absent card number is "" in the members
        # table, which does not allow NULL, and None in a parsed row. Compared as
        # they stand, every member with no card number came up as a card change
        # from (none) to (none) on every sync.
        if (member.email or "") != (row["email"] or ""):
            result["email_changes"].append({
                "person_id": pid,
                "name":      row["name"],
                "old_email": member.email,
                "new_email": row["email"],
            })
            changed = True

        if (member.card_number or "") != (row["card_number"] or ""):
            result["card_changes"].append({
                "person_id": pid,
                "name":      row["name"],
                "old_card":  member.card_number,
                "new_card":  row["card_number"],
            })
            changed = True

        if not changed:
            result["no_change"] += 1

    # --- Pass 2: find active DB members absent or deactivated in CSV ---
    for pid, member in existing.items():
        if not member.active:
            continue

        if pid in incoming_can_book:
            continue

        if pid in incoming_deactivated:
            row = incoming_deactivated[pid]
            reason = "deceased" if row["category"].upper() == "DECEASED" else "cancelled"
            result["deactivations"].append({
                "person_id":   pid,
                "name":        member.name,
                "card_number": member.card_number,
                "reason":      reason,
                "note":        "Category change — membership " + reason + ".",
            })
        elif cannot_book_pids and pid in cannot_book_pids:
            result["deactivations"].append({
                "person_id":    pid,
                "name":         member.name,
                "card_number":  member.card_number,
                "reason":       "cannot_book",
                "category":     cannot_book_pids[pid],
                "email_member": cannot_book_pids[pid] not in NO_EMAIL_CATEGORIES,
                "note":         "Category change — membership no longer permits booking.",
            })
        else:
            # Active member not present anywhere in the CSV. Treated separately as
            # a possible truncated export; the route blocks the commit when there
            # are more than max_absent_members of them alongside other changes.
            result["absent"].append({
                "person_id":   pid,
                "name":        member.name,
                "card_number": member.card_number,
                "reason":      "cancelled",
                "note":        "Not present in CSV export — possible truncated file.",
            })

    return result


def diff_is_empty(diff):
    """Return True if the diff contains nothing requiring admin action."""
    actionable = (
        "new_members", "reactivations", "name_changes",
        "email_changes", "card_changes", "deactivations", "absent", "warnings",
    )
    return all(len(diff.get(k, [])) == 0 for k in actionable)


# ---------------------------------------------------------------------------
# The change report as rows
# ---------------------------------------------------------------------------

CHANGE_REPORT_HEADINGS = [
    "Change", "Person ID", "Name", "Card number", "Email",
    "Old value", "New value", "Detail",
]


def change_report_rows(diff, anomalies, steward_warnings, emails, reason_label):
    """The change report the review page shows, as rows for a spreadsheet.

    One row per change, in the order the page lists them, under
    CHANGE_REPORT_HEADINGS. A member losing bookings gets a further row for each
    booking. The Email column is filled on every row that names a member, which
    the page does not do: it is there so the rows can be sorted, filtered and
    mailed from.

    emails        — person_id to email address, for the rows whose diff entry
                    carries none (the caller builds it from the members table
                    and the uploaded file).
    reason_label  — turns a deactivation reason into the words the page uses.
    """
    def row(change, pid="", name="", card="", email=None, old="", new="", detail=""):
        if email is None:
            email = emails.get(pid, "") if pid else ""
        return [change, pid, name, card or "", email or "", old or "", new or "", detail]

    rows = []

    for msg in anomalies:
        rows.append(row("Anomaly", detail=msg))

    for w in diff["warnings"]:
        rows.append(row(w.get("label", "Warning - no card number"), w["person_id"], w["name"],
                        detail=w["issue"]))

    for r in diff["new_members"]:
        rows.append(row("New member", r["person_id"], r["name"], r["card_number"],
                        email=r["email"]))

    for r in diff["reactivations"]:
        rows.append(row("Reactivation", r["person_id"], r["name"], r["card_number"],
                        email=r["email"],
                        detail=f"Previously {r['previous_reason']}"))

    for c in diff["name_changes"]:
        rows.append(row("Name change", c["person_id"], c["new_name"],
                        old=c["old_name"], new=c["new_name"]))

    for c in diff["email_changes"]:
        rows.append(row("Email address change", c["person_id"], c["name"],
                        email=c["new_email"],
                        old=c["old_email"], new=c["new_email"]))

    for c in diff["card_changes"]:
        rows.append(row("Card number change", c["person_id"], c["name"], c["new_card"],
                        old=c["old_card"], new=c["new_card"]))

    for sw in steward_warnings:
        rows.append(row("Steward account affected", name=sw["name"],
                        detail="Active steward account will be deactivated"))

    for change, entries in (("Deactivation", diff["deactivations"]),
                            ("Absent from file", diff["absent"])):
        for d in entries:
            slots = d.get("slots", [])
            count = f"{len(slots)} future booking{'s' if len(slots) != 1 else ''}"
            detail = count if change != "Deactivation" else f"{reason_label(d['reason'])} - {count}"
            rows.append(row(change, d["person_id"], d["name"], d["card_number"],
                            detail=detail))
            for s in slots:
                parts = [s["slot_line"], s["booking_line"], s["status_line"]]
                if s["role"] == "booker":
                    parts.append("SLOT CANCELLED")
                rows.append(row("Booking affected", d["person_id"], d["name"],
                                d["card_number"], detail=" | ".join(parts)))

    n = diff["no_change"]
    rows.append(row("Unchanged", detail=f"{n} member record{'s' if n != 1 else ''} unchanged"))
    return rows


# ---------------------------------------------------------------------------
# Commit
# ---------------------------------------------------------------------------

def apply_diff(diff, csv_rows, existing_members, db):
    """Apply the non-destructive parts of a confirmed diff to the database.

    Handles new members, reactivations, and name/email/card changes only.
    Deactivations (and absent-member removals) are handled separately by
    app.staff.member_deactivation.deactivate_member, which also cancels bookings,
    withdraws participation, scrubs personal data, and queues notifications.

    db — the SQLAlchemy db instance.
    Does not commit — caller must call db.session.commit().

    Returns the names of members whose kiosk PIN was removed because it equalled
    their new card number (see the card_changes loop).
    """
    from app.models import Member

    pins_removed = []

    existing = {m.person_id: m for m in existing_members}
    incoming_by_pid = {r["person_id"]: r for r in csv_rows}

    for row in diff["new_members"]:
        m = Member(
            person_id=row["person_id"],
            name=row["name"],
            email=row["email"],
            card_number=row["card_number"] or "",
            active=True,
        )
        db.session.add(m)

    for entry in diff["reactivations"]:
        m = existing[entry["person_id"]]
        row = incoming_by_pid[entry["person_id"]]
        m.active = True
        m.deactivation_reason = None
        m.name = row["name"]
        m.email = row["email"]
        m.card_number = row["card_number"] or ""

    for entry in diff["name_changes"]:
        existing[entry["person_id"]].name = entry["new_name"]

    for entry in diff["email_changes"]:
        existing[entry["person_id"]].email = entry["new_email"]

    for entry in diff["card_changes"]:
        m = existing[entry["person_id"]]
        m.card_number = entry["new_card"] or ""
        # The password is untouched: its hash does not involve the card number,
        # so a new card needs no new password. Until Oct 2026 this set
        # password_reset_required and the next login was diverted to a forced
        # reset; the column stays, unused, to avoid a migration.
        #
        # One rule does involve the card number: a kiosk PIN may not equal it
        # (_validate_pin). A PIN that happens to equal the NEW number is removed,
        # which leaves the member where one with no PIN is, and is reported.
        if m.card_number and m.kiosk_pin_hash and m.check_kiosk_pin(m.card_number):
            m.kiosk_pin_hash = None
            pins_removed.append(m.name)

    return pins_removed


# ---------------------------------------------------------------------------
# File date check ([member_sync] file_name_date_format)
# ---------------------------------------------------------------------------
# Palmerston's membership software names every export with the day it was
# downloaded, e.g. Full_Data_31-10-2026.csv. With file_name_date_format set,
# a file is accepted only when that date is no later than today, no more than
# file_max_age_days old, and no earlier than the date of the last file applied.
# A file with the same date as the last one applied is accepted only when it
# was downloaded after it. Blank format = no check, for a club whose software
# names its files some other way.

# A browser saving a second copy under the same name adds " (1)", " (2)"...
_COPY_SUFFIX = re.compile(r"\s*\(\d+\)$")


def file_date_from_name(filename, fmt):
    """The date in a membership file's name, or None when the name does not
    match fmt (a strptime format for the name without its extension)."""
    if not filename or not fmt:
        return None
    stem = _COPY_SUFFIX.sub("", os.path.splitext(filename)[0].strip())
    try:
        return datetime.strptime(stem, fmt).date()
    except ValueError:
        return None


def check_file_date(filename, file_modified, last_filename, last_reference,
                    today, cfg):
    """Return the refusal message for a membership file, or None to accept it.

    filename       — the uploaded file's name.
    file_modified  — when the file was downloaded (its last-modified time, naive
                     UTC), or None when the browser did not send it.
    last_filename  — the name of the last file applied, or None.
    last_reference — the last file's download time, or when it was applied if
                     that was not recorded (naive UTC); None with no last file.
    today          — the club's local date.
    cfg            — the [member_sync] settings.
    """
    fmt = cfg.get("file_name_date_format", "")
    if not fmt:
        return None

    example = today.strftime(fmt) + ".csv"
    again = ("Download the file from the membership database again and upload "
             "that, without renaming it.")

    file_date = file_date_from_name(filename, fmt)
    if file_date is None:
        return (f"Nothing was changed. The name of this file does not carry the "
                f"date it was downloaded, in the form {example}. {again}")

    shown = file_date.strftime("%-d %b %Y")
    if file_date > today:
        return (f"Nothing was changed. The name of this file is dated {shown}, "
                f"which is after today. {again}")

    max_age = cfg.get("file_max_age_days", 3)
    if (today - file_date).days > max_age:
        return (f"Nothing was changed. This file was downloaded on {shown}. A "
                f"membership file is accepted up to {max_age} days after it was "
                f"downloaded. {again}")

    last_date = file_date_from_name(last_filename, fmt)
    if last_date is None:
        return None

    if file_date < last_date:
        return (f"Nothing was changed. This file was downloaded on {shown}, "
                f"before the file last applied ({last_filename}). {again}")

    if file_date == last_date:
        if file_modified is None or last_reference is None \
                or file_modified <= last_reference:
            return (f"Nothing was changed. This file has the same date as the "
                    f"file last applied ({last_filename}) and was not downloaded "
                    f"after it. {again}")

    return None
