-- #768 B1: every email partition first reads its mailbox's copies
-- (mail_copies baseline: provider_id, intake_item_id, removed_at, revision by
-- tenant and mailbox). On the disk-bound database each heap fetch is a random
-- read, so a ~2,000-copy mailbox took 17-61 s and partitions hit the statement
-- timeout (email degraded, 8 failures in a row, 2026-12-14). Covering the read
-- lets it come from the index alone.
-- CONCURRENTLY: no write lock while workers run (run_sql uses autocommit).
-- An INVALID index from an interrupted build is dropped and rebuilt by run_sql.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mail_occurrence_baseline_covering_idx
  ON cmap.mail_occurrence (tenant_id, mailbox, provider_id)
  INCLUDE (intake_item_id, removed_at, revision);
