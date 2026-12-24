-- #520 G4: an employee says an answer is wrong. The complaint itself is an
-- ordinary correction note, reviewed where every correction is; this table
-- ties it to the passages the answer rested on. Idempotent.
ALTER TABLE cmap.conversation_turn
  ADD COLUMN IF NOT EXISTS chunk_ids uuid[] NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS cmap.answer_feedback (
  -- One per person and answer: saying it again replaces the first.
  turn_id uuid NOT NULL,
  employee_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('wrong', 'out_of_date', 'incomplete')),
  question text NOT NULL,
  note_id uuid NOT NULL REFERENCES cmap.correction_note(id) ON DELETE CASCADE,
  chunk_ids uuid[] NOT NULL DEFAULT '{}',
  -- The passages that describe this employee's own work.
  own_chunk_ids uuid[] NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (turn_id, employee_id)
);
CREATE INDEX IF NOT EXISTS answer_feedback_chunk_idx
  ON cmap.answer_feedback USING gin (chunk_ids);
CREATE INDEX IF NOT EXISTS answer_feedback_note_idx ON cmap.answer_feedback (note_id);
