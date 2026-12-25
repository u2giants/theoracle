-- #768: a rare name seen only in email waits instead of costing a model call
-- (brain/resolve/waiting.py). Set while it waits, cleared when it is linked.
ALTER TABLE cmap.mention ADD COLUMN IF NOT EXISTS waits_since timestamptz;
