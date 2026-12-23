-- #1920: the entity word match also covers entities not yet embedded; this
-- finds those few without reading the whole table.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_unembedded_idx
  ON cmap.entity (id) WHERE embedding IS NULL;
