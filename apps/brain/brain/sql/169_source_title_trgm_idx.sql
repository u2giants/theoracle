-- #2666: accelerate leading-wildcard source title search (ILIKE '%...%') in
-- GET /search using the existing pg_trgm extension (sql/114).
CREATE INDEX CONCURRENTLY IF NOT EXISTS source_title_trgm_idx
  ON cmap.source USING gin (title gin_trgm_ops);
