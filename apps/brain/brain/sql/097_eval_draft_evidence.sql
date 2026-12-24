-- What a DesignFlow-backed eval draft was generated from (#1071): its original
-- question, points, source titles and department. A refresh compares it with
-- today's records and with the row, so it can correct a draft nobody touched
-- and flag one a person has edited or approved.
ALTER TABLE cmap.eval_question ADD COLUMN IF NOT EXISTS draft_evidence jsonb;
