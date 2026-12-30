-- #1920: source_listing_idx (186) holds read_error. An index entry has a size
-- limit, so a very long error would make the write fail; keep its beginning.
CREATE OR REPLACE FUNCTION cmap.cap_source_read_error() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  NEW.read_error := left(NEW.read_error, 500);
  RETURN NEW;
END $$;

CREATE OR REPLACE TRIGGER source_read_error_cap
  BEFORE INSERT OR UPDATE OF read_error ON cmap.source
  FOR EACH ROW WHEN (length(NEW.read_error) > 500)
  EXECUTE FUNCTION cmap.cap_source_read_error();
