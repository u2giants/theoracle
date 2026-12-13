-- #768 B3: a thread's gate decision is tied to the input it judged.
-- input_digest: current eligible messages; gated_digest: what the last verdict saw.
ALTER TABLE cmap.intake_thread ADD COLUMN IF NOT EXISTS input_digest text;
