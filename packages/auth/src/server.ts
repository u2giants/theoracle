// Server-side Supabase clients for Next.js App Router (RSC, route handlers).
// Uses @supabase/ssr cookie storage (v0.10+ getAll/setAll shape).
//
// IMPORTANT: There are two clients here.
//   * `createAuthClient`         — resolves the configured provider's user session.
//   * `createServiceRoleClient`  — uses the service role key. Bypasses RLS.
//
// Browser/client code must never import this file.

import { createServerClient, type CookieOptions } from '@supabase/ssr';
import { createClient } from '@supabase/supabase-js';
import WebSocket from 'ws';
import { lookupEntraEmployee } from './entra';
import { authProvider, cookieOptions, readSession, SESSION_COOKIE } from './session';

export { finishEntraLogin, getEntraConfig, linkEntraEmployee, startEntraLogin } from './entra';
export { authProvider, cookieOptions, FLOW_COOKIE, FLOW_SECONDS, SESSION_COOKIE } from './session';

export type CookieAdapter = {
  getAll(): Array<{ name: string; value: string }>;
  setAll(
    cookies: Array<{ name: string; value: string; options?: CookieOptions }>,
  ): void;
};

function requireEnv(name: string): string {
  const v = process.env[name];
  if (!v) throw new Error(`Missing required env var ${name}.`);
  return v;
}

const WebSocketTransport = WebSocket as unknown as typeof globalThis.WebSocket;

async function getEntraSession(cookies: CookieAdapter) {
  const cookie = cookies.getAll().find(({ name }) => name === SESSION_COOKIE);
  const session = readSession(
    cookie?.value, process.env.AUTH_SESSION_SECRET ?? '', process.env.ENTRA_TENANT_ID,
  );
  if (!session) return null;
  const bound = await lookupEntraEmployee(session.employeeId, session.oid);
  if (!bound) return null;
  return {
    employee: bound.employee,
    user: {
      id: bound.authUserId,
      email: session.email,
      email_confirmed_at: undefined,
      user_metadata: { sub: undefined },
      app_metadata: { provider: 'azure' },
    },
  };
}

export function createAuthClient(cookies: CookieAdapter) {
  if (authProvider() === 'entra') {
    return {
      auth: {
        async getUser() {
          const session = await getEntraSession(cookies);
          return { data: { user: session?.user ?? null }, error: null };
        },
        async exchangeCodeForSession(_code: string) {
          return { error: new Error('Use the Entra callback for direct Microsoft sign-in') };
        },
        async signOut() {
          cookies.setAll([{ name: SESSION_COOKIE, value: '', options: cookieOptions(0) }]);
          return { error: null };
        },
      },
    };
  }
  return createServerClient(
    requireEnv('NEXT_PUBLIC_SUPABASE_URL'),
    requireEnv('NEXT_PUBLIC_SUPABASE_ANON_KEY'),
    {
      cookies: {
        getAll: () => cookies.getAll(),
        setAll: (toSet) => cookies.setAll(toSet),
      },
    },
  );
}

/**
 * Service-role Supabase client (server-only). Bypasses RLS. Use for:
 *   - first-login linking (writes to employees)
 *   - Oracle route handlers that need to fetch context across employees/channels
 *
 * NEVER ship this client to the browser.
 */
export function createServiceRoleClient() {
  return createClient(
    requireEnv('NEXT_PUBLIC_SUPABASE_URL'),
    requireEnv('SUPABASE_SERVICE_ROLE_KEY'),
    {
      auth: {
        persistSession: false,
        autoRefreshToken: false,
      },
      realtime: {
        transport: WebSocketTransport,
      },
    },
  );
}

/**
 * Resolve the current user. Direct Entra also returns the active employee
 * profile from oracle-api.
 */
export async function resolveCurrentSession(cookies: CookieAdapter) {
  if (authProvider() === 'entra') {
    const session = await getEntraSession(cookies);
    if (!session) return { ok: false as const, reason: 'no_session' as const };
    return { ok: true as const, ...session };
  }
  const supabase = createAuthClient(cookies);
  const { data, error } = await supabase.auth.getUser();
  if (error || !data.user) {
    return { ok: false as const, reason: 'no_session' as const };
  }
  return { ok: true as const, user: data.user };
}

/**
 * Helper to convert the Supabase user object's app_metadata into our
 * AuthProvider enum value. For the magic-link dev stub this returns
 * 'magic_link_dev'.
 */
export function resolveAuthProvider(user: { app_metadata?: { provider?: string } }) {
  const p = user.app_metadata?.provider;
  if (p === 'google') return 'google' as const;
  if (p === 'azure' || p === 'microsoft') return 'microsoft' as const;
  if (p === 'authentik' || p === 'oidc') return 'authentik' as const;
  // Email magic-link is the Phase 1 stub.
  return 'magic_link_dev' as const;
}
