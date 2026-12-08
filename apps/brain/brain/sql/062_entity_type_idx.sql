-- #768: entity linking shortlists candidates with
--   WHERE entity_type = $1 AND embedding IS NOT NULL ORDER BY embedding <=> ...
-- and cmap.entity had no index on entity_type, so every mention read the
-- whole table (~400 MB, mostly embeddings). On a disk-bound database that
-- linked about 1.5 mentions a minute and hit the statement timeout
-- (2026-12-08). Plain build: the indexed column is small, a few seconds.
CREATE INDEX IF NOT EXISTS entity_type_idx ON cmap.entity (entity_type);
