-- #2666: avoid full-table scans on cmap.process_event while holding the entity
-- write lock during entity merge reference checks and repointing.
CREATE INDEX CONCURRENTLY IF NOT EXISTS process_event_actor_role_idx
  ON cmap.process_event (actor_role_entity_id)
  WHERE actor_role_entity_id IS NOT NULL;
