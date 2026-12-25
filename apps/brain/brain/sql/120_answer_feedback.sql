-- #520 G4: an employee says an answer is wrong. The complaint itself is an
-- ordinary correction note, reviewed where every correction is; this table
-- ties it to the facts it says are wrong. Idempotent.
ALTER TABLE cmap.conversation_turn
  -- One list of cmap.relation ids per citation, in the order shown.
  ADD COLUMN IF NOT EXISTS cited_facts jsonb NOT NULL DEFAULT '[]';

CREATE TABLE IF NOT EXISTS cmap.answer_feedback (
  -- One per person and answer: saying it again replaces the first.
  turn_id uuid NOT NULL,
  employee_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('wrong', 'out_of_date', 'incomplete')),
  question text NOT NULL,
  note_id uuid NOT NULL REFERENCES cmap.correction_note(id) ON DELETE CASCADE,
  relation_ids uuid[] NOT NULL DEFAULT '{}',
  -- Those of them that describe this employee's own work.
  own_relation_ids uuid[] NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (turn_id, employee_id)
);
CREATE INDEX IF NOT EXISTS answer_feedback_note_idx ON cmap.answer_feedback (note_id);
