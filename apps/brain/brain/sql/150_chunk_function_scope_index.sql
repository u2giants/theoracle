-- #1920: a question's department is a test on every passage. The primary key
-- starts with chunk_id, so each one read the whole table (28,800 pages).
CREATE INDEX CONCURRENTLY IF NOT EXISTS chunk_function_scope_idx
  ON cmap.chunk_function (function_id, weight) INCLUDE (chunk_id);
