-- #1920: the map's name search matches any part of a name, which no ordinary
-- index can answer. Terms of three characters or more now read only the
-- matching rows. Aliases need none: their table is small enough to read.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_name_trgm_idx
  ON cmap.entity USING gin (canonical_name gin_trgm_ops);
