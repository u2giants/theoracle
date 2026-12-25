-- Meeting transcripts without the fluff (Albert, Q113, 2026-12-24, #593).
-- raw_text is never changed.
ALTER TABLE cmap.transcript_candidate
  ADD COLUMN IF NOT EXISTS cleaned_text text,
  ADD COLUMN IF NOT EXISTS clean_error text,
  ADD COLUMN IF NOT EXISTS clean_tried_at timestamptz;
