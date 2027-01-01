-- #3325: sanitized email versions. Erasure clears the payload, keeping the receipt.
CREATE TABLE IF NOT EXISTS cmap.intake_item_revision (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    intake_item_id uuid NOT NULL REFERENCES cmap.intake_item(id) ON DELETE CASCADE,
    revision_no integer NOT NULL,
    content_hash text NOT NULL,
    body_text text,
    raw jsonb,
    redacted_credential_spans integer NOT NULL DEFAULT 0,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    erased_at timestamptz,
    UNIQUE (intake_item_id, revision_no)
);
CREATE INDEX IF NOT EXISTS intake_item_revision_hash_idx
    ON cmap.intake_item_revision (intake_item_id, content_hash);

ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS updated_at timestamptz;
