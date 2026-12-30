-- #1921: versions a waiting report used that went because one of their messages
-- was found in Junk or Deleted Items. A report waits until the conversation is
-- rebuilt, then is asked which of its lines rest only on what went.
ALTER TABLE cmap.held_report ADD COLUMN IF NOT EXISTS removed uuid[] NOT NULL DEFAULT '{}';
