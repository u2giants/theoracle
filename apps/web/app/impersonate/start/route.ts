// Start "View as" for one employee. Admin only; audit-logged.
import { NextResponse, type NextRequest } from 'next/server';
import {
  auditImpersonation,
  authUserIdForEmployee,
  getViewContext,
  impersonationSecret,
} from '@/lib/auth-guard';
import {
  IMPERSONATION_COOKIE,
  IMPERSONATION_TTL_SECONDS,
  signClaim,
} from '@/lib/impersonation-core';
import { getPooledDb } from '@oracle/db/client';
import { employees } from '@oracle/db/schema';
import { eq } from 'drizzle-orm';

export const dynamic = 'force-dynamic';

export async function POST(req: NextRequest): Promise<NextResponse> {
  const ctx = await getViewContext();
  const back = (msg: string) =>
    NextResponse.redirect(new URL(`/admin/view-as?error=${encodeURIComponent(msg)}`, req.url), 303);
  if (!ctx || !ctx.real.isAdmin) {
    return NextResponse.json({ error: 'admin required' }, { status: 403 });
  }
  if (ctx.impersonating) return back('Exit the current "View as" first.');
  const secret = impersonationSecret();
  if (!secret) return back('View as is not configured.');

  const form = await req.formData();
  const targetId = String(form.get('employeeId') ?? '');
  const rows = await getPooledDb().select().from(employees).where(eq(employees.id, targetId)).limit(1);
  const target = rows[0];
  if (!target || target.disabledAt) return back('That employee is not active.');
  if (target.id === ctx.real.id) return back('You are already yourself.');
  if (!(await authUserIdForEmployee(target.id))) {
    return back(`${target.name} has never signed in, so Oracle cannot be viewed as them.`);
  }
  if (!(await auditImpersonation(ctx.real.id, target.id, 'start'))) {
    return back('Could not write the audit log, so View as was not started.');
  }

  const token = signClaim(
    {
      adminAuthUserId: ctx.realAuthUserId,
      targetEmployeeId: target.id,
      exp: Math.floor(Date.now() / 1000) + IMPERSONATION_TTL_SECONDS,
    },
    secret,
  );
  const res = NextResponse.redirect(new URL('/map', req.url), 303);
  res.cookies.set(IMPERSONATION_COOKIE, token, {
    httpOnly: true,
    secure: true,
    sameSite: 'lax',
    path: '/',
    maxAge: IMPERSONATION_TTL_SECONDS,
  });
  return res;
}
