-- #2030: the reader checks on every claim when a general intake run last ended.
CREATE INDEX CONCURRENTLY IF NOT EXISTS job_general_intake_idx
  ON cmap.job (state, finished_at)
  WHERE kind = 'intake_ingest' AND NOT (payload ? 'thread_prefix');
