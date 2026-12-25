-- #768: the last source the walk over known names finished, as [kind, source id]
-- (brain/resolve/resolve.py). Kept only in memory, every restart sent the walk back
-- to the first documents, so the last ones were not reached.
ALTER TABLE cmap.worker_setting ADD COLUMN IF NOT EXISTS known_names_after jsonb;
