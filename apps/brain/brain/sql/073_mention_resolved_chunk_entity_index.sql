-- #768: project's _load_entities (165 calls, 29.8 s mean, 35M blocks read)
-- hash-joins every resolved mention to chunk and source. With no index
-- holding (chunk_id, entity_id) it parallel-seq-scanned the whole mention
-- heap on every graph rebuild, starving answer queries (2026-12-14).
-- This narrow partial index lets that join run as an index-only scan.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_resolved_chunk_entity_idx
  ON cmap.mention (chunk_id, entity_id)
  WHERE entity_id IS NOT NULL;
