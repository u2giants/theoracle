-- #1920: the names too long for the piece lookup (sql/143), about a hundred.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_name_over_200_idx
  ON cmap.entity (id)
  WHERE length(lower(canonical_name)) > 200;
