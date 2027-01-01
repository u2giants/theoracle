import assert from 'node:assert/strict';
import { createHash, generateKeyPairSync, randomBytes, randomUUID, sign } from 'node:crypto';
import { existsSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { test, type TestContext } from 'node:test';
import { fileURLToPath } from 'node:url';

const roster = {
  employee: {
    id: randomUUID(), disabledAt: null as Date | null,
    email: 'employee@staff.example.test', name: 'Test Employee', role: 'Design',
    department: null, departments: ['Design'], isAdmin: false, locale: 'en',
    createdAt: '2026-01-01T00:00:00', lastLoginAt: null,
  },
  identity: { id: randomUUID(), authUserId: randomUUID() },
  lookups: 0,
  updates: 0,
  listed: true,
};

const webRoot = new URL('../', import.meta.url);
const dbStub = 'oracle-test:db';
registerHooks({
  resolve(specifier, context, next) {
    if (specifier === '@oracle/db/client') return { url: dbStub, shortCircuit: true };
    if (specifier === 'next/server' || specifier === 'next/headers') {
      return next(specifier + '.js', context);
    }
    if (specifier.startsWith('@/')) return next(new URL(specifier.slice(2) + '.ts', webRoot).href, context);
    if (/^\.\.?\//.test(specifier) && context.parentURL?.startsWith('file:')) {
      const url = new URL(specifier + '.ts', context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
    }
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url !== dbStub) return next(url, context);
    return { format: 'module', shortCircuit: true, source: `
      export const getPooledDb = () => { throw new Error('Unexpected web database access'); };
    ` };
  },
});

const { createAuthClient, getEntraConfig, resolveCurrentSession, startEntraLogin } =
  await import('@oracle/auth/server');
const { verifyEntraIdToken } = await import('../../../packages/auth/src/entra.ts');
const { readSession, FLOW_COOKIE, SESSION_COOKIE } = await import('../../../packages/auth/src/session.ts');
const { GET: callback } = await import('../app/auth/callback/route.ts');
const { NextRequest } = await import('next/server');
const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const jwk = { ...publicKey.export({ format: 'jwk' }), kid: 'test-rsa', alg: 'RS256', use: 'sig' };
const origin = 'https://oracle.example.test';
const brainOrigin = 'https://oracle-api.example.test';
const brainToken = randomBytes(32).toString('hex');
const oid = randomUUID();
const config = {
  tenantId: randomUUID(),
  clientId: randomUUID(),
  clientSecret: randomBytes(32).toString('hex'),
  redirectUri: origin + '/auth/callback',
  allowedDomain: 'staff.example.test',
  sessionSecret: randomBytes(32).toString('base64url'),
};

function claims(nonce: string) {
  return {
    iss: 'https://login.microsoftonline.com/' + config.tenantId + '/v2.0',
    tid: config.tenantId,
    aud: config.clientId,
    exp: Math.floor(Date.now() / 1000) + 1000,
    nonce,
    acct: 0,
    oid,
    email: 'employee@staff.example.test',
  };
}

function token(payload: object) {
  const encode = (value: object) => Buffer.from(JSON.stringify(value)).toString('base64url');
  const data = encode({ alg: 'RS256', kid: jwk.kid }) + '.' + encode(payload);
  return data + '.' + sign('RSA-SHA256', Buffer.from(data), privateKey).toString('base64url');
}

test('RS256 token validates issuer, audience, tenant, nonce, lifetime and signature', async () => {
  const member = claims('nonce');
  const keys = async () => [jwk];
  assert.equal((await verifyEntraIdToken(token(member), config, 'nonce', keys)).oid, oid);
  for (const override of [
    { iss: 'https://example.test' }, { tid: randomUUID() }, { aud: randomUUID() },
    { nonce: 'different' }, { exp: 0 }, { nbf: member.exp }, { acct: undefined },
  ]) {
    await assert.rejects(verifyEntraIdToken(token({ ...member, ...override }), config, 'nonce', keys));
  }
  const [header, payload] = token(member).split('.');
  await assert.rejects(verifyEntraIdToken(
    header + '.' + payload + '.' + randomBytes(256).toString('base64url'), config, 'nonce', keys,
  ));
});

async function useEntra(
  t: TestContext,
  overrides: Partial<ReturnType<typeof claims>> = {},
  correctState = true,
) {
  for (const [key, value] of Object.entries({
    DATABASE_URL: undefined,
    DIRECT_URL: undefined,
    BRAIN_BASE_URL: brainOrigin,
    BRAIN_SHARED_TOKEN: brainToken,
    AUTH_PROVIDER: 'entra',
    ENTRA_TENANT_ID: config.tenantId,
    ENTRA_CLIENT_ID: config.clientId,
    ENTRA_CLIENT_SECRET: config.clientSecret,
    ENTRA_REDIRECT_URI: config.redirectUri,
    ENTRA_ALLOWED_DOMAIN: config.allowedDomain,
    AUTH_SESSION_SECRET: config.sessionSecret,
    NODE_ENV: 'production',
  })) {
    const before = process.env[key];
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
    t.after(() => {
      if (before === undefined) delete process.env[key];
      else process.env[key] = before;
    });
  }
  const flow = startEntraLogin(getEntraConfig(), '/map?view=proof');
  const state = flow.url.searchParams.get('state')!;
  const nonce = flow.url.searchParams.get('nonce')!;
  const signed = token({ ...claims(nonce), ...overrides });
  const fetchMock = t.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const target = new URL(url);
    if (target.origin === brainOrigin) {
      assert.equal(process.env.DATABASE_URL, undefined);
      assert.equal(process.env.DIRECT_URL, undefined);
      const headers = new Headers(init?.headers);
      assert.equal(headers.get('x-brain-token'), brainToken);
      assert.equal(headers.has('x-user-id'), false);
      assert.equal(init?.redirect, 'error');
      assert.equal(init?.cache, 'no-store');
      roster.lookups++;
      if (target.pathname === '/internal/auth/entra/link') {
        assert.equal(init?.method, 'POST');
        assert.deepEqual(JSON.parse(String(init?.body)), { oid });
        if (!roster.listed || roster.employee.disabledAt) return new Response(null, { status: 403 });
        roster.updates++;
        return Response.json({ id: roster.employee.id });
      }
      assert.equal(target.pathname, '/internal/auth/entra/employee/' + roster.employee.id);
      assert.equal(target.searchParams.get('oid'), oid);
      assert.equal(init?.method ?? 'GET', 'GET');
      if (!roster.listed || roster.employee.disabledAt) return new Response(null, { status: 403 });
      return Response.json({ ...roster.employee, authUserId: roster.identity.authUserId });
    }
    if (url.endsWith('/token')) {
      const body = init?.body as URLSearchParams;
      assert.equal(body.get('grant_type'), 'authorization_code');
      assert.equal(body.get('code'), 'authorization-code');
      assert.equal(flow.url.searchParams.get('code_challenge_method'), 'S256');
      assert.equal(flow.url.searchParams.get('code_challenge'),
        createHash('sha256').update(body.get('code_verifier')!).digest('base64url'));
      return Response.json({ id_token: signed });
    }
    assert.equal(url, 'https://login.microsoftonline.com/' + config.tenantId + '/discovery/v2.0/keys');
    return Response.json({ keys: [jwk] });
  });
  const url = config.redirectUri + '?' + new URLSearchParams({
    code: 'authorization-code', state: correctState ? state : 'incorrect',
  });
  const result = await callback(new NextRequest(url, {
    headers: { cookie: FLOW_COOKIE + '=' + flow.cookie },
  }));
  const session = result.cookies.get(SESSION_COOKIE);
  if (!correctState) assert.equal(fetchMock.mock.callCount(), 0);
  return { result, session };
}

test('callback and session hydrate through oracle-api without a web database URL', async (t) => {
  const { result, session } = await useEntra(t);
  assert.equal(result.status, 307);
  assert.equal(result.headers.get('location'), origin + '/map?view=proof');
  assert.ok(session?.httpOnly && session.secure);
  assert.equal(session.sameSite, 'lax');
  assert.equal(readSession(session.value, config.sessionSecret, config.tenantId)?.employeeId,
    roster.employee.id);
  assert.equal(readSession('x' + session.value, config.sessionSecret, config.tenantId), null);
  assert.equal(readSession(session.value, config.sessionSecret, randomUUID()), null);

  const cookies = {
    getAll: () => [{ name: SESSION_COOKIE, value: session.value }],
    setAll() {},
  };
  const guardClient = createAuthClient(cookies);
  assert.equal((await guardClient.auth.getUser()).data.user?.id, roster.identity.authUserId);
  const hydrated = await resolveCurrentSession(cookies);
  assert.ok(hydrated.ok && 'employee' in hydrated);
  assert.equal(hydrated.employee.name, roster.employee.name);
  assert.equal(hydrated.employee.createdAt.toISOString(), '2026-01-01T00:00:00.000Z');
  roster.employee.disabledAt = new Date();
  t.after(() => { roster.employee.disabledAt = null; });
  assert.equal((await guardClient.auth.getUser()).data.user, null);
});

test('test_disabled_and_guest_rejected', async (t) => {
  await t.test('disabled employee', async (sub) => {
    roster.employee.disabledAt = new Date();
    sub.after(() => { roster.employee.disabledAt = null; });
    const updates = roster.updates;
    const { result, session } = await useEntra(sub);
    assert.equal(result.status, 403);
    assert.equal(session, undefined);
    assert.equal(roster.updates, updates);
  });
  for (const [name, override] of [
    ['foreign-domain guest', { email: 'guest@external.example.test', acct: 1 }],
    ['member with foreign-domain email', { email: 'member@external.example.test' }],
    ['guest with company email', { acct: 1 }],
  ] as const) {
    await t.test(name, async (sub) => {
      const lookups = roster.lookups;
      const { result, session } = await useEntra(sub, override);
      assert.equal(result.status, 403);
      assert.equal(session, undefined);
      assert.equal(roster.lookups, lookups);
    });
  }
  await t.test('unlisted employee', async (sub) => {
    roster.listed = false;
    sub.after(() => { roster.listed = true; });
    const { result, session } = await useEntra(sub);
    assert.equal(result.status, 403);
    assert.equal(session, undefined);
  });
});

test('callback rejects a mismatched state before exchanging the code', async (t) => {
  const { result, session } = await useEntra(t, {}, false);
  assert.equal(result.status, 400);
  assert.equal(session, undefined);
});
