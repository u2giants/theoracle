-- #768: a notice sent again and again is one standing rule, not a decision a copy.
-- The rule keeps its own id, because the passage it is quoted from can be read
-- again or withdrawn. What people see is one cmap.decision_record of kind 'rule',
-- always quoted from a message everybody may open (extract/standing_rules.py).
-- Idempotent.
DO $$ BEGIN
  IF position('''rule''' IN (SELECT pg_get_constraintdef(oid) FROM pg_constraint
      WHERE conrelid = 'cmap.decision_record'::regclass
        AND conname = 'decision_record_kind_check')) = 0 THEN
    ALTER TABLE cmap.decision_record DROP CONSTRAINT decision_record_kind_check;
    ALTER TABLE cmap.decision_record ADD CONSTRAINT decision_record_kind_check
      CHECK (kind IN ('decision','approval','exception','override','rule'));
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS cmap.standing_rule (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now()
);

-- The wordings that count as the rule. No rule: looked at, and not one.
CREATE TABLE IF NOT EXISTS cmap.standing_rule_text (
  words text PRIMARY KEY CHECK (btrim(words) <> ''),
  rule_id uuid REFERENCES cmap.standing_rule(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- One row per rule and passage. Dates and counts are read from it, only over
-- the sources the reader may open.
CREATE TABLE IF NOT EXISTS cmap.decision_repeat (
  rule_id uuid NOT NULL REFERENCES cmap.standing_rule(id) ON DELETE CASCADE,
  chunk_id uuid NOT NULL,
  source_id uuid NOT NULL,
  quote text NOT NULL,
  seen_at timestamptz,
  seen_at_precision text NOT NULL DEFAULT 'date_only'
    CHECK (seen_at_precision IN ('timestamp','date_only')),
  PRIMARY KEY (rule_id, chunk_id),
  FOREIGN KEY (chunk_id, source_id) REFERENCES cmap.chunk(id, source_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS decision_repeat_chunk_idx
  ON cmap.decision_repeat (chunk_id, source_id);

-- On the rule's own record, and later on the old copies it replaces.
ALTER TABLE cmap.decision_record ADD COLUMN IF NOT EXISTS standing_rule_id uuid
  REFERENCES cmap.standing_rule(id) ON DELETE SET NULL;
CREATE UNIQUE INDEX IF NOT EXISTS decision_record_rule_idx
  ON cmap.decision_record (standing_rule_id) WHERE kind = 'rule';

ALTER TABLE cmap.standing_rule ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.standing_rule_text ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.decision_repeat ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.standing_rule, cmap.standing_rule_text, cmap.decision_repeat FROM PUBLIC;
