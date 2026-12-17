-- R1 of plan_oracle_evidence_refactor.md (#768): understand who asks whom, and why.
-- Idempotent; re-applied on every migrate.

-- One row per identity seen in the evidence: every email sender and to/cc
-- recipient, every Teams sender or mentioned person, every ClickUp actor.
-- Internal staff and external people (licensors, factories, customers,
-- service providers) alike. person_role_map (048) stays the Person-entity
-- role; this table is the per-identity job context the readers need.
CREATE TABLE IF NOT EXISTS cmap.party (
  identity_key text PRIMARY KEY,            -- email:<addr> | teams:<id> | clickup:<id>
  display_name text NOT NULL DEFAULT '',
  email text,
  employee_id text,
  person_entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  side text NOT NULL DEFAULT 'unknown'
    CHECK (side IN ('internal', 'external', 'automated', 'unknown')),
  organization text NOT NULL DEFAULT '',
  org_kind text NOT NULL DEFAULT '',        -- licensor, factory, customer, vendor, logistics, ...
  role text NOT NULL DEFAULT '',
  job_context text NOT NULL DEFAULT '',     -- what this person is responsible for, from behavior
  role_basis text NOT NULL DEFAULT 'unknown'
    CHECK (role_basis IN ('directory', 'evidence', 'directory+evidence', 'automated', 'unknown')),
  confidence real NOT NULL DEFAULT 0,
  profile jsonb NOT NULL DEFAULT '{}'::jsonb, -- counts, top counterparts, what they are asked / answer / pass on
  evidence_item_ids uuid[] NOT NULL DEFAULT '{}',
  open_question text NOT NULL DEFAULT '',   -- what the owner must settle when evidence cannot
  first_seen timestamptz,
  last_seen timestamptz,
  messages_sent integer NOT NULL DEFAULT 0,
  messages_received integer NOT NULL DEFAULT 0,
  profiled_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS party_side_idx ON cmap.party (side, role_basis);
CREATE INDEX IF NOT EXISTS party_email_idx ON cmap.party (email);

-- Roles evidence could not settle, ranked by how many messages one answer
-- would explain (R1.5: ask rarely, biggest first). For Albert, never staff.
CREATE OR REPLACE VIEW cmap.party_open_role_v AS
SELECT identity_key, display_name, organization, side, role, confidence,
       open_question, messages_sent + messages_received AS messages_explained
FROM cmap.party
WHERE side IN ('internal', 'external', 'unknown')
  AND (role_basis = 'unknown' OR confidence < 0.5)
ORDER BY messages_sent + messages_received DESC;

-- R1.3: one interpreted ask/answer exchange. Inference, kept apart from
-- quoted facts, with evidence and confidence.
CREATE TABLE IF NOT EXISTS cmap.exchange_reading (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  origin text NOT NULL,
  thread_key text NOT NULL,
  ask_item_id uuid,
  answer_item_id uuid,
  asker_key text NOT NULL,
  asked_keys text[] NOT NULL DEFAULT '{}',
  responder_key text,
  ask_quote text NOT NULL DEFAULT '',
  answer_quote text NOT NULL DEFAULT '',
  asker_goal text NOT NULL DEFAULT '',       -- what the asker is trying to get done
  why_job_needs_it text NOT NULL DEFAULT '',
  why_this_person text NOT NULL DEFAULT '',  -- why the person asked knows or decides
  outcome text NOT NULL DEFAULT 'unclear'
    CHECK (outcome IN ('answered', 'decided', 'redirected', 'pending', 'unclear')),
  waiting_on text NOT NULL DEFAULT '',
  fit text NOT NULL DEFAULT 'unclear'
    CHECK (fit IN ('fits', 'mismatch', 'unclear')), -- R1.6: needs vs responsibility
  fit_reason text NOT NULL DEFAULT '',
  stance text NOT NULL DEFAULT 'inference',
  confidence real NOT NULL DEFAULT 0,
  model text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS exchange_reading_thread_idx ON cmap.exchange_reading (origin, thread_key);
CREATE INDEX IF NOT EXISTS exchange_reading_asker_idx ON cmap.exchange_reading (asker_key);

-- One reading per need; the other asks serving it (auditor finding 2026-12-17).
ALTER TABLE cmap.exchange_reading ADD COLUMN IF NOT EXISTS sub_asks text[] NOT NULL DEFAULT '{}';
