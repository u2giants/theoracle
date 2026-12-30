-- #1921: record which sources a topic report was written from. A record only:
-- nothing is blanked or shown by it. NULL means not recorded.
ALTER TABLE cmap.entity
  ADD COLUMN IF NOT EXISTS description_sources uuid[];
ALTER TABLE cmap.community
  ADD COLUMN IF NOT EXISTS read_record jsonb;
