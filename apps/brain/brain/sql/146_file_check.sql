-- #2047: what the private-paper check said about a file attached to an email or a
-- chat (brain/intake/private_papers.py). NULL means it was not checked.
ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS file_check text;
ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS file_check_version text;
ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS file_check_at timestamptz;

-- On: such a file is not shown or used for answers until it passed (brain/db.py
-- checked_file_sql). Off brings everything back at once.
ALTER TABLE cmap.worker_setting
  ADD COLUMN IF NOT EXISTS hide_unchecked_files boolean NOT NULL DEFAULT false;

-- Papers closed by hand before the check kept its answer.
UPDATE cmap.source SET file_check = 'private', file_check_at = now()
WHERE quarantine_reason = 'private_paper' AND file_check IS NULL;
