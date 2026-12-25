-- The private-talk check on a meeting transcript (Albert, Q115, 2026-12-24, #520).
ALTER TABLE cmap.transcript_candidate
  ADD COLUMN IF NOT EXISTS private_share real,
  ADD COLUMN IF NOT EXISTS private_error text,
  ADD COLUMN IF NOT EXISTS private_tried_at timestamptz;
