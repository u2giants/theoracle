import { createHmac, timingSafeEqual } from 'node:crypto';

export const SESSION_COOKIE = 'oracle-entra-session';
export const FLOW_COOKIE = 'oracle-entra-flow';
export const SESSION_SECONDS = 8 * 60 * 60;
export const FLOW_SECONDS = 10 * 60;

export type EntraSession = {
  employeeId: string;
  email: string;
  oid: string;
  tenantId: string;
  iat: number;
  exp: number;
};

export function uuid(value: unknown): value is string {
  return typeof value === 'string' &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
}

export function authProvider(): 'supabase' | 'entra' {
  const value = process.env.AUTH_PROVIDER || 'supabase';
  if (value !== 'supabase' && value !== 'entra') throw new Error('Invalid AUTH_PROVIDER');
  return value;
}

export function cookieOptions(maxAge: number, path = '/') {
  return { httpOnly: true, secure: process.env.NODE_ENV === 'production',
    sameSite: 'lax' as const, path, maxAge };
}

function mac(purpose: string, payload: string, secret: string) {
  if (Buffer.byteLength(secret) < 32) throw new Error('AUTH_SESSION_SECRET requires at least 32 bytes');
  return createHmac('sha256', secret).update(purpose).update('.').update(payload).digest();
}

export function signCookie(purpose: string, value: object, secret: string): string {
  const payload = Buffer.from(JSON.stringify(value)).toString('base64url');
  return payload + '.' + mac(purpose, payload, secret).toString('base64url');
}

export function jsonObject(input: unknown): Record<string, unknown> {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    throw new Error('Invalid JSON object');
  }
  return input as Record<string, unknown>;
}

export function readCookie(purpose: string, value: string | undefined, secret: string) {
  if (!value || value.length > 4096) return null;
  const [payload = '', signature = '', extra] = value.split('.');
  if (extra !== undefined || !/^[\w-]+$/.test(payload) ||
      !/^[\w-]{43}$/.test(signature)) return null;
  const actual = Buffer.from(signature, 'base64url');
  if (actual.toString('base64url') !== signature ||
      !timingSafeEqual(actual, mac(purpose, payload, secret))) return null;
  try {
    return jsonObject(JSON.parse(Buffer.from(payload, 'base64url').toString('utf8')));
  } catch {
    return null;
  }
}

export function readSession(
  value: string | undefined, secret: string, tenantId: string | undefined,
  now = Math.floor(Date.now() / 1000),
): EntraSession | null {
  const claims = readCookie(SESSION_COOKIE, value, secret);
  if (!claims || !uuid(claims.employeeId) || !uuid(claims.oid) ||
      !uuid(tenantId) || claims.tenantId !== tenantId.toLowerCase() ||
      typeof claims.email !== 'string' || typeof claims.iat !== 'number' ||
      typeof claims.exp !== 'number' || !Number.isSafeInteger(claims.iat) ||
      !Number.isSafeInteger(claims.exp) || claims.iat > now || claims.exp <= now ||
      claims.exp - claims.iat > SESSION_SECONDS) return null;
  return { employeeId: claims.employeeId, email: claims.email, oid: claims.oid,
    tenantId: claims.tenantId as string, iat: claims.iat, exp: claims.exp };
}
