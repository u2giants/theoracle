-- Fetch only oversized names from the heap, without scanning ordinary rows.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_long_name_idx
  ON cmap.entity (id)
  WHERE octet_length(canonical_name) > 2000;
