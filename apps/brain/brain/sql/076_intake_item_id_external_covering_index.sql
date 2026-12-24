-- #768 B1: the email baseline joins each mailbox copy to its item for only
-- external_id and withdrawal_reason. The item rows are wide (body and raw
-- JSON), so each join was a random heap read on the disk-bound database.
-- Covering the join keeps it inside the index (with 075).
-- CONCURRENTLY: no write lock while workers run (run_sql uses autocommit).
-- An INVALID index from an interrupted build is dropped and rebuilt by run_sql.
CREATE INDEX CONCURRENTLY IF NOT EXISTS intake_item_id_external_covering_idx
  ON cmap.intake_item (id)
  INCLUDE (external_id, withdrawal_reason);
