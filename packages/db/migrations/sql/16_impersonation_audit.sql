-- "View as" audit log (admin impersonation). Idempotent.
-- Written by the web app's server code only; RLS on with no policies keeps it
-- unreadable to browser (anon/authenticated) clients.
CREATE TABLE IF NOT EXISTS public.impersonation_audit (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  admin_employee_id uuid NOT NULL REFERENCES public.employees(id),
  target_employee_id uuid NOT NULL REFERENCES public.employees(id),
  action text NOT NULL CHECK (action IN ('start', 'stop', 'blocked_write')),
  path text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS impersonation_audit_created_at_idx
  ON public.impersonation_audit (created_at DESC);
ALTER TABLE public.impersonation_audit ENABLE ROW LEVEL SECURITY;
