-- #2586: what the clean-up of old table names removed, whole, so that it can be put
-- back (brain.extract.clean_table_names --undo). Nothing else reads these tables.
-- A saved row goes with its passage and its source: what is taken out for good must
-- not live on here. Idempotent; creating the tables reads nothing.
CREATE TABLE IF NOT EXISTS cmap.removed_mention (
  LIKE cmap.mention,
  source_id uuid NOT NULL REFERENCES cmap.source(id) ON DELETE CASCADE,
  removed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  FOREIGN KEY (chunk_id) REFERENCES cmap.chunk(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS removed_mention_chunk_idx ON cmap.removed_mention (chunk_id);
CREATE INDEX IF NOT EXISTS removed_mention_source_idx
  ON cmap.removed_mention (source_id, entity_id);

-- saved_chunk: a passage that held the name, so the name goes when that passage goes.
CREATE TABLE IF NOT EXISTS cmap.removed_entity (
  LIKE cmap.entity,
  source_id uuid NOT NULL REFERENCES cmap.source(id) ON DELETE CASCADE,
  saved_chunk uuid NOT NULL REFERENCES cmap.chunk(id) ON DELETE CASCADE,
  PRIMARY KEY (id)
);
CREATE INDEX IF NOT EXISTS removed_entity_chunk_idx ON cmap.removed_entity (saved_chunk);
CREATE INDEX IF NOT EXISTS removed_entity_source_idx ON cmap.removed_entity (source_id);

CREATE TABLE IF NOT EXISTS cmap.removed_entity_alias (
  LIKE cmap.entity_alias,
  source_id uuid NOT NULL REFERENCES cmap.source(id) ON DELETE CASCADE,
  saved_chunk uuid NOT NULL REFERENCES cmap.chunk(id) ON DELETE CASCADE,
  PRIMARY KEY (entity_type, normalized_name)
);
CREATE INDEX IF NOT EXISTS removed_entity_alias_chunk_idx
  ON cmap.removed_entity_alias (saved_chunk);
CREATE INDEX IF NOT EXISTS removed_entity_alias_source_idx
  ON cmap.removed_entity_alias (source_id);

CREATE TABLE IF NOT EXISTS cmap.removed_resolve_decision (
  LIKE cmap.resolve_decision,
  source_id uuid NOT NULL REFERENCES cmap.source(id) ON DELETE CASCADE,
  saved_chunk uuid NOT NULL REFERENCES cmap.chunk(id) ON DELETE CASCADE,
  PRIMARY KEY (mention_id, candidate_entity_id)
);
CREATE INDEX IF NOT EXISTS removed_resolve_decision_chunk_idx
  ON cmap.removed_resolve_decision (saved_chunk);
CREATE INDEX IF NOT EXISTS removed_resolve_decision_source_idx
  ON cmap.removed_resolve_decision (source_id);

ALTER TABLE cmap.removed_mention ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.removed_entity ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.removed_entity_alias ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.removed_resolve_decision ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.removed_mention, cmap.removed_entity, cmap.removed_entity_alias,
  cmap.removed_resolve_decision FROM PUBLIC;
