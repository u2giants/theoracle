-- #1920: every question also searches the authoritative sources, a handful of
-- rows. Without this each search read every source to find them (10 s uncached).
CREATE INDEX CONCURRENTLY IF NOT EXISTS source_authoritative_idx
  ON cmap.source (id) WHERE authority_tier = 'authoritative';
