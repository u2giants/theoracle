-- #3159: who sent each message of a stored conversation, and when, in the order its
-- passages were cut from. A passage stores only its first message. One row per
-- conversation, because a change to cmap.chunk is written again to its vector index.
-- messages: [[sender, time or null, number of lines], ...]; no message text. Null:
-- the stored passages do not follow from the stored file, so nothing is known.
-- passages: a fingerprint of every passage these lines were counted on. A passage
-- changed since then has none here and its senders are not read from this row.
-- The row follows its source and is read only for a source the reader may open.
-- Idempotent.
CREATE TABLE IF NOT EXISTS cmap.conversation_messages (
  source_id uuid PRIMARY KEY REFERENCES cmap.source(id) ON DELETE CASCADE,
  messages jsonb,
  passages text[] NOT NULL DEFAULT '{}'
);
ALTER TABLE cmap.conversation_messages ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.conversation_messages FROM PUBLIC;
