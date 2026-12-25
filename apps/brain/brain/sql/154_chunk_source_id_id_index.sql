-- #1920: the passages of the sources of one origin are listed by source. The
-- unique index on (source_id, ordinal) does not hold the id, so each passage was
-- read from the table; this one answers from the index alone.
CREATE INDEX CONCURRENTLY IF NOT EXISTS chunk_source_id_id_idx
  ON cmap.chunk (source_id) INCLUDE (id);
