-- #2666: avoid full-table scans on cmap.process_event while holding the entity
-- write lock during entity merge reference checks and repointing.
CREATE INDEX CONCURRENTLY IF NOT EXISTS process_event_actor_person_idx
  ON cmap.process_event (actor_person_entity_id)
  WHERE actor_person_entity_id IS NOT NULL;
