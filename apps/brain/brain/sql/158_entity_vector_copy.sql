-- #1920: a narrow copy of each entity's vector (brain/entity_vector.py).
-- cmap.entity keeps its vector out of line, so scoring a few thousand entities
-- by id read about 44,000 pages. Here the half-precision vector sits in the row,
-- which is one page per entity. Only id and vector: who may see an entity is
-- still decided on cmap.entity, never here.

CREATE TABLE IF NOT EXISTS cmap.entity_vector (
  entity_id uuid PRIMARY KEY REFERENCES cmap.entity (id) ON DELETE CASCADE,
  embedding halfvec(1024) NOT NULL
);
ALTER TABLE cmap.entity_vector ENABLE ROW LEVEL SECURITY;

-- Kept in the row: a moved-out vector costs about three more disk reads.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_attribute
    WHERE attrelid = 'cmap.entity_vector'::regclass
      AND attname = 'embedding' AND attstorage <> 'p'
  ) THEN
    ALTER TABLE cmap.entity_vector ALTER COLUMN embedding SET STORAGE PLAIN;
  END IF;
END $$;

-- Progress of the one-time fill; readers use the copy only once done_at is set.
CREATE TABLE IF NOT EXISTS cmap.entity_vector_backfill (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  last_entity uuid NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
  checking boolean NOT NULL DEFAULT false,
  wrong bigint NOT NULL DEFAULT 0,
  done_at timestamptz
);
ALTER TABLE cmap.entity_vector_backfill ENABLE ROW LEVEL SECURITY;
INSERT INTO cmap.entity_vector_backfill (id) VALUES (true) ON CONFLICT DO NOTHING;

-- Touches only the copy row of the entity being written, whose row the writer
-- already holds, so it adds no new order of locks between writers. A deleted
-- or merged-away entity loses its row by the foreign key.
CREATE OR REPLACE FUNCTION cmap.sync_entity_vector() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.embedding IS NULL THEN
    DELETE FROM cmap.entity_vector WHERE entity_id = NEW.id;
  ELSE
    INSERT INTO cmap.entity_vector AS v (entity_id, embedding)
      VALUES (NEW.id, NEW.embedding::halfvec(1024))
      ON CONFLICT (entity_id) DO UPDATE SET embedding = excluded.embedding
      WHERE v.embedding IS DISTINCT FROM excluded.embedding;
  END IF;
  RETURN NULL;
END $$;

-- Created only when missing: creating it locks cmap.entity against writes.
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgrelid = 'cmap.entity'::regclass AND tgname = 'entity_vector_sync'
  ) THEN
    CREATE TRIGGER entity_vector_sync
      AFTER INSERT OR UPDATE OF embedding ON cmap.entity
      FOR EACH ROW EXECUTE FUNCTION cmap.sync_entity_vector();
  END IF;
END $$;
