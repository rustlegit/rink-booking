# app/tasks.py — background tasks that run periodically in a daemon thread.
#
# Launched once at app startup via start_background_tasks(app).
# Each task sleeps between runs; all tasks are idempotent.
# Errors are logged and swallowed so a failing task never crashes the app.

import os
import shutil
import subprocess
import threading
import time
import traceback
from datetime import datetime, timezone, timedelta, time as dt_time
from pathlib import Path


def start_background_tasks(app):
    """Start the in-process daily-task thread.

    DEVELOPMENT ONLY — create_app() calls this only when config/dev.toml is
    present. In production the daily jobs are driven by run_daily_tasks.py as a
    scheduled task instead, because the web app runs under multiple workers and
    each would otherwise fire the jobs, duplicating participant emails. A single
    scheduled task also gives reliable once-a-day timing (a worker thread's
    sleep timer resets whenever the worker is recycled).
    """
    t = threading.Thread(target=_task_loop, args=(app,), daemon=True)
    t.start()


def _task_loop(app):
    """Dev loop: run the daily jobs once per day in-process."""
    while True:
        run_daily_tasks(app)
        time.sleep(86400)


def run_daily_tasks(app):
    """Run all daily background jobs once. Idempotent — safe to call repeatedly.

    Shared by the development in-process loop and the production scheduled task
    (run_daily_tasks.py). Each job is guarded separately, so one failing job
    neither aborts the others nor crashes the caller; the failures are collected
    and emailed to the admin in a single message at the end.
    """
    from app.backup import run_backup_health_check
    from app.kiosk_audit import run_kiosk_access_check

    # Guarded one at a time rather than as a block. These jobs cancel members'
    # bookings and email them about it, so "the first failure silently cancels
    # the rest of the run" is not an acceptable way to lose provisional expiry.
    # The two checks run last: they only read and report.
    jobs = [
        ("provisional expiry",         _run_provisional_expiry),
        ("PIN attempt pruning",        _prune_pin_attempts),
        ("past slot pruning",          _prune_past_slots),
        ("recovery trash pruning",     _prune_recovery_trash),
        ("held booking emails",        _send_held_booking_emails),
        ("log file pruning",           _prune_log_files),
        ("pending upload pruning",     _prune_pending_uploads),
        ("deactivation record pruning", _prune_deactivation_reports),
        ("backup health check",        run_backup_health_check),
        ("kiosk access check",         run_kiosk_access_check),
        ("recovery menu self-test",    _run_recovery_selftest),
    ]

    failures = []
    try:
        with app.app_context():
            app.logger.info("Background tasks: starting daily run")
            for label, job in jobs:
                try:
                    job(app)
                except Exception as e:
                    # A failed job's half-done changes are dropped here, not
                    # committed under the next job's name.
                    from app.models import db
                    db.session.rollback()
                    app.logger.error(f"Background task '{label}' FAILED: {e}")
                    failures.append((label, e, traceback.format_exc()))
            if failures:
                _send_task_failure_alert(app, failures)
            app.logger.info(
                f"Background tasks: daily run complete ({len(failures)} failed)"
                if failures else "Background tasks: daily run complete"
            )
    except Exception as e:
        # Only reached if the app context itself could not be entered, or the
        # alert path threw — nothing above this line is left to catch it.
        try:
            app.logger.error(f"Background task run aborted: {e}")
        except Exception:
            pass


def _run_recovery_selftest(app):
    """Check that the recovery menu still works, and that last night's backup opens.

    Run as a SEPARATE PROGRAM rather than imported, on the system Python rather
    than this virtualenv's, because that is how a deputy runs it: a fresh
    PythonAnywhere console with no virtualenv active, typing python3.12. An
    import here would test a path nobody uses and would pass while the real one
    was broken.

    recover.py selftest checks everything each menu choice depends on and then
    does a real test restore — it downloads the newest backup to a temporary
    folder, checks it opens and still holds the club, and deletes it. It is
    silent when all is well; anything it says goes out in this run's failure
    email, because a non-zero exit raises from here.

    It runs last in the daily list: it is the only job that talks to Backblaze
    twice and writes a file, and nothing else waits on its answer.
    """
    root = Path(__file__).resolve().parent.parent
    script = root / "recover.py"
    if not script.exists():
        raise RuntimeError(f"{script} is not there, so the recovery menu cannot be checked")

    # python3.12 specifically, and never a plain python3: the self-test checks
    # the interpreter version and fails below 3.12, so falling back to whatever
    # python3 happens to be would report a fault every night that is nothing but
    # this line choosing wrongly. Its home differs by account — /usr/local/bin on
    # the club's, /usr/bin elsewhere — so both are tried before the PATH, and
    # sys.executable is not used at all: that is this virtualenv's python, and
    # what is being tested is the command a deputy types in a fresh console.
    python = next((p for p in ("/usr/local/bin/python3.12", "/usr/bin/python3.12")
                   if os.path.exists(p)), None) or shutil.which("python3.12")
    if not python:
        raise RuntimeError(
            "python3.12 was not found, so the recovery menu cannot be checked — "
            "and 'python3.12 ~/rink-booking/recover.py' is what every document "
            "has a deputy type")

    done = subprocess.run([python, str(script), "selftest"], cwd=str(root),
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        output = ((done.stdout or "") + (done.stderr or "")).strip()
        raise RuntimeError(
            f"recover.py selftest exited {done.returncode} under {python}:\n{output}")
    app.logger.info("Recovery menu self-test passed")


def _send_task_failure_alert(app, failures):
    """Email the admin that one or more daily jobs threw. Never raises.

    Until this existed these failures went to the log alone, which nobody reads
    — and two of these jobs cancel bookings and notify members, so a silent
    failure means members keep slots the rules say they have lost.
    """
    try:
        from app.email import send_email, alert_recipient

        cfg   = app.config["APP_CONFIG"]
        admin = alert_recipient(cfg)
        club  = cfg.get("CLUB_NAME", "the booking system")
        short = cfg.get("CLUB_SHORT_NAME", "Rink Booking")
        when  = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        names  = ", ".join(label for label, _, _ in failures)
        # Only for the job it describes. It used to follow every failure,
        # so a failed recovery self-test was explained as bookings not expiring.
        booking_jobs = {"provisional expiry"}
        why = (
            "Why it matters: provisional expiry is what cancels bookings that\n"
            "have aged out and tells the members. While it is failing, those\n"
            "bookings simply stay in place.\n\n"
            if any(label in booking_jobs for label, _, _ in failures) else ""
        )
        detail = "\n\n".join(
            f"--- {label} ---\n{tb.strip()}" for label, _, tb in failures
        )
        send_email(
            admin,
            f"[{short}] Daily background task FAILED: {names}",
            f"The daily background run for {club} at {when} finished, but "
            f"{len(failures)} of its jobs failed:\n\n"
            + "\n".join(f"  - {label}: {err}" for label, err, _ in failures)
            + "\n\nThe other jobs in the run completed normally, and the next\n"
              "scheduled run will try these again.\n\n"
            + why
            + "Full detail:\n\n" + detail + "\n",
        )
    except Exception as e:
        try:
            app.logger.error(f"Daily task failure alert could not be sent: {e}")
        except Exception:
            pass


def _alert_orphan_provisionals(app, slots):
    """Tell the admin about provisional slots that belong to no group. Never raises.

    These are left in place rather than cancelled (see _run_provisional_expiry),
    so nothing else will draw attention to them and the rink stays held until
    somebody acts. Each one needs a person to decide: confirm it, cancel it, or
    find out which code path produced it.
    """
    try:
        from app.email import send_email, alert_recipient

        cfg   = app.config["APP_CONFIG"]
        admin = alert_recipient(cfg)
        club  = cfg.get("CLUB_NAME", "the booking system")
        short = cfg.get("CLUB_SHORT_NAME", "Rink Booking")
        listed = "\n".join(
            f"  - slot {s.id}: {s.date:%a %d %b %Y} {s.session_time}, "
            f"{s.member.name if s.member else 'no member'}"
            for s in slots
        )
        app.logger.warning(
            f"{len(slots)} provisional slot(s) with no group, within 2 days, left uncancelled: "
            + ", ".join(str(s.id) for s in slots)
        )
        send_email(
            admin,
            f"[{short}] Provisional booking(s) with no group need a decision",
            f"{len(slots)} provisional booking(s) at {club} are within two days of\n"
            "play but belong to no provisional group:\n\n"
            f"{listed}\n\n"
            "They have NOT been auto-cancelled. A booking with no group gets no\n"
            "confirmation reminder and no pre-cancel warning, so cancelling it\n"
            "would take it away from the member with nothing having warned them.\n"
            "It is left in place instead, which holds the rink until someone acts.\n\n"
            "What to do:\n"
            "  1. Decide each one with the member — confirm it or cancel it in the\n"
            "     slot management panel.\n"
            "  2. If these keep appearing, a code path is creating provisional\n"
            "     bookings without a group and should be found; the edit path was\n"
            "     doing so until it was fixed.\n",
        )
    except Exception as e:
        try:
            app.logger.error(f"Orphan provisional alert could not be sent: {e}")
        except Exception:
            pass


def _prune_pin_attempts(app):
    """Delete steward PIN, member kiosk PIN and activation/reset code attempt
    rows past their retention period.

    Only old rows go: recent ones are what the brute-force throttles count.
    """
    from app.models import db, PinAttempt, KioskPinAttempt, AuthCodeAttempt, LoginAttempt
    from app.utils import get_pin_attempt_retention_days

    cutoff = datetime.now(timezone.utc) - timedelta(days=get_pin_attempt_retention_days())
    deleted = PinAttempt.query.filter(PinAttempt.created_at < cutoff).delete(
        synchronize_session=False
    )
    deleted_kiosk = KioskPinAttempt.query.filter(KioskPinAttempt.created_at < cutoff).delete(
        synchronize_session=False
    )
    deleted_code = AuthCodeAttempt.query.filter(AuthCodeAttempt.created_at < cutoff).delete(
        synchronize_session=False
    )
    deleted_login = LoginAttempt.query.filter(LoginAttempt.created_at < cutoff).delete(
        synchronize_session=False
    )
    db.session.commit()
    if deleted:
        app.logger.info(f"Pruned {deleted} pin_attempt rows older than {cutoff.date()}")
    if deleted_kiosk:
        app.logger.info(f"Pruned {deleted_kiosk} kiosk_pin_attempt rows older than {cutoff.date()}")
    if deleted_code:
        app.logger.info(f"Pruned {deleted_code} auth_code_attempt rows older than {cutoff.date()}")
    if deleted_login:
        app.logger.info(f"Pruned {deleted_login} login_attempt rows older than {cutoff.date()}")



def _prune_pending_uploads(app):
    """Discard member-sync and batch reviews nobody came back to.

    One pending row per upload type, so an abandoned review blocks the next
    upload until something clears it. That used to be /staff/lock, which deleted
    every pending row whenever the admin screen locked — and a screen lock says
    nothing about whether the review is abandoned or being read. On 20 Aug 2026
    the twenty-minute timer fired while a member-sync review was outstanding and
    took it with it, silently. Age can tell the two apart; a lock cannot.
    """
    from app.models import db, PendingUpload
    from app.utils import get_pending_upload_retention_hours

    hours = get_pending_upload_retention_hours()
    # created_at is written by _now(), which is UTC with the tzinfo dropped, so
    # the cutoff has to be naive to compare against it.
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(tzinfo=None)
    stale = PendingUpload.query.filter(PendingUpload.created_at < cutoff).all()
    if not stale:
        return
    for row in stale:
        # Named individually: this is somebody's unfinished work going away, and
        # "why did my review vanish?" should be answerable from the log.
        app.logger.info(
            f"Discarded abandoned {row.upload_type} review started "
            f"{row.created_at:%Y-%m-%d %H:%M} UTC, older than {hours}h"
        )
        db.session.delete(row)
    db.session.commit()


def _prune_past_slots(app):
    """Delete slots whose date has passed the retention period, with their
    partner and opponent rows, then any batch or slot group left holding none.

    Off by default. slot_retention_days = 0 means never delete, and the setting
    ships at 0: this is the only scheduled job that destroys members' data, and
    it should run because someone chose a number, not because nobody changed one.

    Deliberately NOT touched here:

      booking_audit  — a permanent record by design. Its slot_id is a plain
                       integer rather than a foreign key precisely so an audit
                       row outlives the slot it describes; the staff panel
                       already renders those rows as "slot no longer in
                       database".

      closed_week_*  — the maps hold no member data, and deleting a past map
                       silently rewrites what past dates resolve to, which is
                       the one thing their immutability rule exists to prevent.
                       Never add them to a cleanup job.

    Both halves of a double session share a date, so a pair is always deleted
    together and Slot.primary_slot_id is never left dangling.
    """
    from app.models import db, Slot, SlotPartner, SlotOpponent, Batch, SlotGroup
    from app.utils import get_today, get_slot_retention_days

    days = get_slot_retention_days()
    if days <= 0:
        return

    cutoff = get_today() - timedelta(days=days)
    doomed = [row[0] for row in db.session.query(Slot.id).filter(Slot.date < cutoff).all()]
    if not doomed:
        return

    # Chunked because the id list goes into an IN clause and SQLite caps the
    # number of bound variables in one statement.
    partners = opponents = slots = 0
    for i in range(0, len(doomed), 500):
        chunk = doomed[i:i + 500]
        partners += SlotPartner.query.filter(SlotPartner.slot_id.in_(chunk)).delete(
            synchronize_session=False
        )
        opponents += SlotOpponent.query.filter(SlotOpponent.slot_id.in_(chunk)).delete(
            synchronize_session=False
        )
        slots += Slot.query.filter(Slot.id.in_(chunk)).delete(synchronize_session=False)

    # A batch or a provisional group is worth nothing once its last slot has
    # gone, and neither is referenced by booking_audit.
    batches = Batch.query.filter(
        ~db.session.query(Slot.id).filter(Slot.batch_id == Batch.id).exists()
    ).delete(synchronize_session=False)
    groups = SlotGroup.query.filter(
        ~db.session.query(Slot.id).filter(Slot.slot_group_id == SlotGroup.id).exists()
    ).delete(synchronize_session=False)

    db.session.commit()
    app.logger.info(
        f"Pruned {slots} slots dated before {cutoff} "
        f"({partners} partner rows, {opponents} opponent rows, "
        f"{batches} empty batches, {groups} empty slot groups)"
    )


def _send_held_booking_emails(app):
    """Send every held booking email still waiting (see app/digest.py).

    They normally go on a grid poll once the quiet period has passed.
    This is the backstop for a notice written late in the evening with no page
    left open anywhere to poll. Left to raise: an email that cannot be composed
    is reported with the rest of the run rather than waiting unseen.
    """
    from app import digest
    sent = digest.flush_due(everything=True)
    if sent:
        app.logger.info(f"Held booking emails: sent {sent}")


def _prune_recovery_trash(app):
    """Delete files discarded during a recovery, once past their retention.

    Backups fetched during a restore hold every member's personal details, so
    they must not sit on the server indefinitely. The runbook has the operator
    MOVE them here rather than delete them — no `rm -rf` in a document someone
    is pasting from under pressure — and this is what makes that safe: the
    deletion happens on a timer, so nobody has to remember.
    """
    from app.backup import prune_trash
    try:
        removed = prune_trash(app)
        if removed:
            app.logger.info(f"Recovery trash: deleted {removed} file(s) past retention")
    except Exception as e:
        app.logger.error(f"Recovery trash prune failed: {e}")


def _prune_deactivation_reports(app):
    """Delete member-deactivation records past their retention.

    The downloadable account of every booking a membership sync cancelled. It
    used to be deleted the moment it was served, so a browser that fetched it and
    then refused to keep it destroyed the only copy -- Chrome blocking the
    download as insecure over plain http did exactly that on the practice laptop
    on 21 Aug 2026. Reading a file must not be what destroys it; age can tell an
    abandoned record from one still being fetched, and a fetch cannot.

    Same trade as the recovery trash: the file holds members' names and their
    bookings, so it must not sit here indefinitely, but nothing about it should
    depend on anyone remembering to tidy up.
    """
    from app.staff.member_deactivation import report_dir
    from app.utils import get_deactivation_report_retention_days

    directory = report_dir(app)
    if not os.path.isdir(directory):
        return
    days = get_deactivation_report_retention_days()
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    removed = 0
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError as e:
            app.logger.warning(f"Could not delete {path}: {e}")
    if removed:
        app.logger.info(
            f"Deactivation records: deleted {removed} file(s) older than {days} days"
        )


def _prune_log_files(app):
    """Delete application log files past their retention.

    The file handler never rotates or renames anything (see app/logfiles.py),
    so deleting old days is this task's job. Guarded like every other job here:
    a log file that will not delete must not stop provisional expiry running.
    """
    from app.logfiles import prune_logs
    from app.utils import get_log_retention_days

    retention = get_log_retention_days()
    deleted = prune_logs(Path(app.root_path).parent / "logs", retention)
    if deleted:
        app.logger.info(f"Pruned {deleted} log file(s) older than {retention} days")


def _run_provisional_expiry(app):
    """Cancel overdue provisional slots and send confirmation deadline / pre-cancel emails.

    Three actions per daily run:
      1. Auto-cancel any provisional primary slot whose session is < 2 days away.
      2. Send a confirmation deadline reminder for groups whose expires_at has passed.
      3. Send a pre-cancel warning for groups where the soonest slot is ≤ 4 days away.
    Staff proxy bookings and groups staff have put a hold on (expires_at is None)
    are exempt from all three actions.

    With [provisional] provisional_auto_cancel = false, action 1 cancels nothing.
    Actions 2 and 3 still send, on the same days; the emails word themselves
    for the setting (app/email.py). The exemption has nothing left to exempt
    from, so those groups are reminded like any other, against the deadline
    reminder_deadline() works out for them.
    """
    from app.models import db, Slot, SlotGroup, Member
    from app.utils import get_today
    from app.email import (
        send_provisional_group_cancelled,
        send_provisional_deadline_reminder,
        send_provisional_pre_cancel_warning,
        send_provisional_admin_notification,
    )
    from app.booking.audit import write_audit
    from app.booking.group import reminder_deadline

    today = get_today()
    now   = datetime.now(timezone.utc)
    prov_cfg    = app.config["APP_CONFIG"]["SETTINGS"].get("provisional", {})
    auto_cancel = prov_cfg.get("provisional_auto_cancel", True)
    window_days = prov_cfg.get("confirmation_window_days", 3)

    # --- Step 1: auto-cancel slots whose session is < 2 days away ---
    overdue = Slot.query.filter(
        Slot.status == "provisional",
        Slot.cancelled_at.is_(None),
        Slot.is_double_continuation == False,
        Slot.date < today + timedelta(days=2),
    ).all()

    # Only cancel slots that are tracked (have a group with expires_at set).
    # Proxy bookings (group.expires_at is None) are exempt.
    #
    # An ungrouped provisional slot is NOT cancelled. It used to be — as a legacy
    # row, "cancel regardless" — but steps 2 and 3 below both iterate SlotGroup,
    # so such a slot receives neither the deadline reminder nor the pre-cancel
    # warning and simply disappears two days out. A member then arrives to find
    # the booking gone with nothing having told them it was at risk.
    #
    # The two failure directions are not equal. Leaving it costs a rink held
    # until someone acts, which staff can see on the grid; cancelling it destroys
    # a booking in silence. So it is left alone and reported instead: since the
    # edit path now always assigns a group, one appearing here is an anomaly a
    # person should look at rather than a routine case to absorb.
    # The query has no lower bound — anything before today+2 matches, including
    # sessions long past. That is why the ungrouped ones split by date: a past
    # session cannot disappoint anybody, nobody is going to turn up to it, so
    # those are tidied away silently as they always were. Reporting them instead
    # would re-report the same stale rows every night for ever.
    to_cancel = []
    orphans   = []
    stale     = []
    for slot in overdue:
        if slot.slot_group_id is None:
            (orphans if slot.date >= today else stale).append(slot)
        elif auto_cancel and slot.slot_group and slot.slot_group.expires_at is not None:
            to_cancel.append(slot)

    # Tidied without emailing anyone: the session has already happened, so there
    # is nothing to tell the member and nothing for the admin to decide.
    for slot in stale:
        slot.cancelled_at = now
        slot.status = "cancelled"
        write_audit("cancel", slot.id, None, "system",
                    subject_member_id=slot.member_id,
                    detail="Ungrouped provisional slot for a past session — tidied")
    if stale:
        app.logger.info(
            f"Tidied {len(stale)} ungrouped provisional slot(s) for past sessions: "
            + ", ".join(str(s.id) for s in stale)
        )

    cancelled_by_member = {}
    for slot in to_cancel:
        slot.cancelled_at = now
        slot.status = "cancelled"
        for cont in Slot.query.filter_by(primary_slot_id=slot.id).filter(
            Slot.cancelled_at.is_(None)
        ).all():
            cont.cancelled_at = now
            cont.status = "cancelled"
        write_audit("cancel", slot.id, None, "system",
                    subject_member_id=slot.member_id,
                    detail="Provisional slot auto-cancelled — session within 2 days")
        cancelled_by_member.setdefault(slot.member_id, []).append(slot)

    affected_group_ids = {s.slot_group_id for s in to_cancel if s.slot_group_id}
    for gid in affected_group_ids:
        grp = SlotGroup.query.get(gid)
        if grp and not any(
            s.cancelled_at is None and not s.is_double_continuation for s in grp.slots
        ):
            grp.status = "expired"

    db.session.commit()

    for mid, slots in cancelled_by_member.items():
        member = Member.query.get(mid)
        if member:
            send_provisional_group_cancelled(member, slots)
        app.logger.info(
            f"Auto-cancelled {len(slots)} provisional slot(s) for member {mid} — session within 2 days"
        )

    # The alert is about a booking auto-cancel has passed over; with auto-cancel
    # off it passes over every booking, so there is nothing to single out.
    if orphans and auto_cancel:
        _alert_orphan_provisionals(app, orphans)

    # --- Step 1b: close open groups left holding only confirmed bookings ---
    # Such a group has been resolved; until 27 Oct 2026 confirming a lone date in
    # the edit panel left it open (group 19). Steps 2 and 3 read the group, not
    # the booking, so it is closed here before either runs.
    for group in SlotGroup.query.filter(SlotGroup.status == "open").all():
        live = [s for s in group.slots if s.cancelled_at is None and not s.is_double_continuation]
        if live and all(s.status == "confirmed" for s in live):
            group.status = "confirmed"
            db.session.commit()
            app.logger.info(
                f"Provisional group {group.id}: closed as confirmed — no provisional booking left in it"
            )

    # --- Step 2: confirmation deadline reminders ---
    # expires_at is midnight UTC of the deadline DATE and is derived from get_today(),
    # so compare it against today (fake-aware) rather than the real wall-clock `now`;
    # otherwise fake_today testing never crosses the threshold. The deadline has been
    # reached once its date is on or before today, i.e. expires_at < midnight tomorrow.
    today_end = datetime.combine(today, dt_time(0, 0, 0), tzinfo=timezone.utc) + timedelta(days=1)
    if auto_cancel:
        deadline_groups = SlotGroup.query.filter(
            SlotGroup.status == "open",
            SlotGroup.expires_at.isnot(None),
            SlotGroup.expires_at < today_end,
        ).all()
    else:
        deadline_groups = SlotGroup.query.filter(SlotGroup.status == "open").all()

    for group in deadline_groups:
        deadline = reminder_deadline(group, window_days)
        if deadline is None or deadline.date() > today:
            continue
        sent = group.warnings_sent or []
        if "deadline" in sent:
            continue
        active = [s for s in group.slots if s.cancelled_at is None and not s.is_double_continuation
                  and s.status == "provisional"]
        if not active:
            group.status = "expired"
            db.session.commit()
            continue
        if not auto_cancel:
            # Nothing has cancelled the dates already played, so they are still
            # here; the reminder is about the ones still to come.
            active = [s for s in active if s.date >= today]
            if not active:
                continue
        # One email, not two. A booking made exactly min_days_before days ahead
        # reaches its deadline on the morning its soonest slot is four days
        # away, which is the morning step 3 sends the pre-cancel warning. That
        # warning says everything this reminder does, so the reminder is marked
        # as sent and step 3 does the telling — to the member and to admin.
        soonest_days = min((s.date - today).days for s in active)
        if not auto_cancel and soonest_days < 2:
            # Staff can book a provisional date this close; a reminder to
            # confirm it has no days left to be acted on.
            continue
        if 2 <= soonest_days <= 4 and "pre_cancel" not in sent:
            group.warnings_sent = sent + ["deadline"]
            db.session.commit()
            app.logger.info(
                f"Provisional group {group.id}: deadline reminder not sent — "
                f"the pre-cancel warning is due in the same run"
            )
            continue
        member = Member.query.get(group.created_by)
        if member:
            send_provisional_deadline_reminder(member, active, deadline)
            send_provisional_admin_notification(member, active, "deadline")
        group.warnings_sent = sent + ["deadline"]
        db.session.commit()
        app.logger.info(f"Provisional group {group.id}: deadline reminder sent")

    # --- Step 3: pre-cancel warnings (soonest slot ≤ 4 days away) ---
    open_groups = SlotGroup.query.filter(SlotGroup.status == "open")
    if auto_cancel:
        open_groups = open_groups.filter(SlotGroup.expires_at.isnot(None))
    open_groups = open_groups.all()

    for group in open_groups:
        sent = group.warnings_sent or []
        if "pre_cancel" in sent:
            continue
        active = [s for s in group.slots if s.cancelled_at is None and not s.is_double_continuation
                  and s.status == "provisional" and (auto_cancel or s.date >= today)]
        if not active:
            continue
        soonest_days = min((s.date - today).days for s in active)
        if 2 <= soonest_days <= 4:
            member = Member.query.get(group.created_by)
            if member:
                send_provisional_pre_cancel_warning(member, active)
                send_provisional_admin_notification(member, active, "pre_cancel")
            group.warnings_sent = sent + ["pre_cancel"]
            db.session.commit()
            app.logger.info(f"Provisional group {group.id}: pre-cancel warning sent")
