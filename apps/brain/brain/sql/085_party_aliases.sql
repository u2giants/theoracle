-- R1 follow-up (#768): map multiple identities of one person to their canonical
-- cmap.party row so counts, profiles and exchange readings never split one
-- person across email, Teams, legacy domains or personal addresses. Idempotent.

CREATE TABLE IF NOT EXISTS cmap.party_alias (
  identity_key text PRIMARY KEY,
  canonical_key text NOT NULL REFERENCES cmap.party(identity_key) ON DELETE CASCADE,
  match_reason text NOT NULL DEFAULT '',
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS party_alias_canonical_idx
  ON cmap.party_alias (canonical_key);
