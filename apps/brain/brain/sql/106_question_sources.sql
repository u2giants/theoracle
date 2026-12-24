-- #2139: a question written from a disagreement quotes both documents, so it
-- keeps their ids and is shown only to someone who may still read them.
-- NULL on such a question means its documents are unknown: it is not shown.
-- Other questions leave this NULL. Idempotent.
ALTER TABLE cmap.open_question ADD COLUMN IF NOT EXISTS source_ids uuid[];

-- Waiting questions whose disagreement is still recorded get their documents.
UPDATE cmap.open_question q SET source_ids = found.ids
FROM (
  SELECT 'Sources disagree: ' || ct.summary AS why, array_agg(DISTINCT c.source_id) AS ids
  FROM cmap.contradiction ct
  JOIN cmap.relation r ON r.id IN (ct.relation_a, ct.relation_b)
  JOIN cmap.chunk c ON c.id = r.chunk_id
  WHERE ct.kind IN ('true_contradiction', 'policy_vs_practice', 'precedes_cycle')
  GROUP BY 1
) found
WHERE q.source_ids IS NULL AND q.state IN ('open', 'asked') AND q.why = found.why;
