CREATE TABLE IF NOT EXISTS ops.triage_result (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    evidence_id bigint NOT NULL REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    revision_id bigint NOT NULL,
    private_talk_verdict text NOT NULL CHECK (private_talk_verdict IN ('yes', 'no', 'uncertain')),
    needs_span_cut boolean NOT NULL,
    is_operations boolean NOT NULL,
    business_domain text NOT NULL,
    is_automated_alert boolean NOT NULL DEFAULT false,
    reading_tier text NOT NULL CHECK (reading_tier IN ('deep', 'light_index', 'quarantined')),
    model_seat text NOT NULL,
    host text NOT NULL,
    prompt_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (evidence_id, revision_id) REFERENCES ops.evidence_revision(evidence_id, id)
        ON DELETE CASCADE,
    UNIQUE (evidence_id, revision_id),
    CHECK (needs_span_cut = (private_talk_verdict <> 'no')),
    CHECK (needs_span_cut = (reading_tier = 'quarantined'))
);

CREATE TABLE IF NOT EXISTS ops.observation (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    evidence_id bigint NOT NULL REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    evidence_span_id bigint NOT NULL REFERENCES ops.evidence_span(id) ON DELETE CASCADE,
    revision_id bigint NOT NULL,
    conversation_key text NOT NULL,
    clause_index integer NOT NULL DEFAULT 0 CHECK (clause_index >= 0),
    kind text NOT NULL CHECK (kind IN (
        'request_opened', 'request_answered', 'promise_made', 'change_requested',
        'decision_made', 'blocker_reported'
    )),
    target_request_key text NOT NULL DEFAULT 'unclear',
    request_key text,
    asker_node_id bigint REFERENCES ops.node(id),
    asked_node_id bigint REFERENCES ops.node(id),
    expected_role_node_id bigint REFERENCES ops.node(id),
    why_job_needs_it text,
    promised_due_at timestamptz,
    said_at timestamptz NOT NULL,
    condition_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    context_span_ids bigint[] NOT NULL DEFAULT '{}',
    model_seat text NOT NULL,
    host text NOT NULL,
    prompt_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (evidence_id, revision_id) REFERENCES ops.evidence_revision(evidence_id, id)
        ON DELETE CASCADE,
    CHECK ((kind = 'request_opened') = (request_key IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS observation_conversation_idx
    ON ops.observation (conversation_key, said_at, id);
-- Keep the old read for audit when a fresh read replaces revoked context.
ALTER TABLE ops.observation ADD COLUMN IF NOT EXISTS previous_read_id bigint NOT NULL DEFAULT 0;
ALTER TABLE ops.observation DROP CONSTRAINT IF EXISTS
    observation_evidence_span_id_clause_index_kind_target_reque_key;
DROP INDEX IF EXISTS ops.observation_opening_key_idx;
CREATE UNIQUE INDEX IF NOT EXISTS observation_read_idx ON ops.observation
    (evidence_span_id, clause_index, kind, target_request_key, previous_read_id);
CREATE UNIQUE INDEX IF NOT EXISTS observation_opening_read_idx ON ops.observation
    (request_key, previous_read_id)
    WHERE request_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS observation_previous_read_idx ON ops.observation (previous_read_id);

CREATE TABLE IF NOT EXISTS ops.observation_subject (
    observation_id bigint NOT NULL REFERENCES ops.observation(id) ON DELETE CASCADE,
    node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE,
    matched_code text NOT NULL,
    PRIMARY KEY (observation_id, node_id)
);

CREATE TABLE IF NOT EXISTS ops.link_candidate (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    observation_id bigint NOT NULL REFERENCES ops.observation(id) ON DELETE CASCADE,
    candidate_node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE,
    confidence numeric NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    status text NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'undecided', 'confirmed', 'rejected')),
    rationale text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (observation_id, candidate_node_id)
);

CREATE TABLE IF NOT EXISTS ops.obligation_state (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_key text NOT NULL UNIQUE,
    conversation_key text NOT NULL,
    opening_observation_id bigint NOT NULL REFERENCES ops.observation(id) ON DELETE CASCADE,
    asker_node_id bigint REFERENCES ops.node(id),
    asked_node_id bigint REFERENCES ops.node(id),
    owner_role_node_id bigint REFERENCES ops.node(id),
    role_fit text NOT NULL CHECK (role_fit IN ('match', 'mismatch', 'unclear')),
    opened_at timestamptz NOT NULL,
    due_at timestamptz,
    waiting_on_node_id bigint REFERENCES ops.node(id),
    state text NOT NULL CHECK (state IN ('open_in_held_evidence', 'answered', 'superseded', 'unclear')),
    closed_by_observation_id bigint REFERENCES ops.observation(id) ON DELETE SET NULL,
    confirmed_subject_node_ids bigint[] NOT NULL DEFAULT '{}',
    candidate_link_count integer NOT NULL DEFAULT 0 CHECK (candidate_link_count >= 0),
    blind_verified boolean NOT NULL DEFAULT false,
    alert_suppressed_reason text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.work_case (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_node_id bigint NOT NULL REFERENCES ops.node(id) ON DELETE CASCADE UNIQUE,
    timeline_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    open_obligation_count integer NOT NULL DEFAULT 0,
    excluded_candidate_count integer NOT NULL DEFAULT 0,
    rebuilt_at timestamptz NOT NULL DEFAULT now()
);

-- A worker may reason about private sources after triage. The employee-facing
-- role does not get these model outputs or aggregates, which can mix sources.
ALTER TABLE ops.triage_result ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.observation ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.observation_subject ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.link_candidate ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.obligation_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.work_case ENABLE ROW LEVEL SECURITY;
GRANT SELECT ON ops.triage_result, ops.observation, ops.observation_subject,
    ops.link_candidate, ops.obligation_state, ops.work_case TO oracle_ops;

CREATE OR REPLACE VIEW ops.readable_obligation_span WITH (security_invoker = true) AS
    SELECT s.* FROM ops.evidence_span s
    JOIN ops.evidence_revision r ON (r.evidence_id, r.id) = (s.evidence_id, s.revision_id)
    JOIN ops.triage_result t ON (t.evidence_id, t.revision_id) = (s.evidence_id, s.revision_id)
    CROSS JOIN LATERAL ops.evidence_access(s.evidence_id, NULL) a
    WHERE a.usable_for_reasoning AND r.erased_at IS NULL AND s.span_text IS NOT NULL
      AND NOT t.needs_span_cut
      AND NOT EXISTS (
          SELECT 1 FROM ops.evidence_revision newer
          WHERE newer.evidence_id = r.evidence_id AND newer.revision_no > r.revision_no
      );

CREATE OR REPLACE VIEW ops.readable_observation WITH (security_invoker = true) AS
    SELECT o.* FROM ops.observation o
    JOIN ops.readable_obligation_span s ON (s.id, s.evidence_id, s.revision_id) =
        (o.evidence_span_id, o.evidence_id, o.revision_id)
    WHERE NOT EXISTS (SELECT FROM ops.observation newer WHERE newer.previous_read_id = o.id)
      AND NOT EXISTS (
        SELECT 1 FROM unnest(o.context_span_ids) AS dependency(span_id)
        WHERE NOT EXISTS (
            SELECT 1 FROM ops.readable_obligation_span c WHERE c.id = dependency.span_id
        )
    );
REVOKE ALL ON ops.readable_obligation_span, ops.readable_observation FROM PUBLIC, oracle_ops;

-- Materializations include indirect support (answers, promises and context).
-- Discard snapshots synchronously when upstream rights or revisions change.
CREATE OR REPLACE FUNCTION ops.invalidate_obligation_snapshots() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    DELETE FROM ops.obligation_state;
    DELETE FROM ops.work_case;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION ops.invalidate_obligation_snapshots() FROM PUBLIC, oracle_ops;
CREATE OR REPLACE TRIGGER obligation_rights_changed
AFTER UPDATE OF rights_version ON ops.privacy_state FOR EACH ROW
WHEN (OLD.rights_version IS DISTINCT FROM NEW.rights_version)
EXECUTE FUNCTION ops.invalidate_obligation_snapshots();
CREATE OR REPLACE TRIGGER obligation_revision_added
AFTER INSERT ON ops.evidence_revision FOR EACH ROW
WHEN (NEW.revision_no > 1)
EXECUTE FUNCTION ops.invalidate_obligation_snapshots();

CREATE OR REPLACE FUNCTION ops.check_observation_anchor() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'observations are append-only';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM ops.evidence_span s
        WHERE (s.id, s.evidence_id, s.revision_id, s.said_at) =
              (NEW.evidence_span_id, NEW.evidence_id, NEW.revision_id, NEW.said_at)
    ) THEN
        RAISE EXCEPTION 'observation must match its source span';
    END IF;
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION ops.check_observation_anchor() FROM PUBLIC, oracle_ops;
CREATE OR REPLACE TRIGGER observation_anchor
BEFORE INSERT OR UPDATE ON ops.observation FOR EACH ROW
EXECUTE FUNCTION ops.check_observation_anchor();
