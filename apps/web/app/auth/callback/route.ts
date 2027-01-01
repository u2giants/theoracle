import { NextResponse, type NextRequest } from 'next/server';
import { cookies } from 'next/headers';
import { linkOrRejectEmployee } from '@oracle/auth/link';
import {
  authProvider, cookieOptions, finishEntraLogin, FLOW_COOKIE, getEntraConfig, linkEntraEmployee,
  resolveAuthProvider, SESSION_COOKIE,
} from '@oracle/auth/server';
import { IMPERSONATION_COOKIE } from '@/lib/impersonation-core';
import { getServerSupabase } from '@/lib/supabase/server';
import { signInReturnPath } from '@/lib/sign-in-return';
import { clearSessionCookies } from '../session';

export async function GET(request: NextRequest) {
  const url = new URL(request.url);
  if (authProvider() === 'entra') {
    let config: ReturnType<typeof getEntraConfig>;
    try {
      config = getEntraConfig();
    } catch {
      const response = new NextResponse('Microsoft sign-in is unavailable. Please try again.', { status: 503 });
      response.headers.set('Cache-Control', 'no-store');
      response.cookies.set(FLOW_COOKIE, '', cookieOptions(0, '/auth/callback'));
      return response;
    }
    const result = await finishEntraLogin(
      config, url.searchParams, request.cookies.get(FLOW_COOKIE)?.value,
      linkEntraEmployee,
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

  function denied(reason: string, extraCookies: { name: string }[] = []) {
    const target = new URL('/denied', url.origin);
    target.searchParams.set('reason', reason);
    const response = NextResponse.redirect(target);
    clearSessionCookies(request, response, extraCookies);
    return response;
  }

  const code = url.searchParams.get('code');
  if (!code) return denied('no_code');

  try {
    const supabase = await getServerSupabase();
    const { error: exchangeError } = await supabase.auth.exchangeCodeForSession(code);
    if (exchangeError) return denied('exchange_failed');

    const { data, error } = await supabase.auth.getUser();
    const user = data.user;
    const rejectSession = async (reason: string) => {
      // The exchange may have just created cookies absent from the incoming request.
      const names = (await cookies()).getAll();
      try {
        await supabase.auth.signOut();
      } catch {
        // Clear browser credentials even when the provider is unreachable.
      }
      return denied(reason, names);
    };
    if (error || !user) return await rejectSession('no_user');
    if (!user.email || !user.email_confirmed_at) return await rejectSession('unverified_email');

    const link = await linkOrRejectEmployee({
      authUserId: user.id,
      email: user.email,
      authProvider: resolveAuthProvider(user),
      authProviderSubject: typeof user.user_metadata?.sub === 'string' ? user.user_metadata.sub : user.id,
    });
    if (!link.ok) return await rejectSession(link.reason);
    const target = signInReturnPath(url.searchParams.get('return_to') ?? url.searchParams.get('next')) ?? '/map';
    const response = NextResponse.redirect(new URL(target, url.origin));
    response.headers.set('Cache-Control', 'no-store');
    return response;
  } catch {
    return denied('sign_in_unavailable', await cookies().then((jar) => jar.getAll()).catch(() => []));
  }
}
