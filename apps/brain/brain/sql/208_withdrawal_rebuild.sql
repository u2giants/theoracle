-- A full projection covers all withdrawals, including hard-deleted sources.
ALTER TABLE cmap.worker_setting
  ADD COLUMN IF NOT EXISTS withdrawal_rebuild_pending boolean NOT NULL DEFAULT false;
