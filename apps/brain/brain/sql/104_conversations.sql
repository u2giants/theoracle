-- #520 H2/H4: what was asked, what was answered, and what is still owed an
-- answer. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.conversation (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  employee_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS cmap.conversation_turn (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  conversation_id uuid NOT NULL REFERENCES cmap.conversation(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  question text NOT NULL,
  answer_md text NOT NULL,
  answered boolean NOT NULL,
  -- What the answer cites. An answer is never repeated once a source is gone.
  source_ids uuid[] NOT NULL DEFAULT '{}',
  function_ids uuid[] NOT NULL DEFAULT '{}',
  supported_share real,
  trace_id uuid,
  -- Set when the question waits as a gap; seen_at once the asker was told.
  gap_id uuid REFERENCES cmap.gap(id) ON DELETE SET NULL,
  -- Whether it can be answered is found out per turn: rights and context differ.
  rechecked_at timestamptz,
  answerable_at timestamptz,
  seen_at timestamptz
);
CREATE INDEX IF NOT EXISTS conversation_employee_idx
  ON cmap.conversation (employee_id, created_at DESC);
CREATE INDEX IF NOT EXISTS conversation_turn_idx
  ON cmap.conversation_turn (conversation_id, created_at);
CREATE INDEX IF NOT EXISTS conversation_turn_created_idx
  ON cmap.conversation_turn (created_at DESC);
CREATE INDEX IF NOT EXISTS conversation_turn_gap_idx
  ON cmap.conversation_turn (gap_id) WHERE gap_id IS NOT NULL;
