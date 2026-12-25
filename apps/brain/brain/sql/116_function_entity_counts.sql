-- #1920: the map page counted every function's names on each visit, which reads
-- cmap.entity_function (1.1 million rows) and cmap.entity in full. Only the
-- function roll-up changes those rows, so it now leaves its counts here.
-- NULL means not counted yet: the page then counts for itself.
ALTER TABLE cmap.function ADD COLUMN IF NOT EXISTS entity_counts jsonb;
