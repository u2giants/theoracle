CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE SCHEMA IF NOT EXISTS ops;
REVOKE ALL ON SCHEMA ops FROM PUBLIC;
CREATE TABLE IF NOT EXISTS ops.schema_file (
    name text PRIMARY KEY,
    sha256 text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now(),
    elapsed_ms bigint NOT NULL
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'oracle_ops') THEN
        CREATE ROLE oracle_ops NOLOGIN;
    END IF;
END
$$;
ALTER ROLE oracle_ops NOLOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS;
GRANT USAGE, CREATE ON SCHEMA ops TO oracle_ops;
ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT SELECT ON TABLES TO oracle_ops;
ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT USAGE ON SEQUENCES TO oracle_ops;
ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT EXECUTE ON FUNCTIONS TO oracle_ops;
REVOKE ALL ON ops.schema_file FROM oracle_ops;

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['employees', 'employee_identities', 'employee_directory_roles']
    LOOP
        IF to_regclass(format('public.%I', relation)) IS NOT NULL THEN
            EXECUTE format('GRANT SELECT ON public.%I TO oracle_ops', relation);
        END IF;
    END LOOP;

    FOREACH relation IN ARRAY ARRAY[
        'mention', 'entity', 'entity_alias', 'relation', 'community', 'contradiction',
        'process_flow', 'flow_step', 'intake_item'
    ]
    LOOP
        IF to_regclass(format('cmap.%I', relation)) IS NOT NULL THEN
            EXECUTE format('REVOKE ALL ON cmap.%I FROM oracle_ops, PUBLIC', relation);
            IF has_table_privilege('oracle_ops', format('cmap.%I', relation), 'SELECT')
               OR has_any_column_privilege('oracle_ops', format('cmap.%I', relation), 'SELECT')
            THEN
                RAISE EXCEPTION 'oracle_ops retains indirect read access to cmap.%', relation;
            END IF;
        END IF;
    END LOOP;

    IF to_regclass('cmap.intake_item') IS NOT NULL THEN
        -- Identifiers and capture times only; provider JSON and message text remain private.
        CREATE OR REPLACE VIEW ops.v_raw_intake WITH (security_barrier = true) AS
        SELECT id, origin, sent_at, collected_at FROM cmap.intake_item;
        GRANT SELECT ON ops.v_raw_intake TO oracle_ops;
    END IF;
END
$$;
