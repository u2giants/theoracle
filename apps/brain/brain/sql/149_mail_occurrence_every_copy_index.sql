-- #2271: all copies of one email, removed ones too. mail_occurrence_item_idx has
-- only the current ones, so each lookup read another whole index (178 MB).
CREATE INDEX CONCURRENTLY IF NOT EXISTS mail_occurrence_every_copy_idx
  ON cmap.mail_occurrence (intake_item_id);
