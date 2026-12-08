-- #768: answers and entity linking order cmap.entity by embedding distance and
-- had no vector index, so every question read ~400 MB of embeddings and the
-- process-chart audit question hit the 2-minute statement timeout (2026-12-08).
-- HNSW could not be built on the 1 GB database (shared-memory error in
-- parallel, stalled serially), so IVFFlat with 100 lists. The index was built
-- by hand with CREATE INDEX CONCURRENTLY before this file merged; on a fresh
-- database the plain build below runs at startup. Pooled connections set
-- ivfflat.probes and iterative scan (brain/db.py).
CREATE INDEX IF NOT EXISTS entity_embedding_ivfflat_idx
    ON cmap.entity USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);
