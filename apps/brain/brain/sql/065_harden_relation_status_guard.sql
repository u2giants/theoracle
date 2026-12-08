-- #1076: pin search_path on cmap.relation_status_guard() while preserving signature, owner, and invoker rights.
CREATE OR REPLACE FUNCTION cmap.relation_status_guard()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF pg_catalog.current_setting('cmap.status_recompute', true) IS DISTINCT FROM 'on' THEN
    RAISE EXCEPTION
      'cmap.relation.status is computed by brain.versions.recompute_relation_status and cannot be hand-set';
  END IF;
  RETURN NEW;
END
$$;
