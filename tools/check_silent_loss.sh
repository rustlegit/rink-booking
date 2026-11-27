#!/bin/bash
# Detection queries from the pre-launch review (7 Aug 2026), agent 3 — silent data loss.
#
# READ-ONLY. Run on PythonAnywhere against the live database:
#     bash tools/check_silent_loss.sh db/rink.db
#
# Every query should return NOTHING. Any row is a real instance that predates
# the fixes in 2ab4f40 and needs deciding what to do about, not a false alarm.
# An empty result on a dev/demo database proves nothing — it must be run on
# production data.

DB="${1:-db/rink.db}"
echo "Database: $DB"
echo

echo "== 1. Orphaned continuations: second half live, first half cancelled =="
echo "   (the pool_cancel defect; also catches any other half-cancel)"
sqlite3 "$DB" "
SELECT c.id, c.date, c.session_time, c.booking_type_key, c.rink_id
FROM slots c JOIN slots p ON p.id = c.primary_slot_id
WHERE c.is_double_continuation = 1
  AND c.cancelled_at IS NULL
  AND p.cancelled_at IS NOT NULL;"
echo

echo "== 2. Primaries still flagged double with no live second half =="
echo "   (member's card reads x2, second session free for someone else)"
sqlite3 "$DB" "
SELECT p.id, p.date, p.session_time, p.booking_type_key, p.rink_id
FROM slots p
WHERE p.is_double_session = 1
  AND p.cancelled_at IS NULL
  AND p.late_finish_approval IS NULL
  AND NOT EXISTS (SELECT 1 FROM slots c
                  WHERE c.primary_slot_id = p.id AND c.cancelled_at IS NULL);"
echo

echo "== 3. Pool participants stranded off the current anchor =="
echo "   (precursor to silent destruction by a later re-upload; includes the"
echo "    players of an event with no uploaded rink left)"
sqlite3 "$DB" "
SELECT sp.id, sp.slot_id, sp.member_id, s.date, s.session_time,
       s.auto_allocated, (s.cancelled_at IS NOT NULL) AS on_dead_slot
FROM slot_partners sp JOIN slots s ON s.id = sp.slot_id
WHERE sp.withdrawn_at IS NULL
  AND s.batch_id IS NOT NULL
  AND s.booking_type_key IN ('ladder','mixed_drive','friendly_match')
  AND s.id != COALESCE((SELECT MIN(s2.id) FROM slots s2
               WHERE s2.batch_id = s.batch_id
                 AND s2.booking_type_key = s.booking_type_key
                 AND s2.date = s.date
                 AND s2.session_time = s.session_time
                 AND s2.cancelled_at IS NULL
                 AND s2.auto_allocated = 0
                 AND s2.is_double_continuation = 0), -1);"
echo

echo "== 4. Cross-event contamination risk: a live continuation sharing a key with another live event's primary session =="
sqlite3 "$DB" "
SELECT c.id, c.primary_slot_id, c.batch_id, c.date, c.session_time
FROM slots c
WHERE c.is_double_continuation = 1
  AND c.cancelled_at IS NULL
  AND c.batch_id IS NOT NULL
  AND c.booking_type_key IN ('ladder','mixed_drive','friendly_match')
  AND EXISTS (SELECT 1 FROM slots s
              WHERE s.batch_id = c.batch_id
                AND s.booking_type_key = c.booking_type_key
                AND s.date = c.date
                AND s.session_time = c.session_time
                AND s.cancelled_at IS NULL
                AND s.is_double_continuation = 0);"
echo

echo "== 5. Batch-cancelled slots with no audit row =="
echo "   (cancelled from 14 Aug 2026 on, when a batch upload began writing its"
echo "    own cancel rows; earlier cancellations have none and are left out)"
sqlite3 "$DB" "
SELECT s.id, s.date, s.session_time, s.booking_type_key, s.batch_id, s.cancelled_at
FROM slots s
WHERE s.cancelled_at >= '2026-08-14'
  AND s.batch_id IS NOT NULL
  AND s.is_double_continuation = 0
  AND NOT EXISTS (SELECT 1 FROM booking_audit a
                  WHERE a.slot_id = s.id AND a.action = 'cancel');"
echo
echo "Done. All five empty = clean."
