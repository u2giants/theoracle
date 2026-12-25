-- #2342: a question written from a report keeps the documents it can come
-- from, like one from a disagreement (106). The quotes behind a waiting one
-- were not recorded. Where exactly one report still has its title and members,
-- and every document of that report is open to everyone today, it takes the
-- documents the report's findings name.
WITH waiting AS MATERIALIZED (
  SELECT w.id, min(c.id::text)::uuid AS report_id
  FROM cmap.open_question w
  JOIN cmap.community c ON c.title = w.why
    AND c.entity_ids @> w.entity_ids AND c.entity_ids <@ w.entity_ids
  WHERE w.source_ids IS NULL AND w.state IN ('open', 'asked')
  GROUP BY w.id HAVING count(*) = 1
), open_report AS MATERIALIZED (
  SELECT c.id, (
    SELECT array_agg(DISTINCT x::uuid) FROM jsonb_array_elements(c.findings) f,
      jsonb_array_elements_text(f->'source_ids') x
  ) AS cited
  FROM cmap.community c
  WHERE c.id IN (SELECT report_id FROM waiting) AND cardinality(c.source_ids) > 0
    AND NOT EXISTS (
      SELECT 1 FROM unnest(c.source_ids) used(id) WHERE NOT EXISTS (
        SELECT 1 FROM cmap.source s WHERE s.id = used.id
          AND s.retracted_at IS NULL AND s.visibility_scope = 'workspace'))
)
UPDATE cmap.open_question q SET source_ids = r.cited
FROM waiting w JOIN open_report r ON r.id = w.report_id
WHERE q.id = w.id AND r.cited IS NOT NULL;

-- The rest have no report left to ask. Empty means "not known": hidden from
-- everyone until the next report of their area replaces them. A role change is
-- read from the staff list, not from documents, and keeps NULL. Idempotent.
UPDATE cmap.open_question SET source_ids = '{}'
WHERE source_ids IS NULL AND state IN ('open', 'asked')
  AND NOT starts_with(COALESCE(why, ''), 'Sources disagree: ')
  AND COALESCE(why, '') <> 'role change detected by the directory or role lifting';
