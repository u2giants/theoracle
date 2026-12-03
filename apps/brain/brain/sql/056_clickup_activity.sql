-- #768: preserve observed ClickUp activity alongside the existing path sources.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'cmap.clickup_task_event'::regclass
      AND conname = 'clickup_task_event_kind_check'
  ) THEN
    ALTER TABLE cmap.clickup_task_event
      DROP CONSTRAINT IF EXISTS clickup_task_event_kind_check,
      ADD CONSTRAINT clickup_task_event_source_kind_check
        CHECK (kind IN ('webhook', 'history', 'inferred', 'activity'));
  END IF;
END $$;
