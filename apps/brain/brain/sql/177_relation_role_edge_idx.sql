-- #1920: the role lift reads the current PERFORMS/OWNS edges about a hundred
-- times a day. Without this it scanned all of cmap.relation (836 MB) for 17,644
-- edges. The WHERE is word for word the one of _extracted_candidates.
CREATE INDEX CONCURRENTLY IF NOT EXISTS relation_role_edge_idx
  ON cmap.relation (to_mention_id, from_mention_id)
  WHERE status = 'current' AND rel_type IN ('PERFORMS', 'OWNS');
