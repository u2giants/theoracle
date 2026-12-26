-- #1920: relation is updated and chunk_function only grows, and the default waits
-- for 20% changed rows before autovacuum marks their pages all-visible again. An
-- index-only read of the retracted facts then visited the table for 178,000 of
-- 244,000 rows and took 41 s cold. Same values as mention (104, 159).
--
-- Start-up never waits on this: after 5 s (longer than an ordinary autovacuum
-- takes to give way) a table that is still locked is left for the log to show,
-- and the other one is still set. Set only when missing, so a replay locks
-- nothing.
DO $$
DECLARE
  target regclass;
BEGIN
  SET LOCAL lock_timeout = '5s';
  FOREACH target IN ARRAY ARRAY['cmap.relation', 'cmap.chunk_function']::regclass[] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_class WHERE oid = target
                   AND reloptions @> ARRAY['autovacuum_vacuum_scale_factor=0.02',
                                           'autovacuum_vacuum_insert_scale_factor=0.02',
                                           'autovacuum_vacuum_cost_delay=10',
                                           'autovacuum_vacuum_cost_limit=200']) THEN
      BEGIN
        EXECUTE format('ALTER TABLE %s SET (autovacuum_vacuum_scale_factor = 0.02, '
                       'autovacuum_vacuum_insert_scale_factor = 0.02, '
                       'autovacuum_vacuum_cost_delay = 10, '
                       'autovacuum_vacuum_cost_limit = 200)', target);
      EXCEPTION WHEN lock_not_available THEN
        RAISE WARNING 'autovacuum settings not set on %: it is locked', target;
      END;
    END IF;
  END LOOP;
  SET LOCAL lock_timeout TO DEFAULT;
END
$$;
