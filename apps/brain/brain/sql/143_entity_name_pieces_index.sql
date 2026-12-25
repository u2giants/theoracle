-- #1920: which names are written in a question. Testing every name visited about
-- 410,000 table pages; looking up each piece of the question here visits a few
-- hundred. Names over 200 characters are tested directly (sql/144).
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_name_pieces_idx
  ON cmap.entity (lower(canonical_name)) INCLUDE (id)
  WHERE canonical_name <> '' AND length(lower(canonical_name)) <= 200;
