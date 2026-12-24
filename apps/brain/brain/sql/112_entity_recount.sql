-- #1920: counting a popular entity's mentions takes minutes, and it ran while the
-- entity-write lock was held, so every other writer stood in line. A change to an
-- entity's mentions now leaves a mark here in its own transaction, and
-- brain.resolve.resolve.refresh_marked_counts counts later, without that lock.
-- No unique key on purpose: a mark made while a count runs must survive it.
CREATE TABLE IF NOT EXISTS cmap.entity_recount (
  entity_id uuid NOT NULL
);
CREATE INDEX IF NOT EXISTS entity_recount_entity_idx ON cmap.entity_recount (entity_id);
ALTER TABLE cmap.entity_recount ENABLE ROW LEVEL SECURITY;
