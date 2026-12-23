CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_entity_chunk_idx ON cmap.mention (entity_id, chunk_id) WHERE entity_id IS NOT NULL;
