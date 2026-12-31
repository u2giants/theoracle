-- #3209: which conversations use a stored text. Asked for every version that has a
-- newer one; without this each question reads all of cmap.intake_thread.
CREATE INDEX CONCURRENTLY IF NOT EXISTS intake_thread_source_idx
  ON cmap.intake_thread (source_id);
