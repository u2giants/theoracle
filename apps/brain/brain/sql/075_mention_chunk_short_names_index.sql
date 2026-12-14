-- Keep index-only reads for ordinary mentions. Leave room for the UUIDs,
-- tuple overhead, and alignment under the B-tree entry limit.
-- Keep this predicate in sync with relations._load_mentions.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_chunk_short_names_idx
  ON cmap.mention (chunk_id)
  INCLUDE (id, entity_type, surface_name, normalized_name)
  WHERE octet_length(entity_type) + octet_length(surface_name)
    + octet_length(normalized_name) <= 2000;
