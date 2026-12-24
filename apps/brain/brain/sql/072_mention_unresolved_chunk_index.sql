-- #768: resolve's unresolved-mention load (resolve.py _load_unresolved) joins
-- mention -> chunk -> source per origin group. With no index on chunk_id for
-- unresolved rows it seq-scanned the 1.4 GB mention heap (2.65M rows, 1.35M
-- unresolved) for every group; small groups (77 sources with no origin) read
-- the whole table, 1m37s under load, saturating IO (2026-12-13).
-- This partial index lets the planner go source -> chunk -> unresolved mention.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_unresolved_chunk_idx
  ON cmap.mention (chunk_id)
  WHERE entity_id IS NULL;
