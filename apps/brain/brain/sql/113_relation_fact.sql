-- #1920: recompute_relation_status needs only each relation's fact key and
-- source, but read them from cmap.mention (6.2 GB) and cmap.chunk (2.3 GB) on
-- every project job. cmap.relation_fact keeps those three values and only the
-- recompute writes it (brain.versions). Writers of mention, relation and chunk
-- just note what changed in cmap.relation_fact_dirty: an append that locks no
-- existing row, so no writer can wait or deadlock because of it. A relation
-- with no kept row is simply read from its sources by the next recompute.
-- Idempotent; creating the tables reads nothing.
CREATE TABLE IF NOT EXISTS cmap.relation_fact (
  relation_id uuid PRIMARY KEY,  -- no foreign key: rows of deleted relations are swept
  from_key text NOT NULL,
  to_key text NOT NULL,
  source_id uuid NOT NULL
);
ALTER TABLE cmap.relation_fact ENABLE ROW LEVEL SECURITY;

CREATE TABLE IF NOT EXISTS cmap.relation_fact_dirty (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  mention_id uuid,
  relation_id uuid,
  chunk_id uuid
);
ALTER TABLE cmap.relation_fact_dirty ENABLE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION cmap.relation_fact_mark() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_TABLE_NAME = 'mention' THEN
    INSERT INTO cmap.relation_fact_dirty (mention_id) VALUES (NEW.id);
  ELSIF TG_TABLE_NAME = 'relation' THEN
    INSERT INTO cmap.relation_fact_dirty (relation_id) VALUES (NEW.id);
  ELSE
    INSERT INTO cmap.relation_fact_dirty (chunk_id) VALUES (NEW.id);
  END IF;
  RETURN NULL;
END
$$;

-- Created only when missing: creating or dropping a trigger locks its table,
-- and every start-up replays this file.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'relation_fact_mention'
                 AND tgrelid = 'cmap.mention'::regclass) THEN
    CREATE TRIGGER relation_fact_mention
      AFTER UPDATE OF entity_id, normalized_name, entity_type ON cmap.mention
      FOR EACH ROW
      WHEN (ROW(OLD.entity_id, OLD.normalized_name, OLD.entity_type)
            IS DISTINCT FROM ROW(NEW.entity_id, NEW.normalized_name, NEW.entity_type))
      EXECUTE FUNCTION cmap.relation_fact_mark();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'relation_fact_relation'
                 AND tgrelid = 'cmap.relation'::regclass) THEN
    CREATE TRIGGER relation_fact_relation
      AFTER UPDATE OF from_mention_id, to_mention_id, chunk_id ON cmap.relation
      FOR EACH ROW
      WHEN (ROW(OLD.from_mention_id, OLD.to_mention_id, OLD.chunk_id)
            IS DISTINCT FROM ROW(NEW.from_mention_id, NEW.to_mention_id, NEW.chunk_id))
      EXECUTE FUNCTION cmap.relation_fact_mark();
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'relation_fact_chunk'
                 AND tgrelid = 'cmap.chunk'::regclass) THEN
    CREATE TRIGGER relation_fact_chunk
      AFTER UPDATE OF source_id ON cmap.chunk
      FOR EACH ROW WHEN (OLD.source_id IS DISTINCT FROM NEW.source_id)
      EXECUTE FUNCTION cmap.relation_fact_mark();
  END IF;
END
$$;
