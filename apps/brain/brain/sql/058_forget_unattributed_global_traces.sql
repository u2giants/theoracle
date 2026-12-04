-- Older global traces retained report titles and mapped prose without the
-- source IDs needed for retraction. Their original provenance is unrecoverable.
DELETE FROM cmap.answer_trace
WHERE mode_used = 'global' AND cardinality(source_ids) = 0
  AND EXISTS (
    SELECT FROM jsonb_array_elements(candidates_retrieved) AS candidate
    WHERE candidate->>'kind' IN ('report', 'point')
      AND NOT (candidate ? 'source_ids')
  );
