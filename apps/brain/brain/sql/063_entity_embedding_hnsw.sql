-- #768: entity linking still read every embedding of one type per mention
-- (7,473 Steps, about 30 MB of out-of-line vectors) and on a disk-bound
-- database most lookups hit the 2-minute statement timeout (2026-12-08).
-- An HNSW index lets the shortlist query read about a hundred vectors
-- instead. Built on production with CREATE INDEX CONCURRENTLY before this
-- file shipped, so start-up finds it present; elsewhere the table is small.
CREATE INDEX IF NOT EXISTS entity_embedding_hnsw_idx
    ON cmap.entity USING hnsw (embedding vector_cosine_ops);
