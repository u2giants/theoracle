-- 136 recorded only citations. Keep them and add the whole report's inputs,
-- including those behind descriptions and summaries. Never reopen an unknown
-- question. If the report cannot be identified, wait for its next rewrite.
WITH matched AS (
    SELECT q.id, CASE WHEN count(c.id) = 1 THEN min(c.id::text)::uuid END AS report_id
    FROM cmap.open_question q
    LEFT JOIN cmap.community c ON c.title = q.why
      AND c.entity_ids @> q.entity_ids AND c.entity_ids <@ q.entity_ids
    WHERE cardinality(q.source_ids) > 0
      AND NOT starts_with(COALESCE(q.why, ''), 'Sources disagree: ')
      AND q.why IS DISTINCT FROM 'role change detected by the directory or role lifting'
      AND q.why IS DISTINCT FROM 'offboarding: departed person still owns active work'
    GROUP BY q.id
)
UPDATE cmap.open_question q
SET source_ids = CASE WHEN cardinality(c.source_ids) > 0 THEN
    ARRAY(SELECT DISTINCT id FROM unnest(q.source_ids || c.source_ids) input(id) ORDER BY id)
    ELSE '{}'::uuid[] END
FROM matched m LEFT JOIN cmap.community c ON c.id = m.report_id
WHERE q.id = m.id AND (COALESCE(cardinality(c.source_ids), 0) = 0
                       OR NOT q.source_ids @> c.source_ids);
