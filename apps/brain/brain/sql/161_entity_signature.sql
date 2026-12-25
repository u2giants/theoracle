-- #1920: the sign of each number of every entity vector (brain/entity_vector.py).
-- A question ranks all of them exactly. The walk through the binary index on
-- cmap.entity read about 20,000 pages and took 2 to 22 seconds. Only id and
-- signs: who may see an entity is still decided elsewhere, never here.

CREATE TABLE IF NOT EXISTS cmap.entity_signature (
  entity_id uuid PRIMARY KEY,
  bits bit(1024) NOT NULL
);
ALTER TABLE cmap.entity_signature ENABLE ROW LEVEL SECURITY;

-- Progress of the one-time fill; readers rank these only once done_at is set.
CREATE TABLE IF NOT EXISTS cmap.entity_signature_backfill (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  last_entity uuid NOT NULL DEFAULT '00000000-0000-0000-0000-000000000000',
  done_at timestamptz
);
ALTER TABLE cmap.entity_signature_backfill ENABLE ROW LEVEL SECURITY;
INSERT INTO cmap.entity_signature_backfill (id) VALUES (true) ON CONFLICT DO NOTHING;

-- Follows the narrow vector copy (sql/158), which follows cmap.entity, so a
-- deleted or cleared entity loses its signature too.
CREATE OR REPLACE FUNCTION cmap.sync_entity_signature() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    DELETE FROM cmap.entity_signature WHERE entity_id = OLD.entity_id;
  ELSE
    INSERT INTO cmap.entity_signature AS s (entity_id, bits)
      VALUES (NEW.entity_id, binary_quantize(NEW.embedding)::bit(1024))
      ON CONFLICT (entity_id) DO UPDATE SET bits = excluded.bits
      WHERE s.bits IS DISTINCT FROM excluded.bits;
  END IF;
  RETURN NULL;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_trigger
    WHERE tgrelid = 'cmap.entity_vector'::regclass AND tgname = 'entity_signature_sync'
  ) THEN
    CREATE TRIGGER entity_signature_sync
      AFTER INSERT OR UPDATE OF embedding OR DELETE ON cmap.entity_vector
      FOR EACH ROW EXECUTE FUNCTION cmap.sync_entity_signature();
  END IF;
END $$;
