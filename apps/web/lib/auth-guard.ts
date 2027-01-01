// Server-side auth guard helpers used by route segments.
// Server Components call requireEmployee()/requireAdmin() to either fetch
// the current employee row or redirect.

import { redirect } from 'next/navigation';
import { cookies, headers } from 'next/headers';
import { authProvider, resolveCurrentSession } from '@oracle/auth/server';
import { eq, sql } from 'drizzle-orm';
import { getServerSupabase } from '@/lib/supabase/server';
import { getPooledDb } from '@oracle/db/client';
import { employees, employeeIdentities, type Employee } from '@oracle/db/schema';
import {
  IMPERSONATION_COOKIE,
  resolveEffective,
  verifyClaim,
} from '@/lib/impersonation-core';

import { VIEW_AS_HEADER, viewAsMarker } from '@/lib/view-as-session';
import { SIGN_IN_RETURN_HEADER, signInReturnPath } from '@/lib/sign-in-return';

const AUTH_LOOKUP_ATTEMPTS = 3;
const AUTH_LOOKUP_RETRY_MS = 150;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function getEmployeeForAuthUser(userId: string): Promise<Employee | null> {
  let lastError: unknown = null;

  for (let attempt = 1; attempt <= AUTH_LOOKUP_ATTEMPTS; attempt += 1) {
    try {
      const db = getPooledDb();
      // Resolve the employee through employee_identities (post DECISIONS.md
      // D2.multi-identity — auth_user_id no longer lives on employees).
      const rows = await db
        .select({ employee: employees })
        .from(employees)
        .innerJoin(employeeIdentities, eq(employeeIdentities.employeeId, employees.id))
        .where(eq(employeeIdentities.authUserId, userId))
        .limit(1);
      return rows[0]?.employee ?? null;
    } catch (err) {
      lastError = err;
      console.error(`[auth-guard] DB lookup attempt ${attempt} failed:`, err);
      if (attempt < AUTH_LOOKUP_ATTEMPTS) {
        await sleep(AUTH_LOOKUP_RETRY_MS * attempt);
      }
    }
  }

  throw lastError instanceof Error
    ? lastError
    : new Error('Employee identity lookup failed.');
}

/** Secret for the "View as" cookie. Server-only. */
export function impersonationSecret(): string {
  if (authProvider() === 'entra') return sessionSecret();
  return process.env.SUPABASE_SERVICE_ROLE_KEY ?? '';
}

function sessionSecret(): string {
  const secret = process.env.AUTH_SESSION_SECRET ?? '';
  return Buffer.byteLength(secret) >= 32 ? secret : '';
}

export type ViewContext = {
  /** The admin actually logged in. */
  real: Employee;
  /** Who the app acts as: the target while viewing as someone, else real. */
  effective: Employee;
  impersonating: boolean;
  realAuthUserId: string;
  previewMarker?: string;
  /** Auth user id the brain sees (the target's own login while viewing as). */
  effectiveAuthUserId: string | null;
};

export async function employeeById(id: string): Promise<Employee | null> {
  if (authProvider() === 'entra') {
    const { getEntraEmployeeById } = await import('@/lib/entra-brain-client');
    return (await getEntraEmployeeById(id))?.employee ?? null;
  }
  const rows = await getPooledDb().select().from(employees).where(eq(employees.id, id)).limit(1);
  return rows[0] ?? null;
}

export async function authUserIdForEmployee(employeeId: string): Promise<string | null> {
  if (authProvider() === 'entra') {
    const { getEntraEmployeeById } = await import('@/lib/entra-brain-client');
    return (await getEntraEmployeeById(employeeId))?.authUserId ?? null;
  }
  const rows = await getPooledDb()
    .select({ authUserId: employeeIdentities.authUserId })
    .from(employeeIdentities)
    .where(eq(employeeIdentities.employeeId, employeeId))
    .limit(1);
  return rows[0]?.authUserId ?? null;
}

type AuthenticatedEmployee = { employee: Employee | null; authUserId: string };

export async function getAuthenticatedEmployee(): Promise<AuthenticatedEmployee | null> {
  if (authProvider() === 'entra') {
    try {
      const store = await cookies();
      const session = await resolveCurrentSession({ getAll: () => store.getAll(), setAll() {} });
      return session.ok && 'employee' in session
        ? { employee: session.employee, authUserId: session.user.id }
        : null;
    } catch {
      return null;
    }
  }

  let userId: string | null = null;
  try {
    const supabase = await getServerSupabase();
    const { data } = await supabase.auth.getUser();
    userId = data.user?.id ?? null;
  } catch {
    return null;
  }
  if (!userId) return null;

  const employee = await getEmployeeForAuthUser(userId);
  return { employee, authUserId: userId };
}

export async function getViewContext(): Promise<ViewContext | null> {
  const entra = authProvider() === 'entra';
  const session = await getAuthenticatedEmployee();
  if (!session?.employee || session.employee.disabledAt) return null;
  const real = session.employee;
  const userId = session.authUserId;
  const base: ViewContext = {
    real,
    effective: real,
    impersonating: false,
    realAuthUserId: userId,
    effectiveAuthUserId: userId,
  };
  const expectedPreview = (await headers()).get(VIEW_AS_HEADER);
  const fallback = expectedPreview === null ? base : null;
  if (!real.isAdmin) return fallback;

  let token: string | undefined;
  try {
    token = (await cookies()).get(IMPERSONATION_COOKIE)?.value;
  } catch {
    return fallback;
  }
  const claim = verifyClaim(token, impersonationSecret(), userId);
  if (!claim) return fallback;
  const previewMarker = viewAsMarker(claim.targetEmployeeId, claim.exp);
  if (expectedPreview !== null && expectedPreview !== previewMarker) return null;
  const entraTarget = entra
    ? await (await import('@/lib/entra-brain-client')).getEntraEmployeeById(claim.targetEmployeeId)
    : null;
  const target = entra
    ? (entraTarget?.authUserId ? entraTarget.employee : null)
    : await employeeById(claim.targetEmployeeId);
  const { effective, impersonating } = resolveEffective(real, target);
  if (!impersonating) return fallback;
  return {
    real,
    effective,
    impersonating: true,
    previewMarker,
    realAuthUserId: userId,
    effectiveAuthUserId: entra ? entraTarget?.authUserId ?? null : await authUserIdForEmployee(effective.id),
  };
}

/** The employee the app acts as (the target while an admin views as them). */
export async function getCurrentEmployee(): Promise<Employee | null> {
  return (await getViewContext())?.effective ?? null;
}

/** Record one impersonation event. Never throws into the caller's flow. */
export async function auditImpersonation(
  adminEmployeeId: string,
  targetEmployeeId: string,
  action: 'start' | 'stop' | 'blocked_write',
  path: string | null = null,
): Promise<boolean> {
  try {
    if (authProvider() === 'entra') {
      const { writeEntraImpersonationAudit } = await import('@/lib/entra-brain-client');
      await writeEntraImpersonationAudit(adminEmployeeId, targetEmployeeId, action, path);
      return true;
    }
    await getPooledDb().execute(sql`
      INSERT INTO public.impersonation_audit (admin_employee_id, target_employee_id, action, path)
      VALUES (${adminEmployeeId}, ${targetEmployeeId}, ${action}, ${path})`);
    return true;
  } catch (err) {
    console.error('[impersonation] audit insert failed:', err);
    return false;
  }
}

async function redirectToSignIn(): Promise<never> {
  const destination = signInReturnPath((await headers()).get(SIGN_IN_RETURN_HEADER));
  redirect(destination ? `/?${new URLSearchParams({ next: destination })}` : '/');
}

export async function requireEmployee(): Promise<Employee> {
  const me = await getCurrentEmployee();
  if (!me) return redirectToSignIn();
  return me;
}

export async function requireAdmin({ allowPreview = true } = {}): Promise<Employee> {
  const ctx = await getViewContext();
  if (!ctx) return redirectToSignIn();
  if (!ctx.effective.isAdmin || (!allowPreview && ctx.impersonating)) redirect('/map');
  return ctx.effective;
}

/**
 * Gate for anything that changes data. Refuses while viewing as someone, so
 * no write can ever happen under another employee's identity.
 */
export async function requireAdminForWrite(): Promise<Employee> {
  const ctx = await getViewContext();
  if (!ctx) redirect('/');
  if (ctx.impersonating) {
    await auditImpersonation(ctx.real.id, ctx.effective.id, 'blocked_write', 'admin action');
    throw new Error('Read-only while viewing as another employee. Exit "View as" first.');
  }
  if (!ctx.real.isAdmin) redirect('/map');
  return ctx.real;
}


/** Current protected recipient selection requires one actual identity row.
 * Duplicate mappings refuse rather than picking an arbitrary first employee.
 * Existing ordinary application lookup and retries retain their old API.
 */
export async function getUniqueEmployeeForAuthUserV1(userId:string):Promise<Employee|null>{
  const db=getPooledDb();
  const rows=await db.select({employee:employees}).from(employees)
    .innerJoin(employeeIdentities,eq(employeeIdentities.employeeId,employees.id))
    .where(eq(employeeIdentities.authUserId,userId)).limit(2);
  return rows.length===1?rows[0]!.employee:null;
}
