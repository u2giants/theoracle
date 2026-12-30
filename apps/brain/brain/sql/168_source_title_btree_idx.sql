-- #2666: accelerate exact title checks (hidden_title_texts, learnings batch)
-- and ORDER BY s.title. Live max(octet_length(title)) = 308 bytes (0 rows over
-- 2,000 bytes), so WHERE title IS NOT NULL stays well inside Postgres's B-tree
-- entry limit and matches s.title = ANY(%s::text[]) without changing
-- mail_privacy.py.
CREATE INDEX CONCURRENTLY IF NOT EXISTS source_title_btree_idx
  ON cmap.source (title)
  WHERE title IS NOT NULL;
