// Sign-out endpoint. Accepts POST to avoid CSRF accidents from prefetchers.
// Clears the Supabase Auth session cookies server-side, then redirects home.

import { NextResponse, type NextRequest } from 'next/server';
import { authProvider } from '@oracle/auth/server';
import { getServerSupabase } from '@/lib/supabase/server';
import { clearSessionCookies } from '../session';

export async function POST(request: NextRequest) {
  const res = NextResponse.redirect(new URL('/', request.url), { status: 303 });
  clearSessionCookies(request, res);
  if (authProvider() !== 'entra') {
    try {
      const supabase = await getServerSupabase();
      await supabase.auth.signOut();
    } catch {
      // Browser credentials are cleared even when the identity provider is unreachable.
    }
  }
  return res;
}
