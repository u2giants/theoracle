export type ApproverEntry = {
  division: string | null;
  employee_id: string;
  is_default: boolean;
  name?: string;
};

export type Approvers = {
  departments: { function_id: string; key: string; name: string; approvers: ApproverEntry[] }[];
  employees?: { id: string; name: string }[];
};

export type ApproverLoad =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; data: Approvers };

export function approverName(row: ApproverEntry, employees: Approvers['employees']) {
  return row.name || employees?.find((employee) => employee.id === row.employee_id)?.name;
}

export function questionRouting(
  functionId: string | null,
  division: string | null,
  adminRouting: ApproverLoad | null,
  assignedDraft: boolean,
): string | null {
  if (!functionId) return null;
  if (!adminRouting) return assignedDraft ? 'Goes to: you' : null;
  if (adminRouting.status === 'loading') return 'Loading approver…';
  if (adminRouting.status === 'error') return 'Could not load approver';

  const { departments, employees } = adminRouting.data;
  const rows = departments.find((dept) => dept.function_id === functionId)?.approvers ?? [];
  // Match the brain's approver_for: the division row wins, then the department default.
  const exact = division ? rows.find((row) => row.division === division) : undefined;
  const approver = exact ?? rows.find((row) => row.is_default);
  if (!approver) return 'Goes to: nobody yet — no approver set';
  const name = approverName(approver, employees) || 'assigned approver (name unavailable)';
  return `Goes to: ${name}${division && !exact ? ' (department default)' : ''}`;
}
