-- #768 B1/C3: the A1 check (and the 381 classification) match email by
-- normalized internet message id, falling back to the raw header for rows
-- stored before normalized_internet_id existed. The expression had no index,
-- so each lookup scanned every email row (up to 351 s under load, 2026-12-14).
-- CONCURRENTLY: no write lock while workers run (run_sql uses autocommit).
-- An INVALID index from an interrupted build is dropped and rebuilt by run_sql.
CREATE INDEX CONCURRENTLY IF NOT EXISTS intake_item_email_message_id_idx
  ON cmap.intake_item ((COALESCE(normalized_internet_id, lower(trim(both '<> ' from raw->>'internetMessageId')))))
  WHERE origin = 'email';
