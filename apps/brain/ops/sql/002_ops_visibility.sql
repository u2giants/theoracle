-- The policy's base tables must exist before PostgreSQL can validate the function.
CREATE TABLE IF NOT EXISTS ops.evidence_item (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    origin text NOT NULL,
    external_id text NOT NULL,
    conversation_key text,
    visibility_scope text,
    allowed_employee_ids uuid[],
    retracted_at timestamptz,
    quarantined boolean NOT NULL DEFAULT false,
    erased_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (origin, external_id)
);
CREATE TABLE IF NOT EXISTS ops.evidence_occurrence (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    evidence_id bigint NOT NULL REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    mailbox_or_channel text NOT NULL,
    provider_copy_id text NOT NULL,
    independence_key text NOT NULL,
    usable boolean NOT NULL DEFAULT true,
    revoked_at timestamptz,
    UNIQUE (evidence_id, mailbox_or_channel, provider_copy_id)
);
CREATE TABLE IF NOT EXISTS ops.evidence_revision (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    evidence_id bigint NOT NULL REFERENCES ops.evidence_item(id) ON DELETE CASCADE,
    revision_no integer NOT NULL CHECK (revision_no > 0),
    content_hash text NOT NULL,
    body_text text,
    raw_meta jsonb,
    erased_at timestamptz,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (evidence_id, revision_no),
    UNIQUE (evidence_id, id),
    CHECK (erased_at IS NULL OR (body_text IS NULL AND raw_meta IS NULL))
);
CREATE TABLE IF NOT EXISTS ops.privacy_state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    rights_version bigint NOT NULL DEFAULT 0
);
INSERT INTO ops.privacy_state (singleton) VALUES (true) ON CONFLICT DO NOTHING;

CREATE OR REPLACE FUNCTION ops.evidence_access(p_evidence_id bigint, p_employee_id uuid)
RETURNS TABLE (usable_for_reasoning boolean, raw_display_allowed boolean, rights_version bigint)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    WITH eligible AS (
        SELECT i.origin, i.allowed_employee_ids
        FROM ops.evidence_item i
        WHERE i.id = p_evidence_id AND i.retracted_at IS NULL
          AND NOT i.quarantined AND i.erased_at IS NULL
          AND (SELECT r.erased_at FROM ops.evidence_revision r WHERE r.evidence_id = i.id
               ORDER BY r.revision_no DESC LIMIT 1) IS NULL
    ), decision AS (
        SELECT
            origin IN ('mail', 'teams_chat', 'teams_file', 'clickup_private_task',
                       'clickup_private_file') AS private_origin,
            origin IN ('workspace_doc', 'business_rule', 'clickup_public_task', 'system_record')
                OR (origin IN ('clickup_doc_restricted', 'uploaded_file_restricted')
                    AND p_employee_id = ANY(allowed_employee_ids)
                    AND EXISTS (
                        SELECT 1 FROM ops.evidence_occurrence o
                        WHERE o.evidence_id = p_evidence_id AND o.usable AND o.revoked_at IS NULL
                    )) AS display_allowed
        FROM eligible
    )
    SELECT CASE WHEN d.private_origin THEN EXISTS (
                SELECT 1 FROM ops.evidence_occurrence o
                WHERE o.evidence_id = p_evidence_id AND o.usable AND o.revoked_at IS NULL
           ) ELSE coalesce(d.display_allowed, false) END,
           coalesce(d.display_allowed, false),
           p.rights_version
    FROM ops.privacy_state p LEFT JOIN decision d ON true WHERE p.singleton
$$;
REVOKE ALL ON FUNCTION ops.evidence_access(bigint, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.evidence_access(bigint, uuid) TO oracle_ops;

CREATE OR REPLACE FUNCTION ops.bump_rights_version() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE ops.privacy_state SET rights_version = rights_version + 1 WHERE singleton;
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION ops.bump_rights_version() FROM PUBLIC, oracle_ops;
CREATE OR REPLACE TRIGGER evidence_item_rights_changed
AFTER UPDATE ON ops.evidence_item FOR EACH ROW
WHEN (OLD.origin IS DISTINCT FROM NEW.origin OR
      OLD.allowed_employee_ids IS DISTINCT FROM NEW.allowed_employee_ids OR
      OLD.visibility_scope IS DISTINCT FROM NEW.visibility_scope OR
      OLD.retracted_at IS DISTINCT FROM NEW.retracted_at OR
      OLD.quarantined IS DISTINCT FROM NEW.quarantined OR
      OLD.erased_at IS DISTINCT FROM NEW.erased_at)
EXECUTE FUNCTION ops.bump_rights_version();
CREATE OR REPLACE TRIGGER evidence_occurrence_rights_changed
AFTER UPDATE ON ops.evidence_occurrence FOR EACH ROW
WHEN (OLD.usable IS DISTINCT FROM NEW.usable OR OLD.revoked_at IS DISTINCT FROM NEW.revoked_at
      OR OLD.evidence_id IS DISTINCT FROM NEW.evidence_id)
EXECUTE FUNCTION ops.bump_rights_version();
CREATE OR REPLACE TRIGGER evidence_item_deleted
AFTER DELETE OR TRUNCATE ON ops.evidence_item FOR EACH STATEMENT
EXECUTE FUNCTION ops.bump_rights_version();
CREATE OR REPLACE TRIGGER evidence_occurrence_deleted
AFTER DELETE OR TRUNCATE ON ops.evidence_occurrence FOR EACH STATEMENT
EXECUTE FUNCTION ops.bump_rights_version();

ALTER TABLE ops.evidence_item ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS employee_evidence ON ops.evidence_item;
CREATE POLICY employee_evidence ON ops.evidence_item FOR SELECT TO oracle_ops USING (
    (SELECT raw_display_allowed FROM ops.evidence_access(
        id, nullif(current_setting('ops.employee_id', true), '')::uuid
    ))
);
ALTER TABLE ops.evidence_occurrence ENABLE ROW LEVEL SECURITY;
ALTER TABLE ops.evidence_revision ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ops.evidence_occurrence FROM oracle_ops;
GRANT SELECT ON ops.evidence_item, ops.privacy_state TO oracle_ops;
