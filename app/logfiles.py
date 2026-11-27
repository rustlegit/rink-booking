# app/logfiles.py — the application log file: naming, handler, and pruning.
#
# Why this is not TimedRotatingFileHandler.
#
# It used to be. That handler rotates by RENAMING the live file at midnight and
# opening a fresh one — which works for one process and quietly corrupts the
# arrangement for several. PythonAnywhere runs the app in more than one worker,
# each with its own handler and its own idea of when midnight was: the first to
# roll over renames app.log to app.log.<yesterday>, and every other worker goes
# on writing into that renamed file through the descriptor it already holds. The
# effect is that today's lines land under yesterday's name, in a file whose
# modification time is today. It was doing this from the beginning:
# app.log.2026-07-19 was still being written on 24 Jul.
#
# That is not a tidiness problem. On 12 Aug 2026 a member could not activate her
# account, and `grep "Auth code" logs/app.log` returned nothing at all — not an
# error, just silence, while the lines sat in the previous day's file. A log that
# answers "no such event" when the event was recorded is worse than no log.
#
# So nothing is ever renamed now. Each record is written to the file named for
# its own date, opened in append mode: every worker computes the same name for
# the same day and O_APPEND makes their writes atomic, so no coordination is
# needed between processes and no file ever changes identity underneath one.
# Old files are deleted on a timer by the daily task, never renamed.

import logging
import os
from datetime import datetime
from pathlib import Path

# app-YYYY-MM-DD.log. The date is the local date of the record itself, matching
# the timestamps the formatter writes inside the file.
LOG_PREFIX = "app-"
LOG_SUFFIX = ".log"

# Names written by the retired TimedRotatingFileHandler: app.log and
# app.log.YYYY-MM-DD. Pruning still recognises them so the old files age out on
# their own instead of sitting in logs/ forever.
_RETIRED_PREFIX = "app.log"


def log_path(log_dir, when):
    """Absolute path of the log file for a given date."""
    return str(Path(log_dir) / f"{LOG_PREFIX}{when.isoformat()}{LOG_SUFFIX}")


class DatedFileHandler(logging.FileHandler):
    """Append each record to the log file named for that record's own date.

    Multi-process safe by construction: the filename is derived from the record,
    not from handler state, so two workers never disagree about where a line
    goes, and the file is only ever appended to — never renamed, truncated or
    reopened for anyone else's benefit.
    """

    def __init__(self, log_dir, encoding="utf-8"):
        self._log_dir = Path(log_dir)
        self._current_date = datetime.now().date()
        # delay=True: no file is created until something is actually logged, so
        # a day with nothing to say leaves no empty file behind.
        super().__init__(log_path(self._log_dir, self._current_date),
                         encoding=encoding, delay=True)

    def emit(self, record):
        # Called under the handler lock, so mutating the target here is safe.
        record_date = datetime.fromtimestamp(record.created).date()
        if record_date != self._current_date:
            self._current_date = record_date
            self.baseFilename = os.path.abspath(log_path(self._log_dir, record_date))
            # Drop the open stream so FileHandler.emit opens the new file. Not
            # self.close() — that marks the handler closed and unregisters it,
            # which is not what a date change means.
            if self.stream:
                try:
                    self.stream.flush()
                    self.stream.close()
                finally:
                    self.stream = None
        super().emit(record)


def prune_logs(log_dir, retention_days, today=None):
    """Delete log files older than retention_days. Returns the number deleted.

    Deletion is by the date in the filename, not by modification time: a file
    left behind by the old handler carries a modification time from whenever a
    straggling worker last wrote to it, which is exactly the thing that cannot
    be trusted here. Files whose name yields no date — including the retired
    plain `app.log` — are aged out on modification time instead, as there is
    nothing else to go on.
    """
    log_dir = Path(log_dir)
    if not log_dir.is_dir():
        return 0

    today = today or datetime.now().date()
    deleted = 0

    for path in log_dir.iterdir():
        if not path.is_file():
            continue
        name = path.name
        if name.startswith(LOG_PREFIX) and name.endswith(LOG_SUFFIX):
            stamp = name[len(LOG_PREFIX):-len(LOG_SUFFIX)]
        elif name.startswith(_RETIRED_PREFIX):
            stamp = name[len(_RETIRED_PREFIX):].lstrip(".")
        else:
            continue  # never touch a file this module did not write

        try:
            file_date = datetime.strptime(stamp, "%Y-%m-%d").date()
        except ValueError:
            file_date = datetime.fromtimestamp(path.stat().st_mtime).date()

        if (today - file_date).days > retention_days:
            path.unlink()
            deleted += 1

    return deleted
