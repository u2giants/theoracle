-- #3254: fingerprint of all that a topic report was written from. The next build
-- keeps the text when it would show the writer the same. NULL: write it again.
ALTER TABLE cmap.community ADD COLUMN IF NOT EXISTS input_key text;
