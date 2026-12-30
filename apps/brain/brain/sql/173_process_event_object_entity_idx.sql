-- #2666: avoid full-table scans on cmap.process_event_object while holding the
-- entity write lock during entity merge repointing.
CREATE INDEX CONCURRENTLY IF NOT EXISTS process_event_object_entity_idx
  ON cmap.process_event_object (entity_id)
  WHERE entity_id IS NOT NULL;
