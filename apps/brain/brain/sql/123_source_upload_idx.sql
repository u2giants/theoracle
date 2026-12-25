-- #1920: the named-document search looks only at uploads (no origin), a few
-- dozen rows. Without this it read every source to find them (8 s uncached).
CREATE INDEX CONCURRENTLY IF NOT EXISTS source_upload_idx
  ON cmap.source (id) WHERE origin IS NULL;
