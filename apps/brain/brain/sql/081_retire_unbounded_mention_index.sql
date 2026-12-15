-- An earlier 074 indexed both names for every row, blocking long cell imports.
DROP INDEX IF EXISTS cmap.mention_chunk_covering_idx;
