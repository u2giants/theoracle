-- #768 B1: the email catch-up skips messages withdrawn for good (they never
-- get a mailbox copy, so they were read again every run). This partial index
-- keeps that lookup small instead of scanning every email row.
-- CONCURRENTLY: no write lock while workers run (run_sql uses autocommit).
-- An INVALID index from an interrupted build is dropped and rebuilt by run_sql.
CREATE INDEX CONCURRENTLY IF NOT EXISTS intake_item_email_withdrawn_idx
  ON cmap.intake_item (external_id)
  WHERE origin = 'email' AND withdrawal_reason IN ('mandatory_erasure', 'unknown_legacy');
