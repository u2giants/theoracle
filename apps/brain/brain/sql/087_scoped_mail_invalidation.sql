-- #1850 / #768 B1: track community source lineage and separate map-eligible
-- rights changes from non-map-eligible mail churn. Idempotent.

ALTER TABLE cmap.community
  ADD COLUMN IF NOT EXISTS source_ids uuid[];

ALTER TABLE cmap.rights_version
  ADD COLUMN IF NOT EXISTS map_version bigint NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS global_version bigint NOT NULL DEFAULT 0;
