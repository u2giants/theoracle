-- #1920: linking names updates mention, and the default waits for 20% dead rows
-- (about 2.4M) before autovacuum marks its pages all-visible again. The map load
-- then visited the table for 42% of its index rows. 2% keeps the marks fresh, at
-- a pace that leaves searches the disk (at most 8 MB a second written). Set only
-- when missing: ALTER TABLE locks the table, and every start-up replays this file.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_class WHERE oid = 'cmap.mention'::regclass
                 AND reloptions @> ARRAY['autovacuum_vacuum_scale_factor=0.02',
                                         'autovacuum_vacuum_cost_delay=10',
                                         'autovacuum_vacuum_cost_limit=200']) THEN
    ALTER TABLE cmap.mention SET (autovacuum_vacuum_scale_factor = 0.02,
                                  autovacuum_vacuum_cost_delay = 10,
                                  autovacuum_vacuum_cost_limit = 200);
  END IF;
END
$$;
