-- #1920: every question looks for entity names written in it, which no ordinary
-- index can answer, so all names are read. From the 328 MB entity heap that took
-- 6.3 s of the statement's 8 s on a quiet database (2026-12-24) and the whole
-- name search timed out. This narrow index lets it run as an index-only scan.
-- Names too long for a B-tree entry are read by 098.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_name_scan_idx
  ON cmap.entity (canonical_name) INCLUDE (id)
  WHERE canonical_name <> '' AND octet_length(canonical_name) <= 2000;
