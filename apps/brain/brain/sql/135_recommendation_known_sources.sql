-- #2263: a recommendation is shown only while all its sources can be read, so
-- its list must be complete. Cards written before 130 never had one: a later
-- repeat of the problem may have added its own sources, which looks complete
-- and is not. Empty means "not known". Those cards cite nothing in their
-- options, which every card written since does. Idempotent.
UPDATE cmap.recommendation SET source_ids = '{}'
WHERE source_ids <> '{}' AND NOT jsonb_path_exists(options, '$[*].support');

-- An undecided one is never shown again, so it must not hold a weak point.
UPDATE cmap.recommendation SET insight_id = NULL
WHERE insight_id IS NOT NULL AND source_ids = '{}'
  AND status = 'proposed' AND merged_into IS NULL;
