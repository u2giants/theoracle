-- #768 C1: the ClickUp approval-timing evidence reads the latest 4,000 events of
-- two activities. Without this index it walked the whole occurred_at index
-- (52,000 rows filtered, 62 s cold under load) and hit its 5 s statement
-- timeout, so verified timing dropped out of live answers (2026-12-13).
-- CONCURRENTLY: no write lock while workers run (run_sql uses autocommit).
-- An INVALID index from an interrupted build is dropped and rebuilt by run_sql.
CREATE INDEX CONCURRENTLY IF NOT EXISTS process_event_activity_recent_idx
  ON cmap.process_event (origin, activity, occurred_at DESC, id DESC)
  WHERE retracted_at IS NULL;
