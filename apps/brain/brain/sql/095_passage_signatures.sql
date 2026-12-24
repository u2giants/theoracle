-- #1920: one search entry per distinct passage text (brain/passage_index.py).
-- A signature (the sign of each number) is scanned exactly, the best are
-- re-ranked by a half-precision vector, and the passages that hold those texts
-- are filtered for the person asking. No permission is stored in these tables.

CREATE OR REPLACE FUNCTION cmap.passage_key(body text) RETURNS uuid
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS
$$ SELECT encode(substring(sha256(convert_to(body, 'UTF8')) FROM 1 FOR 16), 'hex')::uuid $$;

-- Scanned in full by every question, so the row stays narrow (about 100 MB for
-- 600,000 texts); the free space lets re-embedded rows be rewritten in place.
CREATE TABLE IF NOT EXISTS cmap.passage_signature (
  key uuid PRIMARY KEY,
  bits bit(1024) NOT NULL
) WITH (fillfactor = 90);

CREATE TABLE IF NOT EXISTS cmap.passage_vector (
  key uuid PRIMARY KEY,
  embedding halfvec(1024) NOT NULL
);

-- Kept in the row: a moved-out vector costs about three more disk reads.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE attrelid = 'cmap.passage_vector'::regclass
      AND attname = 'embedding' AND attstorage <> 'p'
  ) THEN
    ALTER TABLE cmap.passage_vector ALTER COLUMN embedding SET STORAGE PLAIN;
  END IF;
END $$;

-- Which passages hold which text. source_id repeats cmap.chunk.source_id so a
-- permission filter does not have to read the passage itself.
CREATE TABLE IF NOT EXISTS cmap.chunk_passage (
  chunk_id uuid PRIMARY KEY REFERENCES cmap.chunk (id) ON DELETE CASCADE,
  key uuid NOT NULL,
  source_id uuid NOT NULL
);
CREATE INDEX IF NOT EXISTS chunk_passage_key_idx
  ON cmap.chunk_passage (key, source_id, chunk_id);

-- Search uses the tables only once done_at is set. The one-time fill of older
-- passages set it; a new database has none to fill, so it starts done.
CREATE TABLE IF NOT EXISTS cmap.passage_backfill (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  last_chunk uuid NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
  done_at timestamptz
);
INSERT INTO cmap.passage_backfill (id, done_at)
SELECT true, CASE WHEN NOT EXISTS (SELECT 1 FROM cmap.chunk) THEN now() END
ON CONFLICT DO NOTHING;

-- A shared entry is written once and rewritten only when the same text gets a
-- really different vector (a new embedding model). Copies, the fill and daily
-- reading only add rows, so a long transaction has no old versions to hold.
CREATE OR REPLACE FUNCTION cmap.sync_passage() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  k uuid;
  half halfvec(1024);
  again boolean := false;
BEGIN
  IF NEW.embedding IS NULL THEN
    DELETE FROM cmap.chunk_passage WHERE chunk_id = NEW.id;
    RETURN NULL;
  END IF;
  k := cmap.passage_key(NEW.text);
  half := l2_normalize(NEW.embedding)::halfvec(1024);
  IF TG_OP = 'UPDATE' THEN
    again := OLD.embedding IS NOT NULL AND OLD.text IS NOT DISTINCT FROM NEW.text
      AND OLD.embedding IS DISTINCT FROM NEW.embedding;
  END IF;
  -- Looked up first: no lock or old row version for the usual copy. The margin
  -- is the noise between two embeddings of one text by one model.
  IF NOT EXISTS (
    SELECT 1 FROM cmap.passage_vector v
    WHERE v.key = k AND (NOT again OR v.embedding <=> half <= 0.001)
  ) THEN
    INSERT INTO cmap.passage_vector (key, embedding) VALUES (k, half)
      ON CONFLICT (key) DO UPDATE SET embedding = excluded.embedding WHERE again;
    INSERT INTO cmap.passage_signature AS g (key, bits)
      VALUES (k, binary_quantize(NEW.embedding)::bit(1024))
      ON CONFLICT (key) DO UPDATE SET bits = excluded.bits
      WHERE again AND g.bits IS DISTINCT FROM excluded.bits;
  END IF;
  INSERT INTO cmap.chunk_passage AS m (chunk_id, key, source_id)
    VALUES (NEW.id, k, NEW.source_id)
    ON CONFLICT (chunk_id) DO UPDATE
    SET key = excluded.key, source_id = excluded.source_id
    WHERE (m.key, m.source_id) IS DISTINCT FROM (excluded.key, excluded.source_id);
  RETURN NULL;
END $$;

-- Created only when missing: creating it locks cmap.chunk against writes.
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgrelid = 'cmap.chunk'::regclass AND tgname = 'chunk_passage_sync'
  ) THEN
    CREATE TRIGGER chunk_passage_sync
      AFTER INSERT OR UPDATE OF text, embedding, source_id ON cmap.chunk
      FOR EACH ROW EXECUTE FUNCTION cmap.sync_passage();
  END IF;
END $$;
