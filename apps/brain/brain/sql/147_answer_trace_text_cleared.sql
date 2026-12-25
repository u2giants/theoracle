-- #2428: a withdrawn document no longer takes the record of who received an
-- answer from it. Its titles go; the person, the time and the ids stay.
ALTER TABLE cmap.answer_trace ADD COLUMN IF NOT EXISTS text_cleared_at timestamptz;
