// OAuth / magic-link callback — spec Part 4.4 implementation.
//
// 1. Exchange the code for a session.
// 2. Resolve the verified user.
// 3. Call linkOrRejectEmployee — looks up an employee_identities row by
//    (auth_provider, auth_user_id); if none exists, falls back to matching
//    employees.email to bootstrap a new identity row. Updates last_login_at.
//    See DECISIONS.md D2.multi-identity.
// 4. Redirect:
//      ok       → /map (or the requested page)
//      denied   → /denied
//      hijack   → /denied?reason=hijack_attempt

import { NextResponse, type NextRequest } from 'next/server';
import { linkOrRejectEmployee } from '@oracle/auth/link';
import {
  authProvider, cookieOptions, finishEntraLogin, FLOW_COOKIE, getEntraConfig,
  resolveAuthProvider, SESSION_COOKIE,
} from '@oracle/auth/server';
import { IMPERSONATION_COOKIE } from '@/lib/impersonation-core';
import { getServerSupabase } from '@/lib/supabase/server';
import { signInReturnPath } from '@/lib/sign-in-return';

export async function GET(request: NextRequest) {
  const url = new URL(request.url);
  if (authProvider() === 'entra') {
    const config = getEntraConfig();
    const result = await finishEntraLogin(
      config, url.searchParams, request.cookies.get(FLOW_COOKIE)?.value,
      ({ oid, email }) => linkOrRejectEmployee({
        authUserId: oid, email, authProvider: 'microsoft', entraOid: oid,
      }),
    );
    const response = result.ok
      ? NextResponse.redirect(new URL(signInReturnPath(result.next) ?? '/map', config.redirectUri))
      : new NextResponse('Microsoft sign-in failed.', { status: result.status });
    response.headers.set('Cache-Control', 'no-store');
    response.cookies.set(FLOW_COOKIE, '', cookieOptions(0, '/auth/callback'));
    if (result.ok) {
      response.cookies.set(SESSION_COOKIE, result.cookie, cookieOptions(result.maxAge));
      response.cookies.set(IMPERSONATION_COOKIE, '', { path: '/', maxAge: 0 });
    }
    return response;
  }

  const code = url.searchParams.get('code');

  // Diagnostics — when an OAuth provider denies/errors it usually sends ?error=…
  // back instead of a code.
  if (!code) {
    const oauthError = url.searchParams.get('error');
    const oauthErrorDescription = url.searchParams.get('error_description');
    const oauthErrorUri = url.searchParams.get('error_uri');
    console.error('[auth/callback] no code in callback');
    if (oauthError) {
      console.error('[auth/callback] provider error:', {
        error: oauthError,
        description: oauthErrorDescription,
        uri: oauthErrorUri,
      });
    }
    return NextResponse.redirect(new URL('/denied?reason=no_code', url.origin));
  }

  const supabase = await getServerSupabase();

  const { error: exchangeError } = await supabase.auth.exchangeCodeForSession(code);
  if (exchangeError) {
    console.error('[auth/callback] exchangeCodeForSession failed', exchangeError);
    return NextResponse.redirect(
      new URL('/denied?reason=exchange_failed', url.origin),
    );
  }

  const { data: userData, error: userError } = await supabase.auth.getUser();
  if (userError || !userData.user) {
    return NextResponse.redirect(new URL('/denied?reason=no_user', url.origin));
  }

  const user = userData.user;
  if (!user.email || !user.email_confirmed_at) {
    return NextResponse.redirect(
      new URL('/denied?reason=unverified_email', url.origin),
    );
  }

  const link = await linkOrRejectEmployee({
    authUserId: user.id,
    email: user.email,
    authProvider: resolveAuthProvider(user),
    authProviderSubject:
      typeof user.user_metadata?.sub === 'string'
        ? (user.user_metadata.sub as string)
        : user.id,
  });

  if (!link.ok) {
    // Drop the session so a denied user doesn't sit on the cookie.
    await supabase.auth.signOut();
    return NextResponse.redirect(new URL(`/denied?reason=${link.reason}`, url.origin));
  }

  const target = signInReturnPath(url.searchParams.get('next')) ?? '/map';
  return NextResponse.redirect(new URL(target, url.origin));
}
