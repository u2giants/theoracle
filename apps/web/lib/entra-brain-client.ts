import 'server-only';

import type { Employee } from '@oracle/db/schema';
import type { Department } from '@oracle/shared';

type WireEmployee = Omit<Employee, 'disabledAt' | 'lastLoginAt' | 'createdAt'> & {
  disabledAt: string | null;
  lastLoginAt: string | null;
  createdAt: string;
  authUserId: string | null;
};

type ViewAsEmployee = Pick<Employee, 'id' | 'name' | 'role' | 'isAdmin'> & {
  hasLogin: boolean;
};

type RosterEmployee = Pick<Employee, 'id' | 'name' | 'email' | 'role' | 'locale' | 'isAdmin'> & {
  disabledAt: string | null;
  lastLoginAt: string | null;
  identityProviders: string | null;
  designFlowRoles: string | null;
  departmentIds: string[];
  departmentLabels: string | null;
  legacyDepartments: string[];
};

class EntraBrainError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function entraRequest<T>(path: string, method = 'GET', body?: object): Promise<T> {
  const base = process.env.BRAIN_BASE_URL;
  const token = process.env.BRAIN_SHARED_TOKEN;
  if (!base || !token) throw new Error('oracle-api is not configured.');
  const url = new URL(base);
  const local = process.env.NODE_ENV !== 'production' && url.protocol === 'http:' &&
    (url.hostname === 'localhost' || url.hostname === '127.0.0.1');
  if ((url.protocol !== 'https:' && !local) || url.username || url.password || url.search || url.hash) {
    throw new Error('Invalid oracle-api URL.');
  }

  const headers = new Headers({ 'x-brain-token': token });
  if (body) headers.set('content-type', 'application/json');
  const response = await fetch(url.toString().replace(/\/+$/, '') + '/internal/auth/entra/' + path, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
    cache: 'no-store',
    redirect: 'error',
    signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) {
    const payload = response.status < 500 ? await response.json().catch(() => null) : null;
    throw new EntraBrainError(response.status, typeof payload?.detail === 'string'
      ? payload.detail
      : 'The employee service could not complete the request.');
  }
  return response.status === 204 ? undefined as T : response.json();
}

function utcDate(value: string): Date {
  return new Date(/(Z|[+-]\d\d:\d\d)$/.test(value) ? value : value + 'Z');
}

export async function getEntraEmployeeById(id: string) {
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) return null;
  try {
    const { authUserId, disabledAt, lastLoginAt, createdAt, ...rest } =
      await entraRequest<WireEmployee>('employee-by-id/' + id);
    const employee: Employee = {
      ...rest,
      disabledAt: disabledAt === null ? null : utcDate(disabledAt),
      lastLoginAt: lastLoginAt === null ? null : utcDate(lastLoginAt),
      createdAt: utcDate(createdAt),
    };
    return { employee, authUserId };
  } catch (error) {
    if (error instanceof EntraBrainError && (error.status === 403 || error.status === 404)) return null;
    throw error;
  }
}

export async function listEntraViewAsEmployees() {
  return (await entraRequest<{ employees: ViewAsEmployee[] }>('employees?active=true')).employees;
}

export async function getEntraEmployeeRoster() {
  const roster = await entraRequest<{
    employees: RosterEmployee[];
    departmentOptions: { id: Department; displayLabel: string }[];
  }>('employees');
  return {
    ...roster,
    employees: roster.employees.map((employee) => ({
      ...employee,
      disabledAt: employee.disabledAt === null ? null : utcDate(employee.disabledAt),
      lastLoginAt: employee.lastLoginAt === null ? null : utcDate(employee.lastLoginAt),
    })),
  };
}

export function writeEntraImpersonationAudit(
  adminEmployeeId: string, targetEmployeeId: string,
  action: 'start' | 'stop' | 'blocked_write', path: string | null,
) {
  return entraRequest<void>('impersonation-audit', 'POST', {
    adminEmployeeId, targetEmployeeId, action, path,
  });
}

export function addEntraEmployee(employee: {
  name: string; email: string; role: string; departmentIds: Department[]; isAdmin: boolean;
}) {
  return entraRequest<void>('admin/employees', 'POST', employee);
}

export function updateEntraEmployee(
  id: string,
  change: ['departments', { departmentIds: Department[] }] |
    ['access', { action: 'disable' | 'enable' }] |
    ['locale', { locale: 'en' | 'zh-CN' }],
) {
  const [field, body] = change;
  return entraRequest<void>('admin/employees/' + encodeURIComponent(id) + '/' + field, 'PATCH', body);
}
