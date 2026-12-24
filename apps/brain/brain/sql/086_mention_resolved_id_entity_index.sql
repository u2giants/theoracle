-- #1850: _load_edges (69 s mean, 298 s max) and _load_content_hash_index (30 s mean,
-- 96 s max; two full seq scans of the 2.8 GB mention heap) join cmap.relation to
-- cmap.mention twice solely to read entity_id. mention_pkey does not include entity_id,
-- forcing hundreds of thousands of random heap reads or full table scans.
-- This partial covering index turns both lookups into index-only scans.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_resolved_id_entity_idx
  ON cmap.mention (id) INCLUDE (entity_id)
  WHERE entity_id IS NOT NULL;
