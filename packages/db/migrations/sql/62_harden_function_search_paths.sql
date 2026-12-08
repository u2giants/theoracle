-- #1076: pin lookup paths without changing trigger bindings or invoker rights.
CREATE OR REPLACE FUNCTION public.departments_touch_updated_at()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  NEW.updated_at = pg_catalog.now();
  RETURN NEW;
END;
$$;

-- Oracle 2 tables and triggers were retired. Harden only functions still present.
-- COALESCE is a SQL expression and cannot be schema-qualified.
DO $do$
BEGIN
  IF pg_catalog.to_regprocedure('public.enforce_business_object_kind_identity()') IS NOT NULL THEN
    EXECUTE $fn$
CREATE OR REPLACE FUNCTION public.enforce_business_object_kind_identity()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  actual_kind text;
BEGIN
  IF NEW.object_id IS NULL THEN
    RETURN NEW;
  END IF;
  SELECT object_kind INTO actual_kind FROM public.business_objects WHERE id = NEW.object_id;
  IF actual_kind IS DISTINCT FROM NEW.object_kind THEN
    RAISE EXCEPTION '% object_kind % does not match business object kind %',
      TG_TABLE_NAME, NEW.object_kind, coalesce(actual_kind, '<missing>');
  END IF;
  RETURN NEW;
END;
$$;
    $fn$;
  END IF;

  IF pg_catalog.to_regprocedure('public.enforce_business_element_object_shape()') IS NOT NULL THEN
    EXECUTE $fn$
CREATE OR REPLACE FUNCTION public.enforce_business_element_object_shape()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  actual_kind text;
  expected_kind text;
BEGIN
  SELECT o.object_kind INTO actual_kind
  FROM public.business_object_versions v
  JOIN public.business_objects o ON o.id = v.object_id
  WHERE v.id = NEW.version_id;
  expected_kind := CASE NEW.shape
    WHEN 'process' THEN 'process'
    WHEN 'responsibilities' THEN 'responsibility_model'
    WHEN 'ruleset' THEN 'rule_set'
    WHEN 'reference' THEN 'reference_dataset'
    WHEN 'conversation' THEN 'conversation_model'
    WHEN 'narrative' THEN 'narrative_macro'
  END;
  IF actual_kind IS DISTINCT FROM expected_kind THEN
    RAISE EXCEPTION 'business element shape % requires object kind %, got %',
      NEW.shape, expected_kind, coalesce(actual_kind, '<missing>');
  END IF;
  RETURN NEW;
END;
$$;
    $fn$;
  END IF;

  IF pg_catalog.to_regprocedure('public.enforce_business_relation_object_shape()') IS NOT NULL THEN
    EXECUTE $fn$
CREATE OR REPLACE FUNCTION public.enforce_business_relation_object_shape()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  actual_kind text;
  expected_kind text;
  from_shape text;
  to_shape text;
BEGIN
  SELECT o.object_kind INTO actual_kind
  FROM public.business_object_versions v
  JOIN public.business_objects o ON o.id = v.object_id
  WHERE v.id = NEW.version_id;
  expected_kind := CASE NEW.shape
    WHEN 'process' THEN 'process'
    WHEN 'ruleset' THEN 'rule_set'
    WHEN 'reference' THEN 'reference_dataset'
  END;
  SELECT shape INTO from_shape
  FROM public.business_elements
  WHERE version_id = NEW.version_id AND element_key = NEW.from_element_key;
  SELECT shape INTO to_shape
  FROM public.business_elements
  WHERE version_id = NEW.version_id AND element_key = NEW.to_element_key;
  IF actual_kind IS DISTINCT FROM expected_kind THEN
    RAISE EXCEPTION 'business relation shape % requires object kind %, got %',
      NEW.shape, expected_kind, coalesce(actual_kind, '<missing>');
  END IF;
  IF from_shape IS DISTINCT FROM NEW.shape OR to_shape IS DISTINCT FROM NEW.shape THEN
    RAISE EXCEPTION 'business relation shape % must match endpoint shapes % and %',
      NEW.shape, coalesce(from_shape, '<missing>'), coalesce(to_shape, '<missing>');
  END IF;
  RETURN NEW;
END;
$$;
    $fn$;
  END IF;

  IF pg_catalog.to_regprocedure('public.enforce_business_path_process_only()') IS NOT NULL THEN
    EXECUTE $fn$
CREATE OR REPLACE FUNCTION public.enforce_business_path_process_only()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  actual_kind text;
BEGIN
  SELECT o.object_kind INTO actual_kind
  FROM public.business_object_versions v
  JOIN public.business_objects o ON o.id = v.object_id
  WHERE v.id = NEW.version_id;
  IF actual_kind IS DISTINCT FROM 'process' THEN
    RAISE EXCEPTION 'business paths require process objects, got %',
      coalesce(actual_kind, '<missing>');
  END IF;
  RETURN NEW;
END;
$$;
    $fn$;
  END IF;

  IF pg_catalog.to_regprocedure('public.enforce_business_detail_shape()') IS NOT NULL THEN
    EXECUTE $fn$
CREATE OR REPLACE FUNCTION public.enforce_business_detail_shape()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  expected_shape text := TG_ARGV[0];
  actual_shape text;
BEGIN
  SELECT shape INTO actual_shape FROM public.business_elements WHERE id = NEW.element_id;
  IF actual_shape IS DISTINCT FROM expected_shape THEN
    RAISE EXCEPTION '% requires parent business element shape %, got %',
      TG_TABLE_NAME, expected_shape, coalesce(actual_shape, '<missing>');
  END IF;
  RETURN NEW;
END;
$$;
    $fn$;
  END IF;

  IF pg_catalog.to_regprocedure('public.prevent_model_coverage_conversion_event_mutation()') IS NOT NULL THEN
    EXECUTE $fn$
CREATE OR REPLACE FUNCTION public.prevent_model_coverage_conversion_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  RAISE EXCEPTION 'model_coverage_conversion_events is append-only';
END;
$$;
    $fn$;
  END IF;
END;
$do$;
