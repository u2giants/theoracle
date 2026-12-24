-- Drain ownership (#768): a drain records the release that set it; another
-- release cannot turn it off or take it over without an explicit force.
ALTER TABLE cmap.worker_setting ADD COLUMN IF NOT EXISTS owner text;
