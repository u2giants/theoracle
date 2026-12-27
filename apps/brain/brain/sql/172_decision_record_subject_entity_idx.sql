-- #2666: avoid full-table scans on cmap.decision_record while holding the
-- entity write lock during entity merge repointing.
CREATE INDEX CONCURRENTLY IF NOT EXISTS decision_record_subject_entity_idx
  ON cmap.decision_record (subject_entity_id)
  WHERE subject_entity_id IS NOT NULL;
