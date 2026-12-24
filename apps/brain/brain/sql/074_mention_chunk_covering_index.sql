-- #768: relations' _load_mentions (mention JOIN chunk WHERE c.source_id = ?)
-- runs once per source and per bundled sibling. The plan is index-driven
-- (chunk_source_id_ordinal_key -> mention_chunk_idx) but every matching row
-- is a random read into the mention heap; under IO saturation each call took
-- ~44 s, so a 16-source bundle spent ~12 minutes loading mentions before any
-- model call and no relations job finished for 30 minutes (2026-12-14 3:35 AM
-- EST). Carrying the four read columns lets it run as an index-only scan.
-- Leave room for both UUIDs and tuple overhead below the B-tree entry limit.
-- Keep this predicate in sync with _load_mentions and the overflow index.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_chunk_short_covering_idx
  ON cmap.mention (chunk_id)
  INCLUDE (id, entity_type, surface_name, normalized_name)
  WHERE octet_length(entity_type) + octet_length(surface_name) + octet_length(normalized_name) <= 2400;
