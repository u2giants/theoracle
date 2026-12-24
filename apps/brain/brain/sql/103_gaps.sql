-- #520 F1/F6/D4: what the Oracle does not know yet, and coverage by function.
-- Gaps are kept apart from cmap.open_question: that queue is what the interview
-- bot sends to staff, and a gap found by counting must not reach anybody by
-- itself. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.gap (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  -- kind plus what it is about; the same gap keeps its row for good.
  key text NOT NULL UNIQUE,
  kind text NOT NULL,
  question text NOT NULL CHECK (btrim(question) <> ''),
  why text NOT NULL DEFAULT '',
  function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  target_role text NOT NULL DEFAULT '',
  value_score double precision NOT NULL DEFAULT 0,
  -- What exactly is missing. A dismissed gap comes back only when this changes.
  signature text NOT NULL,
  flow_id uuid,
  entity_ids uuid[] NOT NULL DEFAULT '{}',
  -- What the question was written from. Whoever may not read all of it is not shown it.
  source_ids uuid[] NOT NULL DEFAULT '{}',
  state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'dismissed', 'filled')),
  dismissed_by uuid,
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  closed_at timestamptz
);
CREATE INDEX IF NOT EXISTS gap_open_idx ON cmap.gap (value_score DESC) WHERE state = 'open';

CREATE TABLE IF NOT EXISTS cmap.function_coverage (
  function_id uuid PRIMARY KEY REFERENCES cmap.function(id) ON DELETE CASCADE,
  score integer NOT NULL CHECK (score BETWEEN 0 AND 100),
  -- [{"key", "value" 0..1, "reason"}]
  parts jsonb NOT NULL,
  computed_at timestamptz NOT NULL DEFAULT now()
);
