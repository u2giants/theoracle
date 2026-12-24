-- #1921: the level-0 grouping of an unfinished report build, so a restart does
-- not repeat it (about half an hour of embedding reads). Entity ids only.
-- Idempotent.
CREATE TABLE IF NOT EXISTS cmap.community_clustering (
  graph_version bigint PRIMARY KEY,
  saved_at timestamptz NOT NULL DEFAULT now(),
  clusters jsonb NOT NULL
);
ALTER TABLE cmap.community_clustering ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.community_clustering FROM PUBLIC;
