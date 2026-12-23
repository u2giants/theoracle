-- #1921: a blanked report must not stay readable through its translations.
-- Idempotent.
DELETE FROM cmap.translation t
USING cmap.community c
WHERE t.kind = 'community'
  AND t.ref_id::text = c.id::text
  AND c.report_md IS NULL;
