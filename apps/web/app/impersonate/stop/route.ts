// Exit "View as". Always clears the cookie; audit-logged when one was active.
import { NextResponse, type NextRequest } from 'next/server';
import { auditImpersonation, getViewContext } from '@/lib/auth-guard';
import { IMPERSONATION_COOKIE } from '@/lib/impersonation-core';

export const dynamic = 'force-dynamic';

// The preview document checks whether its own session is still current.
export async function HEAD(): Promise<NextResponse> {
  const ctx = await getViewContext();
  return new NextResponse(null, {
    status: ctx?.impersonating ? 204 : 409,
    headers: { 'Cache-Control': 'no-store' },
  });
}

export async function POST(req: NextRequest): Promise<NextResponse> {
  const ctx = await getViewContext().catch(() => null);
  if (ctx?.impersonating) await auditImpersonation(ctx.real.id, ctx.effective.id, 'stop');
  const res = NextResponse.redirect(new URL('/admin/view-as', req.url), 303);
  res.cookies.set(IMPERSONATION_COOKIE, '', { path: '/', maxAge: 0 });
  return res;
}
