-- #2342, #2400: old questions have no prompt record. Include every document
-- behind the matching report, even for rows previously given only citations.
-- Never drop a known dependency or reopen a question marked unknown ('{}').
WITH waiting AS MATERIALIZED (
  SELECT w.id, min(c.id::text)::uuid AS report_id
  FROM cmap.open_question w
  JOIN cmap.community c ON c.title = w.why
    AND c.entity_ids @> w.entity_ids AND c.entity_ids <@ w.entity_ids
  WHERE w.state IN ('open', 'asked')
    AND (w.source_ids IS NULL OR cardinality(w.source_ids) > 0)
    AND NOT starts_with(w.why, 'Sources disagree: ')
    AND w.why <> 'role change detected by the directory or role lifting'
  GROUP BY w.id HAVING count(*) = 1
)
UPDATE cmap.open_question q SET source_ids = ARRAY(
  SELECT DISTINCT x FROM unnest(q.source_ids || c.source_ids) x ORDER BY x
)
FROM waiting w JOIN cmap.community c ON c.id = w.report_id
WHERE q.id = w.id AND cardinality(c.source_ids) > 0
  AND (q.source_ids IS NULL OR NOT q.source_ids @> c.source_ids)
  AND (q.source_ids IS NOT NULL OR NOT EXISTS (
    SELECT 1 FROM unnest(c.source_ids) used(id) WHERE NOT EXISTS (
      SELECT 1 FROM cmap.source s WHERE s.id = used.id
        AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace')));

-- The rest have no report left to ask. Empty means "not known": hidden from
-- everyone until the next report of their area replaces them. A role change is
-- read from the staff list, not from documents, and keeps NULL. Idempotent.
UPDATE cmap.open_question SET source_ids = '{}'
WHERE source_ids IS NULL AND state IN ('open', 'asked')
  AND NOT starts_with(COALESCE(why, ''), 'Sources disagree: ')
  AND COALESCE(why, '') <> 'role change detected by the directory or role lifting';
