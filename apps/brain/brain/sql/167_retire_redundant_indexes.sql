-- #2665: retire redundant cmap indexes superseded by concurrent replacements.
-- Live read-only audit on 2026-12-26 (port 6543):
--   - entity_embedding_ivfflat_idx (4641 MB, 0 scans): superseded by
--     entity_embedding_bq_hnsw_idx (sql/089) + cmap.entity_vector (sql/158)
--     once resolve._shortlist moved to the two-stage binary HNSW lookup.
--   - mention_entity_idx (204 MB): leading key and non-null lookups are
--     covered by mention_entity_chunk_idx (sql/093); NULL lookups use partial
--     indexes (mention_due_chunk_idx, mention_unresolved_chunk_idx,
--     mention_unresolved_idx, mention_waiting_name_idx).
--   - mail_occurrence_item_idx (9520 kB): only 1.73% of rows are removed
--     (5,147 / 297,143); mail_occurrence_every_copy_idx (sql/149) covers
--     both active and removed lookups.
-- Executed one statement at a time with autocommit=True (brain/db.py:run_sql).
DROP INDEX CONCURRENTLY IF EXISTS cmap.entity_embedding_ivfflat_idx;
DROP INDEX CONCURRENTLY IF EXISTS cmap.mention_entity_idx;
DROP INDEX CONCURRENTLY IF EXISTS cmap.mail_occurrence_item_idx;
