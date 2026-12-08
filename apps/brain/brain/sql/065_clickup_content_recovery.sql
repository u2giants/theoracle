-- #768 Step 2: visibility, provider identity, parent links and durable recovery state
-- for ClickUp content recovery (plan_clickup_content_recovery.md). Idempotent.

ALTER TABLE cmap.source
  ADD COLUMN IF NOT EXISTS visibility_scope text NOT NULL DEFAULT 'workspace',
  ADD COLUMN IF NOT EXISTS allowed_employee_ids uuid[] NOT NULL DEFAULT '{}'::uuid[],
  ADD COLUMN IF NOT EXISTS quarantine_reason text,
  ADD COLUMN IF NOT EXISTS provider_workspace_id text,
  ADD COLUMN IF NOT EXISTS provider_item_type text,
  ADD COLUMN IF NOT EXISTS provider_item_id text,
  ADD COLUMN IF NOT EXISTS provider_version text;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'cmap.source'::regclass
      AND conname = 'source_visibility_scope_check'
  ) THEN
    ALTER TABLE cmap.source
      ADD CONSTRAINT source_visibility_scope_check
      CHECK (visibility_scope IN ('workspace', 'restricted', 'quarantined'));
  END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS source_active_provider_key_idx
  ON cmap.source (origin, provider_workspace_id, provider_item_type, provider_item_id)
  WHERE provider_item_id IS NOT NULL AND retracted_at IS NULL;

CREATE INDEX IF NOT EXISTS source_visibility_scope_idx
  ON cmap.source (visibility_scope)
  WHERE retracted_at IS NULL;

-- Preserves distinct parent links (tasks, comments, replies, Doc pages, file fields)
-- even when identical file bytes or a shared source serve multiple parents.
CREATE TABLE IF NOT EXISTS cmap.source_parent_link (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id uuid NOT NULL REFERENCES cmap.source(id) ON DELETE CASCADE,
  origin text NOT NULL,
  workspace_id text NOT NULL,
  parent_type text NOT NULL,
  parent_id text NOT NULL,
  surface text NOT NULL,
  locator jsonb NOT NULL DEFAULT '{}'::jsonb,
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  retracted_at timestamptz,
  UNIQUE (source_id, origin, workspace_id, parent_type, parent_id, surface)
);

CREATE INDEX IF NOT EXISTS source_parent_link_parent_idx
  ON cmap.source_parent_link (origin, workspace_id, parent_type, parent_id)
  WHERE retracted_at IS NULL;

-- Durable per-item recovery and visibility state for ClickUp Docs, pages,
-- attachments, and field records.
CREATE TABLE IF NOT EXISTS cmap.clickup_content_item (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  workspace_id text NOT NULL,
  item_type text NOT NULL CHECK (item_type IN ('doc', 'doc_page', 'attachment', 'task_fields')),
  provider_id text NOT NULL,
  parent_type text,
  parent_id text,
  version_key text,
  content_sha256 text,
  visibility_scope text NOT NULL DEFAULT 'quarantined'
    CHECK (visibility_scope IN ('workspace', 'restricted', 'quarantined')),
  allowed_employee_ids uuid[] NOT NULL DEFAULT '{}'::uuid[],
  quarantine_reason text,
  status text NOT NULL DEFAULT 'discovered'
    CHECK (status IN ('discovered', 'ready', 'indexed', 'skipped', 'failed', 'quarantined', 'retracted')),
  status_reason text,
  source_id uuid REFERENCES cmap.source(id) ON DELETE SET NULL,
  locator_meta jsonb NOT NULL DEFAULT '{}'::jsonb,
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (workspace_id, item_type, provider_id)
);

ALTER TABLE cmap.clickup_content_item ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.clickup_content_item FROM PUBLIC;
