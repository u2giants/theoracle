-- #2342: 136 passed over answered questions. Moving a misfiled answer (#2374)
-- then reopened three of them, still without a list and so shown to everyone.
-- Empty means "not known": hidden. The repair now does this itself. A role
-- change comes from the staff list and keeps NULL. Idempotent.
UPDATE cmap.open_question SET source_ids = '{}'
WHERE source_ids IS NULL AND state IN ('open', 'asked')
  AND NOT starts_with(COALESCE(why, ''), 'Sources disagree: ')
  AND COALESCE(why, '') <> 'role change detected by the directory or role lifting';
