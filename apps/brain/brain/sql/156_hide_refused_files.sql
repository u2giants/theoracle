-- #2047: a file its email did not allow (owner ruling Q66, read_error
-- 'skipped:email_text') may still have passages from before. On: they are not shown or
-- used for answers (brain/db.py checked_file_sql). Off brings them back at once.
ALTER TABLE cmap.worker_setting
  ADD COLUMN IF NOT EXISTS hide_refused_files boolean NOT NULL DEFAULT false;
