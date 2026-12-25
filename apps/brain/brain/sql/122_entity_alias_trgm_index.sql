-- #1920: the map's name search also matches aliases. A common word read all
-- 520,000 of them, most of the search's time on a warm database. Aliases are
-- added a few thousand a day at most, so keeping this costs little.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_alias_name_trgm_idx
  ON cmap.entity_alias USING gin (normalized_name gin_trgm_ops);
