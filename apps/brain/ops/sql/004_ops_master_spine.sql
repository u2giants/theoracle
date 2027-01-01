CREATE TABLE IF NOT EXISTS ops.node (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN (
        'licensor', 'property', 'style_group', 'item', 'sample_batch', 'approval_submission',
        'sales_order', 'production_po', 'order_line', 'shipment', 'customer_account',
        'vendor_factory', 'employee', 'external_contact', 'role', 'department',
        'clickup_task', 'business_rule', 'standard_term', 'stage_definition'
    )),
    display_name text NOT NULL,
    attributes_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.identifier (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    namespace text NOT NULL,
    raw_code text NOT NULL,
    normalized_code text NOT NULL,
    node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE,
    valid_from timestamptz NOT NULL DEFAULT '-infinity',
    valid_to timestamptz,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CHECK (valid_to IS NULL OR valid_from < valid_to),
    EXCLUDE USING gist (namespace WITH =, raw_code WITH =,
        tstzrange(valid_from, coalesce(valid_to, 'infinity'), '[)') WITH &&)
);
CREATE INDEX IF NOT EXISTS identifier_node_idx ON ops.identifier (node_id);
CREATE INDEX IF NOT EXISTS identifier_lookup_idx ON ops.identifier (namespace, raw_code, valid_from);

CREATE TABLE IF NOT EXISTS ops.role_assignment (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE,
    role_node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE,
    department_node_id bigint REFERENCES ops.node(id),
    valid_from timestamptz NOT NULL DEFAULT '-infinity',
    valid_to timestamptz,
    source_authority text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CHECK (valid_to IS NULL OR valid_from < valid_to),
    UNIQUE NULLS NOT DISTINCT (
        person_node_id, role_node_id, department_node_id, valid_from, source_authority
    )
);

CREATE TABLE IF NOT EXISTS ops.expectation_version (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    expectation_kind text NOT NULL,
    scope_key text NOT NULL,
    stage_name text,
    budget_days numeric,
    rule_payload_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    source_ref text,
    valid_from timestamptz NOT NULL DEFAULT '-infinity',
    valid_to timestamptz,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CHECK (valid_to IS NULL OR valid_from < valid_to),
    CHECK (expectation_kind <> 'plm.stage_duration' OR (
        stage_name IS NOT NULL AND budget_days IS NOT NULL
        AND budget_days >= 0 AND budget_days < 'Infinity'::numeric
    )),
    EXCLUDE USING gist (expectation_kind WITH =, scope_key WITH =,
        tstzrange(valid_from, coalesce(valid_to, 'infinity'), '[)') WITH &&)
);

GRANT SELECT ON ops.node, ops.identifier, ops.role_assignment, ops.expectation_version TO oracle_ops;
