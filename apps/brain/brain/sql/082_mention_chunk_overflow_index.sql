-- Fetch only oversized mentions from the heap, without scanning ordinary rows.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_chunk_overflow_idx
  ON cmap.mention (chunk_id)
  WHERE octet_length(entity_type) + octet_length(surface_name) + octet_length(normalized_name) > 2400;
