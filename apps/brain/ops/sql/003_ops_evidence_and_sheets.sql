CREATE TABLE IF NOT EXISTS ops.evidence_span (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    evidence_id bigint NOT NULL REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    revision_id bigint NOT NULL,
    span_index integer NOT NULL CHECK (span_index >= 0),
    byte_start integer NOT NULL CHECK (byte_start >= 0),
    byte_end integer NOT NULL CHECK (byte_end > byte_start),
    span_text text,
    said_by text,
    relayed_by text,
    said_at timestamptz,
    has_private_cut boolean NOT NULL DEFAULT false,
    fts tsvector GENERATED ALWAYS AS (to_tsvector('pg_catalog.simple', coalesce(span_text, ''))) STORED,
    embedding public.halfvec(1024),
    FOREIGN KEY (evidence_id, revision_id) REFERENCES ops.evidence_revision(evidence_id, id)
        ON DELETE CASCADE,
    UNIQUE (revision_id, span_index)
);
CREATE INDEX IF NOT EXISTS evidence_span_evidence_idx ON ops.evidence_span (evidence_id);
CREATE INDEX IF NOT EXISTS evidence_span_fts_idx ON ops.evidence_span USING gin (fts);
CREATE INDEX IF NOT EXISTS evidence_span_embedding_idx ON ops.evidence_span
    USING hnsw (embedding public.halfvec_cosine_ops);

CREATE TABLE IF NOT EXISTS ops.coverage_window (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    connector text NOT NULL,
    scope_key text NOT NULL,
    window_start timestamptz NOT NULL,
    window_end timestamptz NOT NULL CHECK (window_end > window_start),
    upstream_count integer CHECK (upstream_count >= 0),
    held_count integer NOT NULL DEFAULT 0 CHECK (held_count >= 0),
    measured_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (connector, scope_key, window_start, window_end)
);
CREATE TABLE IF NOT EXISTS ops.sheet_row (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workbook_item_id bigint NOT NULL REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    sheet_name text NOT NULL,
    row_num integer NOT NULL CHECK (row_num > 0),
    headers_json jsonb NOT NULL,
    typed_cells_json jsonb NOT NULL,
    origin_system text,
    as_of_date date,
    row_status text NOT NULL DEFAULT 'unverified'
        CHECK (row_status IN ('proposed', 'final', 'unverified', 'mismatch')),
    UNIQUE (workbook_item_id, sheet_name, row_num)
);

-- Span references must resolve even when the employee cannot see the raw span.
CREATE OR REPLACE FUNCTION ops.span_evidence_id(p_span_id bigint) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT s.evidence_id FROM ops.evidence_span s
    JOIN ops.evidence_revision r ON r.id = s.revision_id
    WHERE s.id = p_span_id AND r.erased_at IS NULL
$$;
REVOKE ALL ON FUNCTION ops.span_evidence_id(bigint) FROM PUBLIC;

CREATE OR REPLACE FUNCTION ops.erase_revision_spans() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.erased_at IS NOT NULL THEN
        DELETE FROM ops.evidence_span WHERE revision_id = NEW.id;
    END IF;
    UPDATE ops.privacy_state SET rights_version = rights_version + 1 WHERE singleton;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION ops.erase_revision_spans() FROM PUBLIC, oracle_ops;
CREATE OR REPLACE TRIGGER evidence_revision_erasure
AFTER UPDATE ON ops.evidence_revision FOR EACH ROW
WHEN (OLD.erased_at IS DISTINCT FROM NEW.erased_at)
EXECUTE FUNCTION ops.erase_revision_spans();
CREATE OR REPLACE TRIGGER evidence_revision_deleted
AFTER DELETE OR TRUNCATE ON ops.evidence_revision FOR EACH STATEMENT
EXECUTE FUNCTION ops.bump_rights_version();
CREATE OR REPLACE TRIGGER evidence_span_deleted
AFTER DELETE OR TRUNCATE ON ops.evidence_span FOR EACH STATEMENT
EXECUTE FUNCTION ops.bump_rights_version();

ALTER TABLE ops.evidence_revision ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS employee_revision ON ops.evidence_revision;
CREATE POLICY employee_revision ON ops.evidence_revision FOR SELECT TO oracle_ops USING (
    erased_at IS NULL AND (SELECT raw_display_allowed FROM ops.evidence_access(
        evidence_id, nullif(current_setting('ops.employee_id', true), '')::uuid
    ))
);
ALTER TABLE ops.evidence_span ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS employee_span ON ops.evidence_span;
CREATE POLICY employee_span ON ops.evidence_span FOR SELECT TO oracle_ops USING (
    (SELECT raw_display_allowed FROM ops.evidence_access(
        evidence_id, nullif(current_setting('ops.employee_id', true), '')::uuid
    ))
);
ALTER TABLE ops.sheet_row ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS employee_sheet_row ON ops.sheet_row;
CREATE POLICY employee_sheet_row ON ops.sheet_row FOR SELECT TO oracle_ops USING (
    (SELECT raw_display_allowed FROM ops.evidence_access(
        workbook_item_id, nullif(current_setting('ops.employee_id', true), '')::uuid
    ))
);
ALTER TABLE ops.coverage_window ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ops.coverage_window FROM oracle_ops;
GRANT SELECT ON ops.evidence_revision, ops.evidence_span, ops.sheet_row TO oracle_ops;
