-- The interview bot writes to nobody until an admin (or the person) unpauses them.
-- The directory sync adds a flags row for each new employee, and the old default
-- (false) made them messageable at once (#518). Existing rows keep their value.
ALTER TABLE cmap.employee_flags ALTER COLUMN interviews_paused SET DEFAULT true;
