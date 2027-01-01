-- Queue rows contain references to a complete input snapshot, never message content.
CREATE OR REPLACE FUNCTION ops.job_payload_is_references(payload jsonb)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE STRICT AS $$
DECLARE
    field text;
    value jsonb;
    element jsonb;
BEGIN
    IF jsonb_typeof(payload) <> 'object' THEN RETURN false; END IF;
    FOR field, value IN SELECT * FROM jsonb_each(payload) LOOP
        CASE field
            WHEN 'evidence_id', 'revision_id', 'node_id' THEN
                IF jsonb_typeof(value) <> 'number' OR value::text !~ '^[1-9][0-9]{0,18}$'
                THEN RETURN false; END IF;
                IF value::text::numeric > 9223372036854775807 THEN RETURN false; END IF;
            WHEN 'batch_ids' THEN
                IF jsonb_typeof(value) <> 'array' THEN RETURN false; END IF;
                FOR element IN SELECT * FROM jsonb_array_elements(value) LOOP
                    IF jsonb_typeof(element) <> 'number'
                        OR element::text !~ '^[1-9][0-9]{0,18}$'
                    THEN RETURN false; END IF;
                    IF element::text::numeric > 9223372036854775807 THEN RETURN false; END IF;
                END LOOP;
            WHEN 'stage', 'work_piece_key' THEN
                IF jsonb_typeof(value) <> 'string'
                    OR value #>> '{}' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
                THEN RETURN false; END IF;
            WHEN 'mode' THEN
                IF value NOT IN ('"live"', '"backfill"', '"colab_embedding"', '"colab_reranking"')
                THEN RETURN false; END IF;
            WHEN 'cutoff_iso' THEN
                IF jsonb_typeof(value) <> 'string' OR value #>> '{}' !~
                    '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$'
                THEN RETURN false; END IF;
            ELSE RETURN false;
        END CASE;
    END LOOP;
    RETURN true;
END
$$;

CREATE TABLE IF NOT EXISTS ops.job (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    work_piece_key text NOT NULL CHECK (work_piece_key ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
    stage text NOT NULL CHECK (stage ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'),
    input_fingerprint text NOT NULL CHECK (input_fingerprint ~ '^[0-9a-f]{64}$'),
    payload_json jsonb NOT NULL DEFAULT '{}'
        CHECK (ops.job_payload_is_references(payload_json))
        CHECK (NOT payload_json ? 'stage' OR payload_json ->> 'stage' = stage)
        CHECK (NOT payload_json ? 'work_piece_key' OR payload_json ->> 'work_piece_key' = work_piece_key),
    priority_tier integer NOT NULL CHECK (priority_tier >= 0),
    deadline_urgency_score integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'leased', 'done', 'failed')),
    lease_token uuid,
    leased_at timestamptz,
    lease_expires_at timestamptz,
    CHECK (
        (status = 'leased' AND lease_token IS NOT NULL AND leased_at IS NOT NULL
            AND lease_expires_at > leased_at AND lease_expires_at IS NOT NULL
            AND lease_expires_at <= leased_at + interval '15 minutes')
        OR (status <> 'leased' AND lease_token IS NULL
            AND leased_at IS NULL AND lease_expires_at IS NULL)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS job_queued_piece ON ops.job (work_piece_key, stage)
    WHERE status = 'queued';
CREATE UNIQUE INDEX IF NOT EXISTS job_leased_piece ON ops.job (work_piece_key, stage)
    WHERE status = 'leased';
CREATE INDEX IF NOT EXISTS job_claim_order ON ops.job
    (priority_tier, deadline_urgency_score DESC, created_at, id) WHERE status IN ('queued', 'leased');

CREATE TABLE IF NOT EXISTS ops.job_completion_receipt (
    work_piece_key text NOT NULL,
    stage text NOT NULL,
    input_fingerprint text NOT NULL,
    job_id bigint NOT NULL REFERENCES ops.job (id),
    completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    model_seat text,
    host text,
    CHECK ((model_seat IS NULL) = (host IS NULL)),
    PRIMARY KEY (work_piece_key, stage, input_fingerprint)
);

CREATE TABLE IF NOT EXISTS ops.daily_spend (
    spend_day date PRIMARY KEY,
    ceiling_usd numeric NOT NULL CHECK (ceiling_usd >= 0 AND ceiling_usd < 'Infinity'),
    committed_usd numeric NOT NULL DEFAULT 0 CHECK (committed_usd >= 0),
    CHECK (committed_usd <= ceiling_usd)
);

-- A reservation is durable before dispatch. An ambiguous provider outcome stays
-- reserved until reconciled; a lease expiry never authorizes another dispatch.
CREATE TABLE IF NOT EXISTS ops.job_provider_attempt (
    request_id uuid PRIMARY KEY,
    job_id bigint NOT NULL REFERENCES ops.job (id),
    configured_seat text NOT NULL,
    spend_day date NOT NULL REFERENCES ops.daily_spend (spend_day),
    reserved_usd numeric NOT NULL CHECK (reserved_usd >= 0 AND reserved_usd < 'Infinity'),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'rejected', 'completed')),
    model_seat text,
    host text,
    CHECK ((status = 'pending' AND model_seat IS NULL AND host IS NULL)
        OR (status <> 'pending' AND model_seat IS NOT NULL AND host IS NOT NULL)),
    UNIQUE (job_id, configured_seat)
);
CREATE UNIQUE INDEX IF NOT EXISTS job_one_pending_attempt ON ops.job_provider_attempt (job_id)
    WHERE status = 'pending';

REVOKE ALL ON ops.job, ops.job_completion_receipt, ops.job_provider_attempt, ops.daily_spend
    FROM PUBLIC, oracle_ops;
