// Pure impersonation rules ("View as"), free of Next.js imports so the
// node test runner can exercise them directly.
//
// An admin may view Oracle as one employee. The admin's own login is never
// replaced: a signed cookie names the target, and every server-side check
// re-verifies it against the real logged-in admin. While viewing as someone,
// the effective identity is exactly the target (never more), and nothing may
// be written.

import { createHmac, timingSafeEqual } from 'node:crypto';

export const IMPERSONATION_COOKIE = 'oracle_view_as';
export const IMPERSONATION_TTL_SECONDS = 60 * 60; // one hour

export type ImpersonationClaim = {
  /** Real admin's Supabase auth user id. */
  adminAuthUserId: string;
  /** Employee being viewed as. */
  targetEmployeeId: string;
  /** Expiry, seconds since epoch. */
  exp: number;
};

function b64url(buf: Buffer): string {
  return buf.toString('base64url');
}

function key(secret: string): Buffer {
  return createHmac('sha256', 'oracle-impersonation-v1').update(secret).digest();
}

export function signClaim(claim: ImpersonationClaim, secret: string): string {
  const body = b64url(Buffer.from(JSON.stringify(claim), 'utf8'));
  const mac = b64url(createHmac('sha256', key(secret)).update(body).digest());
  return `${body}.${mac}`;
}

/** Returns the claim only if the signature, expiry and admin all match. */
export function verifyClaim(
  token: string | undefined | null,
  secret: string,
  realAuthUserId: string,
  nowSeconds: number = Math.floor(Date.now() / 1000),
): ImpersonationClaim | null {
  if (!token || !secret) return null;
  const [body, mac] = token.split('.');
  if (!body || !mac) return null;
  const expected = createHmac('sha256', key(secret)).update(body).digest();
  const given = Buffer.from(mac, 'base64url');
  if (given.length !== expected.length || !timingSafeEqual(given, expected)) return null;
  let claim: ImpersonationClaim;
  try {
    claim = JSON.parse(Buffer.from(body, 'base64url').toString('utf8')) as ImpersonationClaim;
  } catch {
    return null;
  }
  if (typeof claim.exp !== 'number' || claim.exp <= nowSeconds) return null;
  if (claim.adminAuthUserId !== realAuthUserId) return null;
  if (typeof claim.targetEmployeeId !== 'string' || !claim.targetEmployeeId) return null;
  return claim;
}

type Person = { id: string; isAdmin: boolean; disabledAt: Date | string | null };

/**
 * Who the request acts as. Impersonation applies only when the real user is
 * an active admin and the target is a different, active employee; the
 * effective identity is then the target row unchanged (its own isAdmin), so
 * it can never hold more than the target holds.
 */
export function resolveEffective<T extends Person>(real: T, target: T | null): {
  effective: T;
  impersonating: boolean;
} {
  if (!real.isAdmin || real.disabledAt) return { effective: real, impersonating: false };
  if (!target || target.disabledAt || target.id === real.id) {
    return { effective: real, impersonating: false };
  }
  return { effective: target, impersonating: true };
}

// Asking a question is allowed while viewing as someone (owner decision
// 2026-12-14): POST /answer changes no business data; it only records the
// answer trace under the viewed employee, and the start/stop audit shows who
// was really asking.
const READ_ONLY_POSTS = new Set(['answer']);

/** While viewing as someone, only reads and questions reach the brain. */
export function brainCallAllowedWhileImpersonating(method: string, path: string[]): boolean {
  const verb = method.toUpperCase();
  if (verb === 'GET' || verb === 'HEAD') return true;
  return verb === 'POST' && READ_ONLY_POSTS.has(path.join('/'));
}
