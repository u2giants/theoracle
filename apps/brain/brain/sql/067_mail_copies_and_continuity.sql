-- B1 of plan_oracle_evidence_refactor.md (#768): mail copies, privacy and
-- continuity. Idempotent. Extends 036_message_intake.sql.
--
-- One logical message (cmap.intake_item) has one mailbox occurrence per
-- (tenant, mailbox, stable provider id). Access is removed per copy; the
-- logical message is globally retracted only on verified last-copy loss or
-- authoritative deletion. Withdrawals carry reason, scope, origin, time and
-- evidence. Readers check a rights version that advances in the same
-- transaction as any narrowing.

CREATE TABLE IF NOT EXISTS cmap.mail_occurrence (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id text NOT NULL,
  mailbox text NOT NULL,
  provider_id text NOT NULL,
  -- No foreign key: tombstones and copies must outlive staging truncation.
  intake_item_id uuid NOT NULL,
  folder_id text,
  folder_state text NOT NULL DEFAULT 'present'
    CHECK (folder_state IN ('present', 'moved', 'removed', 'unknown')),
  allowed_employee_ids uuid[] NOT NULL DEFAULT '{}'::uuid[],
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  last_verified_at timestamptz NOT NULL DEFAULT now(),
  revision bigint NOT NULL DEFAULT 1,
  removed_at timestamptz,
  removal_reason text CHECK (removal_reason IS NULL OR removal_reason IN (
    'folder_removal', 'permission_loss', 'last_copy', 'mandatory_erasure',
    'unknown_legacy')),
  UNIQUE (tenant_id, mailbox, provider_id)
);
CREATE INDEX IF NOT EXISTS mail_occurrence_item_idx
  ON cmap.mail_occurrence (intake_item_id) WHERE removed_at IS NULL;

ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS tenant_id text;
ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS normalized_internet_id text;
ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS identity_basis text;
ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS restricted_review boolean NOT NULL DEFAULT false;
ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS withdrawal_reason text;
ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS withdrawal_scope text;
ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS withdrawal_origin text;
ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS withdrawal_evidence jsonb;
DO $$ BEGIN
  ALTER TABLE cmap.intake_item ADD CONSTRAINT intake_item_withdrawal_reason_chk
    CHECK (withdrawal_reason IS NULL OR withdrawal_reason IN (
      'folder_removal', 'permission_loss', 'last_copy', 'mandatory_erasure',
      'unknown_legacy'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
-- Rows retracted before B1 have no recorded reason: never auto-restore them.
UPDATE cmap.intake_item SET withdrawal_reason = 'unknown_legacy'
  WHERE retracted_at IS NOT NULL AND withdrawal_reason IS NULL;

-- Per mailbox and folder change cursor; advanced only with durable pages.
CREATE TABLE IF NOT EXISTS cmap.mail_folder_cursor (
  tenant_id text NOT NULL,
  mailbox text NOT NULL,
  folder_id text NOT NULL,
  delta_token text,
  last_good_token text,
  reconciling boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, mailbox, folder_id)
);

-- Per mailbox freshness: what readers may claim about completeness.
CREATE TABLE IF NOT EXISTS cmap.mailbox_freshness (
  tenant_id text NOT NULL,
  mailbox text NOT NULL,
  state text NOT NULL DEFAULT 'fresh'
    CHECK (state IN ('fresh', 'stale', 'incomplete', 'denied')),
  last_verified_at timestamptz,
  safe_reason text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, mailbox)
);

-- Readers reject any derived result built under an older rights version.
CREATE TABLE IF NOT EXISTS cmap.rights_version (
  id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  version bigint NOT NULL DEFAULT 0,
  advanced_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO cmap.rights_version (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS rights_version bigint NOT NULL DEFAULT 0;

ALTER TABLE cmap.mail_occurrence ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.mail_folder_cursor ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.mailbox_freshness ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.rights_version ENABLE ROW LEVEL SECURITY;
