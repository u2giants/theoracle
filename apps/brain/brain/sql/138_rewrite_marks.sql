-- #1921: text whose source was replaced by a copy the same people may read is
-- kept and rewritten by a later run, not blanked. rewrite_sources holds the old
-- and new source ids, so withdrawing any of them still blanks the text; NULL
-- means the text is not waiting to be rewritten.
ALTER TABLE cmap.community ADD COLUMN IF NOT EXISTS rewrite_sources uuid[];
ALTER TABLE cmap.entity ADD COLUMN IF NOT EXISTS rewrite_sources uuid[];
CREATE INDEX IF NOT EXISTS entity_rewrite_idx ON cmap.entity (id)
  WHERE rewrite_sources IS NOT NULL;
-- The source a message's file pointed to before the one it points to now.
ALTER TABLE cmap.message_file ADD COLUMN IF NOT EXISTS replaced_source_id uuid;
-- A source withdrawn only because a newer copy took its place names that copy,
-- the newest one after further replacements; NULL for every other withdrawal.
ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS replaced_by uuid;
CREATE INDEX IF NOT EXISTS source_replaced_by_idx ON cmap.source (replaced_by)
  WHERE replaced_by IS NOT NULL;

