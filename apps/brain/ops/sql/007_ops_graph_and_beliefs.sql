-- Stage 6 uses the Stage 4 spine and Stage 3 evidence, with no dependency on 006.
CREATE TABLE IF NOT EXISTS ops.edge_ontology (
    from_kind text NOT NULL,
    rel_type text NOT NULL,
    to_kind text NOT NULL,
    PRIMARY KEY (from_kind, rel_type, to_kind)
);
INSERT INTO ops.edge_ontology (from_kind, rel_type, to_kind) VALUES
    ('vendor_factory', 'SUPPLIES', 'production_po'),
    ('vendor_factory', 'SUPPLIES', 'sample_batch'),
    ('vendor_factory', 'SUPPLIES', 'item'),
    ('production_po', 'LINKED_BY_CUSTOMER_PO', 'sales_order'),
    ('order_line', 'LINKED_BY_CUSTOMER_PO', 'sales_order'),
    ('shipment', 'FULFILLS', 'sales_order'),
    ('shipment', 'FULFILLS', 'order_line'),
    ('production_po', 'FULFILLS', 'sales_order'),
    ('order_line', 'FULFILLS', 'sales_order'),
    ('business_rule', 'EXCEPTION_TO', 'business_rule'),
    ('role', 'HANDS_OFF_TO', 'role'),
    ('department', 'HANDS_OFF_TO', 'department'),
    ('stage_definition', 'HANDS_OFF_TO', 'stage_definition'),
    ('role', 'MISROUTED_TO', 'role'),
    ('clickup_task', 'MISROUTED_TO', 'role'),
    ('approval_submission', 'MISROUTED_TO', 'role')
ON CONFLICT DO NOTHING;
INSERT INTO ops.edge_ontology (from_kind, rel_type, to_kind)
SELECT kind, relation, target
FROM unnest(ARRAY['item', 'style_group', 'sample_batch', 'approval_submission',
                  'production_po', 'sales_order', 'order_line', 'shipment',
                  'clickup_task', 'stage_definition']) AS source(kind)
CROSS JOIN (VALUES ('REQUIRES_STAGE', 'stage_definition'), ('PERFORMED_BY_ROLE', 'role'),
                   ('GOVERNED_BY_RULE', 'business_rule')) AS allowed(relation, target)
ON CONFLICT DO NOTHING;
INSERT INTO ops.edge_ontology (from_kind, rel_type, to_kind)
SELECT src, relation, dst
FROM (VALUES ('stage_definition', 'stage_definition'), ('clickup_task', 'clickup_task'),
             ('sample_batch', 'item'), ('production_po', 'approval_submission'),
             ('production_po', 'sample_batch'), ('approval_submission', 'sample_batch'),
             ('item', 'approval_submission'), ('shipment', 'production_po'),
             ('shipment', 'shipment'), ('sales_order', 'shipment'),
             ('sales_order', 'production_po'), ('order_line', 'production_po'),
             ('production_po', 'production_po'), ('order_line', 'item'),
             ('sales_order', 'order_line')) AS pair(dependent, prerequisite)
CROSS JOIN (VALUES ('DEPENDS_ON'), ('BLOCKS')) AS directions(relation)
CROSS JOIN LATERAL (
    SELECT CASE WHEN relation = 'BLOCKS' THEN prerequisite ELSE dependent END AS src,
           CASE WHEN relation = 'BLOCKS' THEN dependent ELSE prerequisite END AS dst
) AS endpoints
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS ops.edge (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    from_node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE,
    rel_type text NOT NULL CHECK (rel_type IN (
        'SUPPLIES', 'REQUIRES_STAGE', 'PERFORMED_BY_ROLE', 'DEPENDS_ON', 'BLOCKS',
        'HANDS_OFF_TO', 'FULFILLS', 'LINKED_BY_CUSTOMER_PO', 'GOVERNED_BY_RULE',
        'EXCEPTION_TO', 'MISROUTED_TO'
    )),
    to_node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE,
    status text NOT NULL DEFAULT 'current' CHECK (status IN ('current', 'superseded', 'blocked')),
    stance text NOT NULL DEFAULT 'practice' CHECK (stance IN ('rule', 'practice', 'proposal', 'computed')),
    valid_from timestamptz NOT NULL DEFAULT '-infinity',
    valid_to timestamptz,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    known_to timestamptz,
    condition_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(condition_json) = 'object'),
    slack_days numeric,
    deadline_known boolean NOT NULL DEFAULT false,
    CHECK (valid_to IS NULL OR valid_from < valid_to),
    CHECK (known_to IS NULL OR recorded_at < known_to),
    CHECK (status <> 'superseded' OR known_to IS NOT NULL),
    CHECK (NOT deadline_known OR slack_days IS NOT NULL),
    CHECK (slack_days IS NULL OR (slack_days > '-Infinity'::numeric AND slack_days < 'Infinity'::numeric))
);
CREATE INDEX IF NOT EXISTS edge_fwd_current_idx ON ops.edge (from_node_id, rel_type, to_node_id)
    INCLUDE (slack_days, deadline_known, stance) WHERE status = 'current' AND valid_to IS NULL;
CREATE INDEX IF NOT EXISTS edge_rev_current_idx ON ops.edge (to_node_id, rel_type, from_node_id)
    INCLUDE (slack_days, deadline_known, stance) WHERE status = 'current' AND valid_to IS NULL;
CREATE INDEX IF NOT EXISTS edge_fwd_history_idx ON ops.edge (from_node_id, rel_type, to_node_id)
    WHERE status <> 'current' OR valid_to IS NOT NULL;
CREATE INDEX IF NOT EXISTS edge_rev_history_idx ON ops.edge (to_node_id, rel_type, from_node_id)
    WHERE status <> 'current' OR valid_to IS NOT NULL;

CREATE OR REPLACE FUNCTION ops.check_edge_ontology() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    source_kind text;
    target_kind text;
BEGIN
    -- Acquire endpoint locks in a consistent order, including for concurrent kind updates.
    PERFORM id FROM ops.node WHERE id IN (NEW.from_node_id, NEW.to_node_id) ORDER BY id FOR SHARE;
    SELECT kind INTO source_kind FROM ops.node WHERE id = NEW.from_node_id;
    SELECT kind INTO target_kind FROM ops.node WHERE id = NEW.to_node_id;
    IF NOT EXISTS (
        SELECT FROM ops.edge_ontology
        WHERE (from_kind, rel_type, to_kind) = (source_kind, NEW.rel_type, target_kind)
    ) THEN
        RAISE EXCEPTION 'disallowed edge ontology triple' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER check_edge_ontology BEFORE INSERT OR UPDATE OF from_node_id, rel_type, to_node_id
ON ops.edge FOR EACH ROW EXECUTE FUNCTION ops.check_edge_ontology();

CREATE OR REPLACE FUNCTION ops.keep_referenced_node_kind() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF EXISTS (SELECT FROM ops.edge WHERE from_node_id = OLD.id OR to_node_id = OLD.id) THEN
        RAISE EXCEPTION 'cannot change the kind of a graph endpoint' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER keep_referenced_node_kind BEFORE UPDATE OF kind ON ops.node
FOR EACH ROW WHEN (OLD.kind IS DISTINCT FROM NEW.kind) EXECUTE FUNCTION ops.keep_referenced_node_kind();

CREATE TABLE IF NOT EXISTS ops.edge_support (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    edge_id bigint NOT NULL REFERENCES ops.edge(id) ON DELETE CASCADE,
    -- Derived by the source trigger solely for the evidence revocation index.
    evidence_item_id bigint REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    evidence_span_id bigint REFERENCES ops.evidence_span(id) ON DELETE CASCADE,
    sheet_row_id bigint REFERENCES ops.sheet_row(id) ON DELETE CASCADE,
    event_id bigint REFERENCES ops.event(id) ON DELETE CASCADE,
    independence_key text NOT NULL CHECK (btrim(independence_key) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (num_nonnulls(evidence_span_id, sheet_row_id, event_id) = 1),
    UNIQUE NULLS NOT DISTINCT (edge_id, evidence_span_id, sheet_row_id, event_id)
);
CREATE INDEX IF NOT EXISTS edge_support_item_idx ON ops.edge_support (evidence_item_id, edge_id);
CREATE INDEX IF NOT EXISTS edge_support_span_idx ON ops.edge_support (evidence_span_id)
    WHERE evidence_span_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS edge_support_sheet_idx ON ops.edge_support (sheet_row_id)
    WHERE sheet_row_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS edge_support_event_idx ON ops.edge_support (event_id)
    WHERE event_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS ops.claim (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_key text NOT NULL UNIQUE,
    subject_node_id bigint REFERENCES ops.node(id) ON DELETE SET NULL,
    claim_kind text NOT NULL CHECK (claim_kind IN ('practice', 'precedent', 'policy_exception', 'recommendation_outcome')),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ops.claim_version (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_id bigint NOT NULL REFERENCES ops.claim(id) ON DELETE CASCADE,
    statement text NOT NULL CHECK (btrim(statement) <> ''),
    condition_json jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(condition_json) = 'object'),
    status text NOT NULL DEFAULT 'current' CHECK (status IN ('current', 'superseded', 'blocked')),
    valid_from timestamptz NOT NULL,
    valid_to timestamptz,
    known_from timestamptz NOT NULL DEFAULT clock_timestamp(),
    known_to timestamptz,
    replaces_claim_version_id bigint,
    correction_reason text,
    corrected_by_employee_id uuid,
    UNIQUE (claim_id, id),
    FOREIGN KEY (claim_id, replaces_claim_version_id) REFERENCES ops.claim_version(claim_id, id),
    CHECK (valid_to IS NULL OR valid_from < valid_to),
    CHECK (known_to IS NULL OR known_from < known_to),
    CHECK (status <> 'superseded' OR known_to IS NOT NULL),
    CHECK ((correction_reason IS NULL AND corrected_by_employee_id IS NULL) OR (
        correction_reason IS NOT NULL AND btrim(correction_reason) <> ''
        AND corrected_by_employee_id IS NOT NULL AND replaces_claim_version_id IS NOT NULL
    )),
    EXCLUDE USING gist (claim_id WITH =, tstzrange(valid_from, valid_to, '[)') WITH &&,
        tstzrange(known_from, known_to, '[)') WITH &&) WHERE (status <> 'blocked')
);
CREATE UNIQUE INDEX IF NOT EXISTS claim_version_replacement_idx
    ON ops.claim_version (replaces_claim_version_id) WHERE replaces_claim_version_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS ops.support_set (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    claim_version_id bigint NOT NULL REFERENCES ops.claim_version(id) ON DELETE CASCADE,
    set_label text NOT NULL,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE ops.support_set ADD COLUMN IF NOT EXISTS
    witness_count integer NOT NULL DEFAULT 1 CHECK (witness_count > 0);
CREATE INDEX IF NOT EXISTS support_set_version_idx ON ops.support_set (claim_version_id, status);
CREATE TABLE IF NOT EXISTS ops.support_set_member (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    support_set_id bigint NOT NULL REFERENCES ops.support_set(id) ON DELETE CASCADE,
    evidence_item_id bigint REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    evidence_span_id bigint REFERENCES ops.evidence_span(id) ON DELETE CASCADE,
    sheet_row_id bigint REFERENCES ops.sheet_row(id) ON DELETE CASCADE,
    event_id bigint REFERENCES ops.event(id) ON DELETE CASCADE,
    independence_key text NOT NULL CHECK (btrim(independence_key) <> ''),
    CHECK (num_nonnulls(evidence_span_id, sheet_row_id, event_id) = 1),
    UNIQUE NULLS NOT DISTINCT (support_set_id, evidence_span_id, sheet_row_id, event_id)
);
CREATE INDEX IF NOT EXISTS support_member_evidence_idx
    ON ops.support_set_member (evidence_item_id, support_set_id, independence_key);
CREATE INDEX IF NOT EXISTS support_member_key_idx
    ON ops.support_set_member (support_set_id, independence_key, evidence_item_id);
CREATE INDEX IF NOT EXISTS support_member_span_idx ON ops.support_set_member (evidence_span_id)
    WHERE evidence_span_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS support_member_sheet_idx ON ops.support_set_member (sheet_row_id)
    WHERE sheet_row_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS support_member_event_idx ON ops.support_set_member (event_id)
    WHERE event_id IS NOT NULL;

CREATE OR REPLACE FUNCTION ops.set_graph_support_evidence() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    source_span bigint := NEW.evidence_span_id;
    source_item bigint;
    recorded_event boolean;
BEGIN
    IF NEW.event_id IS NOT NULL THEN
        SELECT evidence_span_id, (basis = 'recorded' AND record_ref_json IS NOT NULL)
        INTO source_span, recorded_event FROM ops.event WHERE id = NEW.event_id;
    END IF;

    IF source_span IS NOT NULL THEN
        source_item := ops.span_evidence_id(source_span);
    ELSIF NEW.sheet_row_id IS NOT NULL THEN
        SELECT workbook_item_id INTO source_item FROM ops.sheet_row
        WHERE id = NEW.sheet_row_id AND row_status NOT IN ('mismatch', 'proposed') FOR SHARE;
    ELSIF recorded_event IS TRUE THEN
        NEW.evidence_item_id := NULL;
        RETURN NEW;
    END IF;
    IF source_item IS NULL OR NOT EXISTS (
        SELECT FROM ops.evidence_item WHERE id = source_item
        AND retracted_at IS NULL AND erased_at IS NULL AND NOT quarantined
        AND (SELECT erased_at FROM ops.evidence_revision WHERE evidence_id = source_item
             ORDER BY revision_no DESC LIMIT 1) IS NULL
    ) THEN
        RAISE EXCEPTION 'graph support requires usable source evidence' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (SELECT FROM ops.evidence_occurrence WHERE evidence_id = source_item)
       AND NOT EXISTS (
           SELECT FROM ops.evidence_occurrence WHERE evidence_id = source_item
           AND independence_key = NEW.independence_key AND usable AND revoked_at IS NULL
       ) THEN
        RAISE EXCEPTION 'graph support requires the canonical live independence key' USING ERRCODE = '23514';
    END IF;
    IF EXISTS (
        SELECT FROM ops.evidence_item WHERE id = source_item AND origin IN (
            'mail', 'teams_chat', 'teams_file', 'clickup_private_task', 'clickup_private_file'
        )
    ) AND NOT EXISTS (
        SELECT FROM ops.evidence_occurrence WHERE evidence_id = source_item AND usable AND revoked_at IS NULL
    ) THEN
        RAISE EXCEPTION 'private graph support requires a surviving copy' USING ERRCODE = '23514';
    END IF;
    IF NEW.evidence_item_id IS NOT NULL AND NEW.evidence_item_id <> source_item THEN
        RAISE EXCEPTION 'graph support item does not own the citation' USING ERRCODE = '23514';
    END IF;
    NEW.evidence_item_id := source_item;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER set_edge_support_evidence BEFORE INSERT OR UPDATE ON ops.edge_support
FOR EACH ROW EXECUTE FUNCTION ops.set_graph_support_evidence();
CREATE OR REPLACE TRIGGER set_belief_support_evidence BEFORE INSERT OR UPDATE ON ops.support_set_member
FOR EACH ROW EXECUTE FUNCTION ops.set_graph_support_evidence();

-- Service-only check for remaining support during revocation. A restricted
-- source can still be a live witness, irrespective of any employee's visibility.
CREATE OR REPLACE FUNCTION ops.live_graph_source(p_item bigint, p_span bigint, p_event bigint)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE WHEN p_item IS NULL THEN EXISTS (
        SELECT FROM ops.event WHERE id = p_event AND basis = 'recorded'
        AND evidence_span_id IS NULL AND record_ref_json IS NOT NULL
    ) ELSE EXISTS (
        SELECT FROM ops.evidence_item i WHERE i.id = p_item
        AND i.retracted_at IS NULL AND i.erased_at IS NULL AND NOT i.quarantined
        AND (SELECT r.erased_at FROM ops.evidence_revision r WHERE r.evidence_id = i.id
             ORDER BY r.revision_no DESC LIMIT 1) IS NULL
        AND (i.origin NOT IN ('mail', 'teams_chat', 'teams_file', 'clickup_private_task',
                              'clickup_private_file') OR EXISTS (
            SELECT FROM ops.evidence_occurrence o WHERE o.evidence_id = i.id
            AND o.usable AND o.revoked_at IS NULL
        ))
        AND CASE WHEN p_event IS NOT NULL THEN (
            SELECT ops.span_evidence_id(ev.evidence_span_id) = p_item FROM ops.event ev WHERE ev.id = p_event
        ) WHEN p_span IS NOT NULL THEN ops.span_evidence_id(p_span) = p_item ELSE true END
    ) END
$$;
REVOKE ALL ON FUNCTION ops.live_graph_source(bigint, bigint, bigint) FROM PUBLIC, oracle_ops;

CREATE OR REPLACE FUNCTION ops.live_support_set(p_set bigint)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT s.status = 'active' AND s.witness_count = (
        SELECT count(DISTINCT m.independence_key) FROM ops.support_set_member m
        WHERE m.support_set_id = s.id
          AND (m.sheet_row_id IS NULL OR EXISTS (
              SELECT FROM ops.sheet_row WHERE id = m.sheet_row_id AND row_status NOT IN ('mismatch', 'proposed')
          ))
          AND ops.live_graph_source(m.evidence_item_id, m.evidence_span_id, m.event_id)
    ) FROM ops.support_set s WHERE s.id = p_set
$$;
REVOKE ALL ON FUNCTION ops.live_support_set(bigint) FROM PUBLIC, oracle_ops;

CREATE TABLE IF NOT EXISTS ops.open_question (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_node_id bigint REFERENCES ops.node(id) ON DELETE SET NULL,
    question_text text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'dismissed')),
    resolved_by_claim_version_id bigint REFERENCES ops.claim_version(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS open_question_resolution_idx ON ops.open_question (resolved_by_claim_version_id)
    WHERE status = 'resolved';
CREATE TABLE IF NOT EXISTS ops.derivation_run (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    derivation_kind text NOT NULL,
    target_claim_version_id bigint REFERENCES ops.claim_version(id) ON DELETE CASCADE,
    target_edge_id bigint REFERENCES ops.edge(id) ON DELETE CASCADE,
    status text NOT NULL DEFAULT 'valid' CHECK (status IN ('valid', 'stale', 'blocked')),
    model_seat text,
    host text,
    prompt_hash text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (num_nonnulls(target_claim_version_id, target_edge_id) = 1)
);
CREATE INDEX IF NOT EXISTS derivation_target_claim_idx ON ops.derivation_run (target_claim_version_id);
CREATE INDEX IF NOT EXISTS derivation_target_edge_idx ON ops.derivation_run (target_edge_id);
CREATE TABLE IF NOT EXISTS ops.derivation_input (
    derivation_run_id bigint NOT NULL REFERENCES ops.derivation_run(id) ON DELETE CASCADE,
    evidence_item_id bigint NOT NULL REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    PRIMARY KEY (derivation_run_id, evidence_item_id)
);
CREATE INDEX IF NOT EXISTS derivation_input_item_idx ON ops.derivation_input (evidence_item_id, derivation_run_id);
CREATE TABLE IF NOT EXISTS ops.derivation_claim_input (
    derivation_run_id bigint NOT NULL REFERENCES ops.derivation_run(id) ON DELETE CASCADE,
    claim_version_id bigint NOT NULL REFERENCES ops.claim_version(id) ON DELETE CASCADE,
    PRIMARY KEY (derivation_run_id, claim_version_id)
);
CREATE INDEX IF NOT EXISTS derivation_claim_input_idx
    ON ops.derivation_claim_input (claim_version_id, derivation_run_id);

-- Resolve citations and enforce the Stage 3 predicate together. The restricted role
-- can look up only its transaction's employee, even when calling this function directly.
CREATE OR REPLACE FUNCTION ops.visible_edge_support(p_edge_id bigint, p_employee_id uuid)
RETURNS TABLE (id bigint, evidence_span_id bigint, sheet_row_id bigint, event_id bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT s.id, s.evidence_span_id, s.sheet_row_id, s.event_id
    FROM ops.edge_support s
    JOIN ops.edge e ON e.id = s.edge_id AND e.status <> 'blocked'
    LEFT JOIN ops.event ev ON ev.id = s.event_id
    WHERE s.edge_id = p_edge_id
      AND (s.sheet_row_id IS NULL OR EXISTS (
          SELECT FROM ops.sheet_row WHERE id = s.sheet_row_id AND row_status NOT IN ('mismatch', 'proposed')
      ))
      AND p_employee_id IS NOT NULL
      AND (session_user <> 'oracle_ops' AND current_setting('role') <> 'oracle_ops'
           OR p_employee_id IS NOT DISTINCT FROM nullif(current_setting('ops.employee_id', true), '')::uuid)
      AND CASE WHEN s.evidence_item_id IS NULL THEN
              ev.basis = 'recorded' AND ev.evidence_span_id IS NULL AND ev.record_ref_json IS NOT NULL
          ELSE EXISTS (
              SELECT FROM ops.evidence_access(s.evidence_item_id, p_employee_id) a
              WHERE a.usable_for_reasoning
          ) AND CASE WHEN s.event_id IS NOT NULL THEN ops.span_evidence_id(ev.evidence_span_id) = s.evidence_item_id
                     WHEN s.evidence_span_id IS NOT NULL THEN ops.span_evidence_id(s.evidence_span_id) = s.evidence_item_id
                     ELSE true END
          END
$$;
REVOKE ALL ON FUNCTION ops.visible_edge_support(bigint, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.visible_edge_support(bigint, uuid) TO oracle_ops;

ALTER TABLE ops.edge ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.edge_support ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS employee_edge ON ops.edge;
CREATE POLICY employee_edge ON ops.edge FOR SELECT TO oracle_ops USING (
    status <> 'blocked' AND EXISTS (
        SELECT FROM ops.visible_edge_support(id, nullif(current_setting('ops.employee_id', true), '')::uuid)
    )
);
DROP POLICY IF EXISTS employee_edge_support ON ops.edge_support;
CREATE POLICY employee_edge_support ON ops.edge_support FOR SELECT TO oracle_ops USING (
    EXISTS (SELECT FROM ops.edge WHERE id = edge_id)
    AND id IN (
        SELECT v.id FROM ops.visible_edge_support(edge_id, nullif(current_setting('ops.employee_id', true), '')::uuid) v
    )
);
-- Belief text and input lineage stay service-only until there is an employee-facing
-- reader that can check an entire independent support set.
REVOKE ALL ON ops.claim, ops.claim_version, ops.support_set, ops.support_set_member,
    ops.open_question, ops.derivation_run, ops.derivation_input, ops.derivation_claim_input FROM PUBLIC, oracle_ops;
GRANT SELECT ON ops.edge_ontology, ops.edge TO oracle_ops;
REVOKE SELECT ON ops.edge_support FROM oracle_ops;
GRANT SELECT (id, edge_id, evidence_span_id, sheet_row_id, event_id, created_at)
    ON ops.edge_support TO oracle_ops;
