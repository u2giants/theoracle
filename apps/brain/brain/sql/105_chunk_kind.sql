-- #1920: setting cmap.chunk.passage_kind rewrites a wide row. The pages are
-- full, so the new version goes to another page and gets a new entry in every
-- index, the large vector index included (450 ms and 1.3 MB read per write).
-- The label now lives in its own narrow table; no writer sets the old column,
-- which keeps the labels written before this. Readers use
-- brain.db.PASSAGE_KIND_SQL. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.chunk_kind (
  chunk_id uuid PRIMARY KEY REFERENCES cmap.chunk(id) ON DELETE CASCADE,
  passage_kind text NOT NULL
);
ALTER TABLE cmap.chunk_kind ENABLE ROW LEVEL SECURITY;
