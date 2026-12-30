-- #2586: deleting a passage looks up the decisions that point at it as policy
-- (policy_chunk_id, ON DELETE SET NULL). Without this each deleted passage
-- scanned the table: 14 ms warm, about 2.6 minutes for 11,239 passages.
CREATE INDEX CONCURRENTLY IF NOT EXISTS decision_record_policy_chunk_idx
  ON cmap.decision_record (policy_chunk_id)
  WHERE policy_chunk_id IS NOT NULL;
