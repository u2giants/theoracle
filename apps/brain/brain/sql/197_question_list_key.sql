-- #1920: a report's questions are matched to it by its title and its entity list.
-- Comparing the lists unpacked both for every pair (some hold 400,000 ids), and a
-- withdrawal passed the statement limit. A fingerprint of each list is compared
-- instead; this trigger keeps a question's.
-- No foreign key: a fingerprint left by a deleted question is never matched, and a
-- key would stop cmap.open_question being emptied on its own.
CREATE TABLE IF NOT EXISTS cmap.question_list_key (
  question_id uuid PRIMARY KEY,
  list_key uuid NOT NULL
);
ALTER TABLE cmap.question_list_key ENABLE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION cmap.keep_question_list_key() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO cmap.question_list_key (question_id, list_key)
  VALUES (NEW.id, md5(NEW.entity_ids::text)::uuid)
  ON CONFLICT (question_id) DO UPDATE SET list_key = EXCLUDED.list_key;
  RETURN NULL;
END $$;

CREATE OR REPLACE TRIGGER question_list_key
  AFTER INSERT OR UPDATE OF entity_ids ON cmap.open_question
  FOR EACH ROW EXECUTE FUNCTION cmap.keep_question_list_key();
