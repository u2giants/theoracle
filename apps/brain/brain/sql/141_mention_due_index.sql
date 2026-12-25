-- #768: the mentions still to link (MENTION_DUE), by passage.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_due_chunk_idx
  ON cmap.mention (chunk_id)
  WHERE entity_id IS NULL AND waits_since IS NULL;
