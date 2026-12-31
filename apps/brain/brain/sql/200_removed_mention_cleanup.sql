-- Earlier saves belong to the table cleanup, even when the name was a picture code.
ALTER TABLE cmap.removed_mention ADD COLUMN IF NOT EXISTS cleanup text NOT NULL DEFAULT 'table';
