-- #1920: a report's questions are found by their ``why`` (its title). Without
-- this every such lookup scanned cmap.open_question. A hash index, because
-- ``why`` is free text that grows: a btree refuses a value over about 2,700
-- bytes, which would make the write fail.
CREATE INDEX CONCURRENTLY IF NOT EXISTS open_question_why_idx
  ON cmap.open_question USING hash (why);
