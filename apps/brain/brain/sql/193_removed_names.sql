-- #2586: what the clean-up of old table names removed, whole, so that it can be put
-- back (brain.extract.clean_table_names --undo). Nothing else reads these tables.
-- Idempotent; creating the tables reads nothing.
DO $$
DECLARE
  lock_wait text := current_setting('lock_timeout');
BEGIN
  IF to_regclass('cmap.removed_mention') IS NULL THEN
    -- The foreign keys and triggers below lock these two, and the container being
    -- replaced may still be writing: take both or none, and let go of them between
    -- two tries (as in sql/190).
    PERFORM set_config('lock_timeout', '500ms', true);
    LOOP
      BEGIN
        LOCK TABLE cmap.source, cmap.chunk IN SHARE ROW EXCLUSIVE MODE;
        EXIT;
      EXCEPTION WHEN lock_not_available OR deadlock_detected THEN
        PERFORM pg_sleep(1);
      END;
    END LOOP;
    PERFORM set_config('lock_timeout', lock_wait, true);
  END IF;
END
$$;

CREATE TABLE IF NOT EXISTS cmap.removed_mention (
  LIKE cmap.mention,
  source_id uuid NOT NULL REFERENCES cmap.source(id) ON DELETE CASCADE,
  removed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  FOREIGN KEY (chunk_id) REFERENCES cmap.chunk(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS removed_mention_chunk_idx ON cmap.removed_mention (chunk_id);
CREATE INDEX IF NOT EXISTS removed_mention_entity_idx
  ON cmap.removed_mention (entity_id, source_id);
CREATE INDEX IF NOT EXISTS removed_mention_source_idx ON cmap.removed_mention (source_id);

-- These three belong to a name, not to a file: the name may have stood in several.
CREATE TABLE IF NOT EXISTS cmap.removed_entity (LIKE cmap.entity, PRIMARY KEY (id));
CREATE TABLE IF NOT EXISTS cmap.removed_entity_alias (
  LIKE cmap.entity_alias, PRIMARY KEY (entity_type, normalized_name, entity_id)
);
CREATE INDEX IF NOT EXISTS removed_entity_alias_entity_idx
  ON cmap.removed_entity_alias (entity_id);
CREATE TABLE IF NOT EXISTS cmap.removed_resolve_decision (
  LIKE cmap.resolve_decision, PRIMARY KEY (mention_id, candidate_entity_id)
);
CREATE INDEX IF NOT EXISTS removed_resolve_decision_entity_idx
  ON cmap.removed_resolve_decision (candidate_entity_id);

ALTER TABLE cmap.removed_mention ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.removed_entity ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.removed_entity_alias ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.removed_resolve_decision ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.removed_mention, cmap.removed_entity, cmap.removed_entity_alias,
  cmap.removed_resolve_decision FROM PUBLIC;

-- Words taken out of Oracle must not live on here. Whoever closes or withdraws a file,
-- or changes a passage's text, these triggers forget what was saved from it.
CREATE OR REPLACE FUNCTION cmap.forget_removed_of_source() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  DELETE FROM cmap.removed_mention WHERE source_id = NEW.id;
  RETURN NULL;
END
$$;

CREATE OR REPLACE FUNCTION cmap.forget_removed_of_chunk() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  DELETE FROM cmap.removed_mention WHERE chunk_id = NEW.id;
  RETURN NULL;
END
$$;

-- What a saved name owes to the places just forgotten goes too: a spelling only they
-- used, the description (it may repeat their words) and the match verdicts. A name
-- with no saved place left goes whole. The undo empties the table itself: not then.
CREATE OR REPLACE FUNCTION cmap.forget_removed_names() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  names uuid[];
BEGIN
  IF current_setting('brain.undo_removed', true) = 'on' THEN
    RETURN NULL;
  END IF;
  DELETE FROM cmap.removed_resolve_decision d USING gone_rows g WHERE d.mention_id = g.id;
  SELECT array_agg(DISTINCT entity_id) INTO names FROM gone_rows WHERE entity_id IS NOT NULL;
  IF names IS NULL THEN
    RETURN NULL;
  END IF;
  DELETE FROM cmap.removed_entity e WHERE e.id = ANY(names)
    AND NOT EXISTS (SELECT 1 FROM cmap.removed_mention m WHERE m.entity_id = e.id);
  DELETE FROM cmap.removed_resolve_decision d WHERE d.candidate_entity_id = ANY(names)
    AND NOT EXISTS (SELECT 1 FROM cmap.removed_entity e WHERE e.id = d.candidate_entity_id)
    AND NOT EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = d.candidate_entity_id);
  DELETE FROM cmap.removed_entity_alias a WHERE a.entity_id = ANY(names)
    AND COALESCE(a.source, 'resolve') = 'resolve' AND NOT EXISTS (SELECT 1 FROM cmap.removed_mention m
                    WHERE m.entity_id = a.entity_id AND m.normalized_name = a.normalized_name);
  UPDATE cmap.removed_entity e SET description = NULL, described_at_count = 0,
    rewrite_sources = NULL, description_sources = NULL,
    canonical_name = CASE
      WHEN EXISTS (SELECT 1 FROM cmap.removed_mention m
                   WHERE m.entity_id = e.id AND m.surface_name = e.canonical_name)
      THEN e.canonical_name
      ELSE (SELECT mode() WITHIN GROUP (ORDER BY m.surface_name)
            FROM cmap.removed_mention m WHERE m.entity_id = e.id) END
  WHERE e.id = ANY(names);
  RETURN NULL;
END
$$;

-- Created only when missing: creating a trigger locks its table, and every start-up
-- replays this file. The indexes are for the deletion of a name: without them
-- PostgreSQL reads each of these tables whole for every name (their foreign keys).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'forget_removed_names'
                 AND tgrelid = 'cmap.removed_mention'::regclass) THEN
    CREATE TRIGGER forget_removed_of_source
      AFTER UPDATE OF retracted_at, visibility_scope ON cmap.source
      FOR EACH ROW WHEN (NEW.retracted_at IS NOT NULL OR NEW.visibility_scope <> 'workspace')
      EXECUTE FUNCTION cmap.forget_removed_of_source();
    CREATE TRIGGER forget_removed_of_chunk AFTER UPDATE OF text ON cmap.chunk
      FOR EACH ROW WHEN (OLD.text IS DISTINCT FROM NEW.text)
      EXECUTE FUNCTION cmap.forget_removed_of_chunk();
    CREATE TRIGGER forget_removed_names AFTER DELETE ON cmap.removed_mention
      REFERENCING OLD TABLE AS gone_rows
      FOR EACH STATEMENT EXECUTE FUNCTION cmap.forget_removed_names();
  END IF;
END
$$;

CREATE INDEX IF NOT EXISTS decision_record_decider_role_idx
  ON cmap.decision_record (decider_role_entity_id) WHERE decider_role_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS decision_record_decider_person_idx
  ON cmap.decision_record (decider_person_entity_id) WHERE decider_person_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS flow_step_step_entity_idx
  ON cmap.flow_step (step_entity_id) WHERE step_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS flow_step_system_entity_idx
  ON cmap.flow_step (system_entity_id) WHERE system_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS flow_step_performer_entity_idx
  ON cmap.flow_step (performer_entity_id) WHERE performer_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS party_person_entity_idx
  ON cmap.party (person_entity_id) WHERE person_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS process_flow_process_entity_idx
  ON cmap.process_flow (process_entity_id);
