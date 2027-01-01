-- Indexed passages keep the ordinary readable state while graph builds pause.
ALTER TABLE cmap.source DROP CONSTRAINT IF EXISTS source_ingest_tier_check;
ALTER TABLE cmap.source ADD CONSTRAINT source_ingest_tier_check
  CHECK (ingest_tier IN ('full', 'rag_only', 'indexed_unextracted'));

CREATE INDEX IF NOT EXISTS source_indexed_unextracted_idx
  ON cmap.source (created_at, id)
  WHERE ingest_tier = 'indexed_unextracted' AND read_state = 'read'
    AND retracted_at IS NULL AND visibility_scope <> 'quarantined';
