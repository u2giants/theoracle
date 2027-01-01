import type { NextRequest, NextResponse } from 'next/server';
import { cookieOptions, FLOW_COOKIE, SESSION_COOKIE } from '@oracle/auth/server';
import { IMPERSONATION_COOKIE } from '@/lib/impersonation-core';

export function clearSessionCookies(
  request: NextRequest, response: NextResponse, extraCookies: { name: string }[] = [],
) {
  response.headers.set('Cache-Control', 'no-store');
  response.cookies.set(SESSION_COOKIE, '', cookieOptions(0));
  response.cookies.set(FLOW_COOKIE, '', cookieOptions(0, '/auth/callback'));
  response.cookies.set(IMPERSONATION_COOKIE, '', { path: '/', maxAge: 0 });
  for (const { name } of [...request.cookies.getAll(), ...extraCookies]) {
    if (/^sb-[\w-]+-auth-token(?:-code-verifier)?(?:\.\d+)?$/.test(name)) {
      response.cookies.set(name, '', { path: '/', maxAge: 0 });
    }
  }
}
