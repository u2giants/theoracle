CREATE TABLE IF NOT EXISTS ops.query_trace (
    id uuid PRIMARY KEY,
    employee_id uuid NOT NULL,
    evidence_ids bigint[] NOT NULL,
    retrieval_ms integer NOT NULL CHECK (retrieval_ms >= 0),
    total_ms integer NOT NULL CHECK (total_ms >= retrieval_ms),
    model_seat text CHECK (model_seat ~ '^[a-z][a-z0-9_]{0,63}$'),
    token_cost_usd numeric NOT NULL CHECK (token_cost_usd >= 0),
    rights_version bigint NOT NULL,
    abstention_code text CHECK (abstention_code IN (
        'not_recorded', 'not_collected_in_coverage', 'search_timed_out',
        'withheld_no_existence_leak'
    ))
);
ALTER TABLE ops.query_trace ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ops.query_trace FROM PUBLIC, oracle_ops;
