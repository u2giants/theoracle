-- #768 gap 6: per-item DesignFlow licensing records (read-only from the shared
-- company database) write process events with origin 'designflow_licensing'.
-- Additive: widens the allowed origins; no existing row changes.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                 WHERE conrelid = 'cmap.process_event'::regclass
                   AND conname = 'process_event_origin_check'
                   AND pg_get_constraintdef(oid) LIKE '%designflow_licensing%') THEN
    ALTER TABLE cmap.process_event DROP CONSTRAINT IF EXISTS process_event_origin_check;
    ALTER TABLE cmap.process_event ADD CONSTRAINT process_event_origin_check
      CHECK (origin IN ('clickup','csv_export','order_history','designflow_licensing'));
  END IF;
END $$;
