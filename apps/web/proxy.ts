// Next.js 16 proxy (formerly "middleware").
//
// Calls supabase.auth.getUser() on every non-static request so an expiring
// access token is refreshed by @supabase/ssr and written back to both the
// request (for server components) and the response (for the browser).
// Per-route authentication stays in lib/auth-guard.ts.
//
// Reference: https://supabase.com/docs/guides/auth/server-side/nextjs
import { createServerClient, type CookieOptions } from '@supabase/ssr';
import { NextResponse, type NextRequest } from 'next/server';
import { SIGN_IN_RETURN_HEADER } from './lib/sign-in-return';

export async function proxy(request: NextRequest): Promise<Response> {
  const requestHeaders = new Headers(request.headers);
  const pageUrl = request.nextUrl.clone();
  if (pageUrl.searchParams.has('_rsc')) pageUrl.searchParams.delete('_rsc');
  requestHeaders.set(SIGN_IN_RETURN_HEADER, pageUrl.pathname + pageUrl.search);
  const continueRequest = () => NextResponse.next({ request: { headers: requestHeaders } });
  let supabaseResponse = continueRequest();
  // Protected routes resolve the signed Entra session through the same auth guard.
  if (process.env.AUTH_PROVIDER === 'entra') return supabaseResponse;

  const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const supabaseAnonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  // Without Supabase env (CI builds, placeholder URL) pass through.
  if (!supabaseUrl || !supabaseAnonKey || supabaseUrl.includes('example.supabase.co')) {
    return supabaseResponse;
  }

  const supabase = createServerClient(supabaseUrl, supabaseAnonKey, {
    cookies: {
      getAll() {
        return request.cookies.getAll();
      },
      setAll(cookiesToSet: { name: string; value: string; options: CookieOptions }[]) {
        cookiesToSet.forEach(({ name, value }) => request.cookies.set(name, value));
        requestHeaders.set('cookie', request.cookies.toString());
        supabaseResponse = continueRequest();
        cookiesToSet.forEach(({ name, value, options }) =>
          supabaseResponse.cookies.set(name, value, options),
        );
      },
    },
  });

  // Use getUser(), not getSession(): getUser() validates with Supabase Auth
  // and refreshes an expired token. Must run unconditionally.
  await supabase.auth.getUser();
  return supabaseResponse;
}

export const config = {
  matcher: [
    // Everything except Next.js static files, images and common static assets.
    '/((?!_next/static|_next/image|favicon\\.ico|robots\\.txt|sitemap\\.xml|.*\\.(?:svg|png|jpg|jpeg|gif|webp)$).*)',
  ],
};
