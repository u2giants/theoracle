-- #1920: a department's passage search lists the documents it may search. It
-- read 146 MB of document rows to keep 68,000 of them. This holds what that
-- listing tests, and only for documents it can list. allowed_employee_ids is
-- left out: it has no size limit (answer.py reads it by id for the few
-- restricted documents).
CREATE INDEX CONCURRENTLY IF NOT EXISTS source_listing_idx
  ON cmap.source (id)
  INCLUDE (ingest_tier, retracted_at, visibility_scope, origin, kind,
           provider_item_type, file_check, file_check_version, read_error)
  WHERE ingest_tier <> 'rag_only' AND retracted_at IS NULL;
