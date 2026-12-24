-- #1920: the default waits for 20% new rows (about 1.75M) before autovacuum
-- marks mention pages all-visible, so an index-only read of this table still
-- visits it. 2% keeps those marks fresh. Set only when missing: ALTER TABLE
-- locks the table, and every start-up replays this file.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_class WHERE oid = 'cmap.mention'::regclass
                 AND reloptions @> ARRAY['autovacuum_vacuum_insert_scale_factor=0.02']) THEN
    ALTER TABLE cmap.mention SET (autovacuum_vacuum_insert_scale_factor = 0.02);
  END IF;
END
$$;
