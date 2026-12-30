-- #2586: deleting a name looks up its other spellings (entity_id, ON DELETE
-- CASCADE). Without this each deleted name scanned the table: 47 ms warm.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_alias_entity_idx
  ON cmap.entity_alias (entity_id);
