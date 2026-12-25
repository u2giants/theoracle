-- Private talk leaves email, Teams chats and ClickUp notes (Albert, Q126, 2026-12-25, #520).
-- What the model answered for one stretch of a conversation: line numbers and places, never
-- text. The hash covers the rule's wording, so a new wording asks again. The password check
-- (rule 'password') keeps its answers here too.
CREATE TABLE IF NOT EXISTS cmap.private_check (
  question_sha256 text PRIMARY KEY,
  rule text NOT NULL DEFAULT 'private',
  marks jsonb NOT NULL,
  usd real NOT NULL DEFAULT 0,
  stored boolean NOT NULL DEFAULT false,    -- asked by the job for stored conversations
  checked_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS private_check_new_idx ON cmap.private_check (checked_at)
  WHERE NOT stored AND rule = 'private';
-- True when the check cut something from this version of a conversation. It replaces
-- private_checked, which was also true for one with nothing cut and is no longer used.
ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS private_cut boolean NOT NULL DEFAULT false;
-- Conversations with a message collected after this are checked. Move it back to
-- reach the stored ones.
ALTER TABLE cmap.worker_setting ADD COLUMN IF NOT EXISTS private_talk_since timestamptz
  NOT NULL DEFAULT now();
