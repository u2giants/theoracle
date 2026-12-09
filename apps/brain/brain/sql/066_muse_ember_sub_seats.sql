-- Split Muse Ember 1.1 sub-seats out from answer and converse (bake-off PR #1145).
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'cmap.model_seat'::regclass
      AND conname = 'model_seat_stage_check'
      AND pg_get_constraintdef(oid) LIKE '%answer_global%'
      AND pg_get_constraintdef(oid) LIKE '%interview_helper%'
      AND pg_get_constraintdef(oid) LIKE '%interview_clarify%'
  ) THEN
    ALTER TABLE cmap.model_seat DROP CONSTRAINT IF EXISTS model_seat_stage_check;
    ALTER TABLE cmap.model_seat ADD CONSTRAINT model_seat_stage_check
      CHECK (stage IN (
        'vision',
        'embed',
        'flat',
        'relations',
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
