-- Second model for uploaded-document relations (extract/pair_relations.py, bake-off 2026-12-22).
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'cmap.model_seat'::regclass
      AND conname = 'model_seat_stage_check'
      AND pg_get_constraintdef(oid) LIKE '%relations_second%'
  ) THEN
    ALTER TABLE cmap.model_seat DROP CONSTRAINT IF EXISTS model_seat_stage_check;
    ALTER TABLE cmap.model_seat ADD CONSTRAINT model_seat_stage_check
      CHECK (stage IN (
        'vision',
        'embed',
        'flat',
        'relations',
        'relations_second',
        'relations_messages',
        'resolve',
        'process',
        'reports',
        'answer',
        'answer_global',
        'recommend',
        'grade',
        'contradictions',
        'converse',
        'interview_helper',
        'interview_clarify',
        'intake_gate'
      ));
  END IF;
END $$;
