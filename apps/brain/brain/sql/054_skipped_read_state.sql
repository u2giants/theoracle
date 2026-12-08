-- #768: threads the intake gate deliberately left out (read_error 'dropped:gate'
-- or 'dropped:marketing') were stored as read_state 'failed', so ~600 on-purpose
-- skips counted as read failures. They get their own state. Idempotent.
ALTER TABLE cmap.source DROP CONSTRAINT IF EXISTS source_read_state_check;
ALTER TABLE cmap.source ADD CONSTRAINT source_read_state_check
  CHECK (read_state IN ('queued','reading','extracting','read','partial','failed','skipped')) NOT VALID;

UPDATE cmap.source SET read_state = 'skipped'
WHERE read_state = 'failed' AND read_error IN ('dropped:gate', 'dropped:marketing');
