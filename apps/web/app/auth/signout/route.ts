// Sign-out endpoint. Accepts POST to avoid CSRF accidents from prefetchers.
// Clears the Supabase Auth session cookies server-side, then redirects home.

import { NextResponse, type NextRequest } from 'next/server';
import { authProvider, cookieOptions, FLOW_COOKIE, SESSION_COOKIE } from '@oracle/auth/server';
import { getServerSupabase } from '@/lib/supabase/server';
import { IMPERSONATION_COOKIE } from '@/lib/impersonation-core';

export async function POST(request: NextRequest) {
  const res = NextResponse.redirect(new URL('/', request.url), { status: 303 });
  res.cookies.set(IMPERSONATION_COOKIE, '', { path: '/', maxAge: 0 });
  if (authProvider() === 'entra') {
    res.cookies.set(SESSION_COOKIE, '', cookieOptions(0));
    res.cookies.set(FLOW_COOKIE, '', cookieOptions(0, '/auth/callback'));
    return res;
  }

  const supabase = await getServerSupabase();

  // signOut() invalidates the Supabase JWT and clears the auth cookies via the
  // cookie adapter in getServerSupabase. Errors here are non-fatal — we still
  // want to land the user on the login screen.
  await supabase.auth.signOut().catch((err) => {
    console.error('[auth/signout] signOut error (continuing):', err);
  });

  return res;
}
