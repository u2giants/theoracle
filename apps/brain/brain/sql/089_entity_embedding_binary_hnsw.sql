-- #1920: compact candidate index for the entity search. The full-vector index
-- (063) is 4 GB and reads about 78,000 pages per question; one bit per dimension
-- keeps this one small enough to stay cached. The exact distance ranks the
-- candidates (brain/answer/answer.py). Concurrent: no write lock on cmap.entity.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_embedding_bq_hnsw_idx
  ON cmap.entity USING hnsw ((binary_quantize(embedding)::bit(1024)) bit_hamming_ops);
