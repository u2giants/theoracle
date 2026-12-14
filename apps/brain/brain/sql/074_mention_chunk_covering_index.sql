-- Remove the original index (valid or invalid) before workers start.
-- Keeping both unbounded names in one entry can break spreadsheet imports.
DROP INDEX IF EXISTS cmap.mention_chunk_covering_idx;
