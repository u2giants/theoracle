-- #1920: the linked-document search lists the passages of the linked documents.
-- Reached passage by passage (chunk, then this table by chunk_id) that was one
-- disk read a passage: 11,561 passages took 16 s of the 8 s a search has. By
-- document they are read together.
CREATE INDEX CONCURRENTLY IF NOT EXISTS chunk_passage_source_idx
  ON cmap.chunk_passage (source_id) INCLUDE (chunk_id, key);
