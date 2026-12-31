-- #1920: each function_assign job recounted every source's and name's
-- departments from all chunks and mentions (9 GB read and 84 s for the names
-- alone), beside live questions. These triggers note what a write changed, and
-- the job recounts only that (brain.function_assign). An append locks no
-- existing row, so no writer can wait or deadlock because of it. A row with
-- neither a target nor a chunk means "everything": it is added here once, so
-- the first job after this file recounts in full.
-- Idempotent; creating the table and triggers reads nothing.
CREATE TABLE IF NOT EXISTS cmap.rollup_change (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  -- 'source': recount this source (or the chunk's).
  -- 'entity_added': the chunk's departments were added to the name (or to the
  -- chunk's names), which can only raise their weights.
  -- 'entity_lost': this department and weight left the name (or the chunk's
  -- names). Nothing changes unless it was as strong as the stored weight.
  -- 'entity': recount this name from all its mentions.
  kind text NOT NULL CHECK (kind IN ('source', 'entity', 'entity_added', 'entity_lost')),
  target uuid,
  chunk_id uuid,
  function_id uuid,
  weight real
);

CREATE OR REPLACE FUNCTION cmap.rollup_mark_mention() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO cmap.rollup_change (kind, target, chunk_id)
    SELECT DISTINCT 'entity_added', entity_id, chunk_id FROM new_rows
    WHERE entity_id IS NOT NULL;
  ELSE
    WITH moved AS MATERIALIZED (
      SELECT o.entity_id AS was, n.entity_id AS is_now,
             o.chunk_id AS was_chunk, n.chunk_id
      FROM old_rows o JOIN new_rows n USING (id)
      WHERE o.entity_id IS DISTINCT FROM n.entity_id
         OR o.chunk_id IS DISTINCT FROM n.chunk_id
    ), lost AS (
      INSERT INTO cmap.rollup_change (kind, target, function_id, weight)
      SELECT 'entity_lost', m.was, cf.function_id, max(cf.weight)
      FROM moved m JOIN cmap.chunk_function cf ON cf.chunk_id = m.was_chunk
      WHERE m.was IS NOT NULL
      GROUP BY m.was, cf.function_id
    )
    INSERT INTO cmap.rollup_change (kind, target, chunk_id)
    SELECT DISTINCT 'entity_added', is_now, chunk_id FROM moved WHERE is_now IS NOT NULL;
  END IF;
  RETURN NULL;
END
$$;

-- Removals are noted row by row and before the row goes: when a whole chunk is
-- removed, whichever of its mentions and departments goes first still sees the
-- other.
CREATE OR REPLACE FUNCTION cmap.rollup_mark_mention_removed() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO cmap.rollup_change (kind, target, function_id, weight)
  SELECT 'entity_lost', OLD.entity_id, function_id, weight
  FROM cmap.chunk_function WHERE chunk_id = OLD.chunk_id;
  RETURN OLD;
END
$$;

CREATE OR REPLACE FUNCTION cmap.rollup_mark_chunk_function_removed() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO cmap.rollup_change (kind, chunk_id) VALUES ('source', OLD.chunk_id);
  -- For the names linked now, and (by the chunk) for a name whose link was
  -- still open during this write.
  INSERT INTO cmap.rollup_change (kind, chunk_id, function_id, weight)
  VALUES ('entity_lost', OLD.chunk_id, OLD.function_id, OLD.weight);
  INSERT INTO cmap.rollup_change (kind, target, function_id, weight)
  SELECT DISTINCT 'entity_lost', entity_id, OLD.function_id, OLD.weight
  FROM cmap.mention WHERE chunk_id = OLD.chunk_id AND entity_id IS NOT NULL;
  IF TG_OP = 'UPDATE' THEN
    RETURN NEW;
  END IF;
  RETURN OLD;
END
$$;

-- Notes the passage, not what it belongs to: its source and names are looked
-- up when the job runs, so a name linked while this write was still open is
-- not missed.
CREATE OR REPLACE FUNCTION cmap.rollup_mark_chunk_function() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO cmap.rollup_change (kind, chunk_id)
  SELECT k.kind, r.chunk_id
  FROM (SELECT DISTINCT chunk_id FROM new_rows) r
  CROSS JOIN (VALUES ('source'), ('entity_added')) k(kind);
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION cmap.rollup_mark_chunk() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO cmap.rollup_change (kind, target) VALUES ('source', OLD.source_id);
  IF TG_OP = 'UPDATE' THEN
    INSERT INTO cmap.rollup_change (kind, target) VALUES ('source', NEW.source_id);
  END IF;
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION cmap.rollup_mark_source() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  -- A new source with no chunk still gets the company-wide department.
  INSERT INTO cmap.rollup_change (kind, target) VALUES ('source', NEW.id);
  RETURN NULL;
END
$$;

-- Rows of the two roll-up tables written by anyone but the roll-up itself (an
-- admin choice, a merge of two names) are recounted too.
CREATE OR REPLACE FUNCTION cmap.rollup_mark_source_function() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF current_setting('brain.rollup', true) = 'on' THEN
    RETURN NULL;
  END IF;
  INSERT INTO cmap.rollup_change (kind, target)
  SELECT DISTINCT 'source', source_id FROM changed_rows;
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION cmap.rollup_mark_entity_function() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF current_setting('brain.rollup', true) = 'on' THEN
    RETURN NULL;
  END IF;
  INSERT INTO cmap.rollup_change (kind, target)
  SELECT DISTINCT 'entity', entity_id FROM changed_rows;
  RETURN NULL;
END
$$;

-- Created only when missing: creating or dropping a trigger locks its table,
-- and every start-up replays this file.
DO $$
DECLARE
  t record;
  lock_wait text := current_setting('lock_timeout');
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'rollup_mention_insert'
                 AND tgrelid = 'cmap.mention'::regclass) THEN
    -- A job of the container being replaced may still be writing. Take every
    -- table or none: give up before the deadlock check (1 s) would end that
    -- job, let go of all of them and try again. The start-up's statement limit
    -- (15 min) bounds this; past it the old container keeps serving.
    PERFORM set_config('lock_timeout', '500ms', true);
    LOOP
      BEGIN
        LOCK TABLE cmap.source, cmap.chunk, cmap.mention, cmap.chunk_function,
          cmap.source_function, cmap.entity_function IN SHARE ROW EXCLUSIVE MODE;
        EXIT;
      EXCEPTION WHEN lock_not_available OR deadlock_detected THEN
        PERFORM pg_sleep(1);
      END;
    END LOOP;
    PERFORM set_config('lock_timeout', lock_wait, true);
    ALTER TABLE cmap.rollup_change ENABLE ROW LEVEL SECURITY;

    CREATE TRIGGER rollup_mention_insert AFTER INSERT ON cmap.mention
      REFERENCING NEW TABLE AS new_rows
      FOR EACH STATEMENT EXECUTE FUNCTION cmap.rollup_mark_mention();
    CREATE TRIGGER rollup_mention_update AFTER UPDATE ON cmap.mention
      REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
      FOR EACH STATEMENT EXECUTE FUNCTION cmap.rollup_mark_mention();
    CREATE TRIGGER rollup_mention_delete BEFORE DELETE ON cmap.mention
      FOR EACH ROW WHEN (OLD.entity_id IS NOT NULL)
      EXECUTE FUNCTION cmap.rollup_mark_mention_removed();

    CREATE TRIGGER rollup_chunk_function_insert AFTER INSERT ON cmap.chunk_function
      REFERENCING NEW TABLE AS new_rows
      FOR EACH STATEMENT EXECUTE FUNCTION cmap.rollup_mark_chunk_function();
    CREATE TRIGGER rollup_chunk_function_update AFTER UPDATE ON cmap.chunk_function
      REFERENCING NEW TABLE AS new_rows
      FOR EACH STATEMENT EXECUTE FUNCTION cmap.rollup_mark_chunk_function();
    CREATE TRIGGER rollup_chunk_function_removed
      BEFORE UPDATE OR DELETE ON cmap.chunk_function
      FOR EACH ROW EXECUTE FUNCTION cmap.rollup_mark_chunk_function_removed();

    CREATE TRIGGER rollup_chunk_delete AFTER DELETE ON cmap.chunk
      FOR EACH ROW EXECUTE FUNCTION cmap.rollup_mark_chunk();
    CREATE TRIGGER rollup_chunk_update AFTER UPDATE OF source_id ON cmap.chunk
      FOR EACH ROW WHEN (OLD.source_id IS DISTINCT FROM NEW.source_id)
      EXECUTE FUNCTION cmap.rollup_mark_chunk();
    CREATE TRIGGER rollup_source_insert AFTER INSERT ON cmap.source
      FOR EACH ROW EXECUTE FUNCTION cmap.rollup_mark_source();

    FOR t IN SELECT * FROM (VALUES ('source_function'), ('entity_function')) v(name) LOOP
      EXECUTE format(
        'CREATE TRIGGER rollup_%1$s_insert AFTER INSERT ON cmap.%1$s '
        'REFERENCING NEW TABLE AS changed_rows '
        'FOR EACH STATEMENT EXECUTE FUNCTION cmap.rollup_mark_%1$s()', t.name);
      EXECUTE format(
        'CREATE TRIGGER rollup_%1$s_update AFTER UPDATE ON cmap.%1$s '
        'REFERENCING NEW TABLE AS changed_rows '
        'FOR EACH STATEMENT EXECUTE FUNCTION cmap.rollup_mark_%1$s()', t.name);
      EXECUTE format(
        'CREATE TRIGGER rollup_%1$s_delete AFTER DELETE ON cmap.%1$s '
        'REFERENCING OLD TABLE AS changed_rows '
        'FOR EACH STATEMENT EXECUTE FUNCTION cmap.rollup_mark_%1$s()', t.name);
    END LOOP;

    INSERT INTO cmap.rollup_change (kind) VALUES ('source'), ('entity');
  END IF;
END
$$;
