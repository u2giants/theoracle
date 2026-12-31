-- #3256: read when a disagreement is shown or deleted.
CREATE INDEX CONCURRENTLY IF NOT EXISTS contradiction_repeats_idx
  ON cmap.contradiction (repeats)
  WHERE repeats IS NOT NULL;
