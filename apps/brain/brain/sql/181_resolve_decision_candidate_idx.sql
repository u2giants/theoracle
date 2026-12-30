-- #2586: deleting a name looks up the match decisions it was a candidate in
-- (candidate_entity_id, ON DELETE CASCADE). The primary key leads with
-- mention_id, so each deleted name read that whole index: 80 ms warm, 11 s cold.
CREATE INDEX CONCURRENTLY IF NOT EXISTS resolve_decision_candidate_idx
  ON cmap.resolve_decision (candidate_entity_id);
