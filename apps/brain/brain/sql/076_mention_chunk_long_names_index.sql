-- Find the oversized mentions by chunk without reading every mention's heap row.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_chunk_long_names_idx
  ON cmap.mention (chunk_id)
  WHERE octet_length(entity_type) + octet_length(surface_name)
    + octet_length(normalized_name) > 2000;
