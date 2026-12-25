-- #768: the mentions that wait (MENTION_WAITS), by name.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_waiting_name_idx
  ON cmap.mention (entity_type, normalized_name)
  WHERE entity_id IS NULL AND waits_since IS NOT NULL;
