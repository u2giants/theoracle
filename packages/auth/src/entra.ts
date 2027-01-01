import { createHash, createPublicKey, randomBytes, verify } from 'node:crypto';
import type { JsonWebKey } from 'node:crypto';
import type { Employee } from '@oracle/db/schema';
import {
  FLOW_COOKIE, FLOW_SECONDS, SESSION_COOKIE, SESSION_SECONDS,
  jsonObject, readCookie, signCookie, uuid,
} from './session';

type EntraConfig = {
  tenantId: string;
  clientId: string;
  clientSecret: string;
  redirectUri: string;
  allowedDomain: string;
  sessionSecret: string;
};

class EntraError extends Error {
  readonly status: 400 | 403 | 502;

  constructor(status: 400 | 403 | 502) {
    super('Microsoft sign-in failed');
    this.status = status;
  }
}

export function getEntraConfig(): EntraConfig {
  const tenantId = process.env.ENTRA_TENANT_ID?.toLowerCase();
  const clientId = process.env.ENTRA_CLIENT_ID;
  const clientSecret = process.env.ENTRA_CLIENT_SECRET;
  const sessionSecret = process.env.AUTH_SESSION_SECRET;
  const redirectUri = process.env.ENTRA_REDIRECT_URI;
  const allowedDomain = (process.env.ENTRA_ALLOWED_DOMAIN || 'popcre.com').toLowerCase();
  if (!uuid(tenantId) || !uuid(clientId) || !clientSecret || !sessionSecret || !redirectUri ||
      Buffer.byteLength(sessionSecret) < 32 || !/^[a-z0-9.-]+$/.test(allowedDomain)) {
    throw new Error('Invalid Entra sign-in configuration');
  }
  const redirect = new URL(redirectUri);
  const local = redirect.protocol === 'http:' && redirect.hostname === 'localhost' &&
    process.env.NODE_ENV !== 'production';
  if ((redirect.protocol !== 'https:' && !local) || redirect.pathname !== '/auth/callback' ||
      redirect.search || redirect.hash || redirect.username || redirect.password) {
    throw new Error('Invalid ENTRA_REDIRECT_URI');
  }
  return { tenantId, clientId, clientSecret, sessionSecret, redirectUri, allowedDomain };
}

function authority(config: EntraConfig) {
  return 'https://login.microsoftonline.com/' + config.tenantId;
}

export function startEntraLogin(config: EntraConfig, next: string | null) {
  const state = randomBytes(32).toString('base64url');
  const nonce = randomBytes(32).toString('base64url');
  const verifier = randomBytes(32).toString('base64url');
  const exp = Math.floor(Date.now() / 1000) + FLOW_SECONDS;
  const url = new URL(authority(config) + '/oauth2/v2.0/authorize');
  url.search = new URLSearchParams({
    response_type: 'code',
    client_id: config.clientId,
    redirect_uri: config.redirectUri,
    scope: 'openid profile email',
    state,
    nonce,
    code_challenge: createHash('sha256').update(verifier).digest('base64url'),
    code_challenge_method: 'S256',
    response_mode: 'query',
  }).toString();
  return { url, cookie: signCookie(FLOW_COOKIE, { verifier, state, nonce, exp, next }, config.sessionSecret) };
}

type SigningJwk = JsonWebKey & { kid?: string; alg?: string; use?: string; issuer?: string };
type JwksFetcher = (url: string) => Promise<SigningJwk[]>;

async function fetchJson(url: string, request: typeof fetch, init?: RequestInit) {
  const response = await request(url, {
    ...init, cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) throw new EntraError(502);
  return jsonObject(await response.json());
}

export async function verifyEntraIdToken(
  token: string, config: EntraConfig, nonce: string, getKeys: JwksFetcher,
) {
  const parts = token.split('.');
  if (parts.length !== 3 || parts.some((part) => !/^[\w-]+$/.test(part))) {
    throw new EntraError(403);
  }
  const [header, payload, signature] = parts as [string, string, string];
  let params: Record<string, unknown>;
  let claims: Record<string, unknown>;
  try {
    params = jsonObject(JSON.parse(Buffer.from(header, 'base64url').toString()));
    claims = jsonObject(JSON.parse(Buffer.from(payload, 'base64url').toString()));
  } catch {
    throw new EntraError(403);
  }
  if (params.alg !== 'RS256' || typeof params.kid !== 'string' || params.crit !== undefined) {
    throw new EntraError(403);
  }
  const issuer = authority(config) + '/v2.0';
  const keys = await getKeys(authority(config) + '/discovery/v2.0/keys');
  const key = keys.find((candidate) =>
    candidate.kid === params.kid && candidate.kty === 'RSA' &&
    (!candidate.use || candidate.use === 'sig') && (!candidate.alg || candidate.alg === 'RS256') &&
    (!candidate.issuer || candidate.issuer.replace('{tenantid}', config.tenantId) === issuer),
  );
  if (!key || !verify('RSA-SHA256', Buffer.from(header + '.' + payload),
      createPublicKey({ key, format: 'jwk' }), Buffer.from(signature, 'base64url'))) {
    throw new EntraError(403);
  }
  const now = Math.floor(Date.now() / 1000);
  const email = typeof claims.email === 'string' ? claims.email.trim().toLowerCase() : '';
  if (claims.iss !== issuer || claims.aud !== config.clientId || claims.tid !== config.tenantId ||
      claims.nonce !== nonce || !Number.isSafeInteger(claims.exp) || Number(claims.exp) <= now ||
      (claims.nbf !== undefined && (!Number.isSafeInteger(claims.nbf) || Number(claims.nbf) > now)) ||
      !uuid(claims.oid) || (claims.acct !== 0 && claims.acct !== '0') ||
      email.length > 320 || !/^[^@\s]+@[^@\s]+$/.test(email) ||
      email.split('@')[1] !== config.allowedDomain) {
    throw new EntraError(403);
  }
  return { oid: claims.oid.toLowerCase(), email, expiresAt: Number(claims.exp) };
}

async function entraApi(path: string, init?: RequestInit, query?: URLSearchParams) {
  const base = process.env.BRAIN_BASE_URL;
  const token = process.env.BRAIN_SHARED_TOKEN;
  if (!base || !token) throw new EntraError(502);
  const url = new URL(base);
  const local = process.env.NODE_ENV !== 'production' && url.protocol === 'http:' &&
    (url.hostname === 'localhost' || url.hostname === '127.0.0.1');
  if ((url.protocol !== 'https:' && !local) || url.username || url.password ||
      url.search || url.hash) throw new EntraError(502);
  url.pathname = url.pathname.replace(/\/+$/, '') + '/internal/auth/entra/' + path;
  if (query) url.search = query.toString();
  const response = await fetch(url.toString(), {
    ...init,
    headers: { 'x-brain-token': token, ...init?.headers },
    cache: 'no-store',
    redirect: 'error',
    signal: AbortSignal.timeout(10_000),
  });
  if (response.status === 403) return null;
  if (!response.ok) throw new EntraError(502);
  return jsonObject(await response.json());
}

export async function linkEntraEmployee({ oid }: { oid: string }) {
  const result = await entraApi('link', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ oid }),
  });
  if (!result) return null;
  if (!uuid(result.id)) throw new EntraError(502);
  return result.id;
}

function employeeDate(value: unknown): Date {
  if (typeof value !== 'string') throw new EntraError(502);
  const date = new Date(/(Z|[+-]\d\d:\d\d)$/.test(value) ? value : value + 'Z');
  if (!Number.isFinite(date.getTime())) throw new EntraError(502);
  return date;
}

export async function lookupEntraEmployee(employeeId: string, oid: string) {
  if (!uuid(employeeId) || !uuid(oid)) return null;
  const result = await entraApi('employee/' + employeeId, undefined, new URLSearchParams({ oid }));
  if (!result) return null;
  const { id, authUserId, email, name, role, department, departments, isAdmin, locale,
    disabledAt, lastLoginAt, createdAt } = result;
  if (id !== employeeId || !uuid(authUserId) || typeof email !== 'string' ||
      typeof name !== 'string' || typeof role !== 'string' ||
      (department !== null && typeof department !== 'string') ||
      !Array.isArray(departments) || !departments.every((value) => typeof value === 'string') ||
      typeof isAdmin !== 'boolean' || typeof locale !== 'string' || disabledAt !== null) {
    throw new EntraError(502);
  }
  const employee: Employee = {
    id: employeeId, email, name, role, department, departments, isAdmin, locale, disabledAt,
    lastLoginAt: lastLoginAt === null ? null : employeeDate(lastLoginAt),
    createdAt: employeeDate(createdAt),
  };
  return { employee, authUserId };
}

type EntraLinker = (identity: { oid: string }) => Promise<string | null>;

export async function finishEntraLogin(
  config: EntraConfig,
  params: URLSearchParams,
  flowCookie: string | undefined,
  link: EntraLinker,
  request = fetch,
) {
  try {
    const flow = readCookie(FLOW_COOKIE, flowCookie, config.sessionSecret);
    const code = params.get('code');
    if (!flow || !code || params.has('error') || params.getAll('state').length !== 1 ||
        params.getAll('code').length !== 1 || params.get('state') !== flow.state ||
        typeof flow.verifier !== 'string' || typeof flow.nonce !== 'string' ||
        typeof flow.exp !== 'number' || flow.exp <= Math.floor(Date.now() / 1000)) {
      throw new EntraError(400);
    }
    const response = await fetchJson(authority(config) + '/oauth2/v2.0/token', request, {
      method: 'POST',
      body: new URLSearchParams({
        grant_type: 'authorization_code', code, client_id: config.clientId,
        client_secret: config.clientSecret, redirect_uri: config.redirectUri,
        code_verifier: flow.verifier,
      }),
    });
    if (typeof response.id_token !== 'string') throw new EntraError(502);
    const identity = await verifyEntraIdToken(response.id_token, config, flow.nonce, async (url) => {
      const jwks = await fetchJson(url, request);
      if (!Array.isArray(jwks.keys)) throw new EntraError(502);
      return jwks.keys.map(jsonObject) as SigningJwk[];
    });
    const employeeId = await link(identity);
    if (!employeeId) throw new EntraError(403);
    const iat = Math.floor(Date.now() / 1000);
    const exp = Math.min(iat + SESSION_SECONDS, identity.expiresAt);
    if (exp <= iat) throw new EntraError(403);
    const cookie = signCookie(SESSION_COOKIE, {
      employeeId, email: identity.email, oid: identity.oid,
      tenantId: config.tenantId, iat, exp,
    }, config.sessionSecret);
    return { ok: true as const, cookie, maxAge: exp - iat,
      next: typeof flow.next === 'string' ? flow.next : null };
  } catch (error) {
    return { ok: false as const, status: error instanceof EntraError ? error.status : 502 as const };
  }
}
