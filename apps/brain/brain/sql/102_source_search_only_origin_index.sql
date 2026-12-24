-- #1920: a question whose rules name an origin first lists that origin's
-- search-only passages. Without this it read every source row to find them.
CREATE INDEX CONCURRENTLY IF NOT EXISTS source_search_only_origin_idx
  ON cmap.source ((lower(btrim(origin))))
  WHERE ingest_tier = 'rag_only';
