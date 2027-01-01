CREATE TABLE IF NOT EXISTS ops.event (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    activity text NOT NULL,
    occurred_at timestamptz,
    occurred_at_lower timestamptz,
    occurred_at_upper timestamptz,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    basis text NOT NULL CHECK (basis IN ('recorded', 'said', 'computed')),
    actor_node_id bigint REFERENCES ops.node(id),
    record_ref_json jsonb,
    evidence_span_id bigint REFERENCES ops.evidence_span(id) ON DELETE SET NULL,
    external_event_key text UNIQUE,
    CHECK (record_ref_json IS NOT NULL OR evidence_span_id IS NOT NULL),
    CHECK (record_ref_json IS NULL OR jsonb_typeof(record_ref_json) = 'object'),
    CHECK (occurred_at_lower <= occurred_at_upper),
    CHECK (occurred_at_lower <= occurred_at),
    CHECK (occurred_at <= occurred_at_upper)
);

CREATE TABLE IF NOT EXISTS ops.event_subject (
    event_id bigint NOT NULL REFERENCES ops.event(id) ON DELETE CASCADE,
    node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE,
    qualifier text NOT NULL DEFAULT 'subject',
    PRIMARY KEY (event_id, node_id, qualifier)
);
CREATE INDEX IF NOT EXISTS event_subject_node_idx ON ops.event_subject (node_id);
CREATE INDEX IF NOT EXISTS event_recorded_time_idx ON ops.event (occurred_at)
    WHERE basis = 'recorded' AND evidence_span_id IS NULL;
CREATE INDEX IF NOT EXISTS event_evidence_span_idx ON ops.event (evidence_span_id);

-- Erasure must also remove events that would otherwise lose their only source.
CREATE OR REPLACE FUNCTION ops.remove_span_only_events() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    DELETE FROM ops.event WHERE evidence_span_id = OLD.id AND record_ref_json IS NULL;
    RETURN OLD;
END
$$;
REVOKE ALL ON FUNCTION ops.remove_span_only_events() FROM PUBLIC, oracle_ops;
CREATE OR REPLACE TRIGGER remove_span_only_events BEFORE DELETE ON ops.evidence_span
FOR EACH ROW EXECUTE FUNCTION ops.remove_span_only_events();

CREATE TABLE IF NOT EXISTS ops.calc_run (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    calc_kind text NOT NULL,
    sql_version text NOT NULL,
    params_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    cutoff_at timestamptz NOT NULL,
    input_id_digest text NOT NULL,
    coverage_summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.finding (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    calc_run_id bigint NOT NULL REFERENCES ops.calc_run(id) ON DELETE CASCADE,
    finding_kind text NOT NULL CHECK (
        finding_kind IN ('stage_overrun_cohort', 'open_stage_overdue', 'workbook_mismatch')
    ),
    subject_node_id bigint REFERENCES ops.node(id),
    stage_name text,
    cohort_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    sample_size integer NOT NULL DEFAULT 0,
    budget_days numeric,
    median_actual_days numeric,
    iqr_days numeric,
    p_value numeric,
    bh_q_value numeric,
    total_days_lost numeric NOT NULL DEFAULT 0,
    summary text NOT NULL,
    detail_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS finding_run_idx ON ops.finding (calc_run_id, finding_kind, total_days_lost);

ALTER TABLE ops.event ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.event_subject ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.calc_run ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.finding ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS recorded_event ON ops.event;
CREATE POLICY recorded_event ON ops.event FOR SELECT TO oracle_ops
    USING (basis = 'recorded' AND evidence_span_id IS NULL AND record_ref_json IS NOT NULL);
DROP POLICY IF EXISTS recorded_event_subject ON ops.event_subject;
CREATE POLICY recorded_event_subject ON ops.event_subject FOR SELECT TO oracle_ops
    USING (EXISTS (SELECT 1 FROM ops.event WHERE id = event_id));

-- Workbook validation can depend on private workbook contents.
DROP POLICY IF EXISTS stage_calc_run ON ops.calc_run;
CREATE POLICY stage_calc_run ON ops.calc_run FOR SELECT TO oracle_ops
    USING (calc_kind = 'stage_conformance');
DROP POLICY IF EXISTS stage_finding ON ops.finding;
CREATE POLICY stage_finding ON ops.finding FOR SELECT TO oracle_ops
    USING (finding_kind <> 'workbook_mismatch' AND EXISTS (
        SELECT 1 FROM ops.calc_run WHERE id = calc_run_id
    ));

GRANT SELECT ON ops.event, ops.event_subject, ops.calc_run, ops.finding TO oracle_ops;
