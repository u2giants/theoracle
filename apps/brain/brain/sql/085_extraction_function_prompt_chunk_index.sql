-- #1850: function_assign._pending_chunks (and chain._rag_fa_probe) anti-join
-- cmap.chunk against cmap.extraction WHERE stage = 'function' AND prompt_hash = $1.
-- extraction_chunk_id_stage_prompt_hash_key leads with chunk_id (208 MB across all
-- stages), so finding a few hundred unclassified chunks scanned every stage and
-- hit the 60 s statement timeout repeatedly.
-- This partial index keeps only stage = 'function' rows ordered by (prompt_hash, chunk_id)
-- so the anti-join runs as an index-only range scan.
CREATE INDEX CONCURRENTLY IF NOT EXISTS extraction_function_prompt_chunk_idx
  ON cmap.extraction (prompt_hash, chunk_id)
  WHERE stage = 'function';
