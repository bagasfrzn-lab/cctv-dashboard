-- Phase 3B migration (T30): backfill NULL strangers.person_id from confirmed/enrolled events.
-- Applied by Hermes on cctv-host ONLY after backing up `gallery.sqlite`.
-- Coding workers must never apply this to any live database.
--
-- Recommended idempotent apply procedure (run on cctv-host by Hermes):
--   1. Back up the live DB:
--        cp -a /opt/cctv/cctv-bot/data/gallery.sqlite \
--              /opt/cctv/cctv-bot/data/gallery.sqlite.bak-phase3b-strangers
--   2. Run this SQL file (safe to execute more than once; second run updates 0 rows):
--        sqlite3 /opt/cctv/cctv-bot/data/gallery.sqlite \
--          < pipeline/migrations/phase3b_reconcile_strangers.sql
--   3. Verify stale count is 0:
--        SELECT COUNT(*) FROM strangers s
--        LEFT JOIN events e ON e.id = s.event_id
--        WHERE s.person_id IS NULL
--          AND e.id IS NOT NULL
--          AND (
--            e.enrolled_person_id IS NOT NULL
--            OR e.match_person_id IS NOT NULL
--            OR e.enroll_status = 'enrolled'
--            OR e.confirm_status = 'confirmed'
--          );

UPDATE strangers
SET person_id = (
  SELECT COALESCE(e.enrolled_person_id, e.match_person_id)
  FROM events e WHERE e.id = strangers.event_id
)
WHERE person_id IS NULL
  AND EXISTS (
    SELECT 1 FROM events e
    JOIN persons p ON p.id = COALESCE(e.enrolled_person_id, e.match_person_id)
    WHERE e.id = strangers.event_id
      AND (e.enroll_status = 'enrolled' OR e.confirm_status = 'confirmed')
      AND COALESCE(e.enrolled_person_id, e.match_person_id) IS NOT NULL
  );
