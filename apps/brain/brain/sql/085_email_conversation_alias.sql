-- #768 B3: map mailbox-independent Exchange conversation ids to one canonical
-- email thread_key so messages from different mailboxes stay in one thread.
CREATE TABLE IF NOT EXISTS cmap.email_conversation_alias (
    conversation_key text PRIMARY KEY,
    thread_key       text NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now()
);
