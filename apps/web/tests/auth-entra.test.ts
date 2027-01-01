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
const stubs: Record<string, string> = {
  '@oracle/db/client': `
    export const getPooledDb = () => { throw new Error('Unexpected web database access'); };
    export const getDirectDb = getPooledDb;
  `,
  '@/lib/supabase/server': `
    export const getServerSupabase = () => { throw new Error('Unexpected Supabase access'); };
    export const getServiceRoleSupabase = getServerSupabase;
  `,
  'server-only': '',
  'next/cache': 'export const revalidatePath = () => {};',
  'next/navigation': 'export const redirect = (to) => { throw new Error("REDIRECT " + to); };',
  'next/headers': `
    export const headers = async () => globalThis.__entraTestRequest.headers;
    export const cookies = async () => ({
      get: (name) => globalThis.__entraTestRequest.cookies.get(name),
      getAll: () => [...globalThis.__entraTestRequest.cookies.values()],
    });
  `,
};
const request = {
  headers: new Headers(),
  cookies: new Map<string, { name: string; value: string }>(),
};
Object.assign(globalThis, { __entraTestRequest: request });
registerHooks({
  resolve(specifier, context, next) {
    if (Object.hasOwn(stubs, specifier)) return { url: 'oracle-test:' + specifier, shortCircuit: true };
    if (specifier === 'next/server') {
      return next(specifier + '.js', context);
    }
    if (specifier.startsWith('@/')) return next(new URL(specifier.slice(2) + '.ts', webRoot).href, context);
    if (/^\.\.?\//.test(specifier) && context.parentURL?.startsWith('file:')) {
      const url = new URL(specifier + '.ts', context.parentURL);
      if (existsSync(fileURLToPath(url))) return next(url.href, context);
      const indexUrl = new URL(specifier.replace(/\/$/, '') + '/index.ts', context.parentURL);
      if (existsSync(fileURLToPath(indexUrl))) return next(indexUrl.href, context);
    }
    return next(specifier, context);
  },
  load(url, context, next) {
    if (!url.startsWith('oracle-test:')) return next(url, context);
    return { format: 'module', shortCircuit: true, source: stubs[url.slice('oracle-test:'.length)] };
  },
});

const { createAuthClient, getEntraConfig, resolveCurrentSession, startEntraLogin } =
  await import('@oracle/auth/server');
const { verifyEntraIdToken } = await import('../../../packages/auth/src/entra.ts');
const { readCookie, readSession, FLOW_COOKIE, SESSION_COOKIE } = await import('../../../packages/auth/src/session.ts');
const { GET: callback } = await import('../app/auth/callback/route.ts');
const { GET: startLogin } = await import('../app/auth/entra/route.ts');
const { POST: signOut } = await import('../app/auth/signout/route.ts');
const { NextRequest } = await import('next/server');
const { brainPathAllowed } = await import('../lib/brain-proxy-policy.ts');
const { auditImpersonation, authUserIdForEmployee, employeeById, getViewContext, impersonationSecret } =
  await import('../lib/auth-guard.ts');
const { POST: startViewAs } = await import('../app/impersonate/start/route.ts');
const { POST: stopViewAs } = await import('../app/impersonate/stop/route.ts');
const { GET: proxyGet, POST: proxyPost } = await import('../app/api/brain/[...path]/route.ts');
const { IMPERSONATION_COOKIE } = await import('../lib/impersonation-core.ts');
const { VIEW_AS_HEADER } = await import('../lib/view-as-session.ts');
const { listEntraViewAsEmployees, getEntraEmployeeRoster } = await import('../lib/entra-brain-client.ts');
const { addEmployee, updateEmployeeAccess, updateEmployeeDepartments, updateEmployeeLocale } =
  await import('../app/admin/employees/_actions.ts');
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
  handleBrainRequest?: (url: URL, init: RequestInit) => Response,
  linkFailure?: number,
) {
  for (const [key, value] of Object.entries({
    ...Object.fromEntries(Object.keys(process.env)
      .filter((key) => key.includes('SUPABASE_')).map((key) => [key, undefined])),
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
      assert.equal(Object.keys(process.env).some((key) => key.includes('SUPABASE_')), false);
      const headers = new Headers(init?.headers);
      assert.equal(headers.get('x-brain-token'), brainToken);
      const sessionPath = '/internal/auth/entra/employee/' + roster.employee.id;
      if (handleBrainRequest && target.pathname !== sessionPath &&
          target.pathname !== '/internal/auth/entra/link') {
        return handleBrainRequest(target, init ?? {});
      }
      assert.equal(headers.has('x-user-id'), false);
      assert.equal(init?.redirect, 'error');
      assert.equal(init?.cache, 'no-store');
      roster.lookups++;
      if (target.pathname === '/internal/auth/entra/link') {
        assert.equal(init?.method, 'POST');
        assert.deepEqual(JSON.parse(String(init?.body)), { oid });
        if (!roster.listed || roster.employee.disabledAt) return new Response(null, { status: 403 });
        if (linkFailure) return Response.json({ detail: "Fixture link failure." }, { status: linkFailure });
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

test('the employee proxy rejects the entire internal namespace', () => {
  assert.equal(brainPathAllowed(['internal', 'auth', 'entra', 'link']), false);
  assert.equal(brainPathAllowed(['InTeRnAl', 'auth', 'entra', 'link']), false);
});

test('Entra View as and employee admin actions use oracle-api without database or Supabase settings', async (t) => {
  const prefix = '/internal/auth/entra/';
  const audit: object[] = [];
  const writes: object[] = [];
  const target = {
    ...roster.employee,
    id: randomUUID(),
    authUserId: randomUUID() as string | null,
    lastLoginAt: '2026-01-02T00:00:00',
  };
  const targetAuthUserId = target.authUserId;
  const departmentOptions = [{ id: 'design', displayLabel: 'Design' }];
  const { session } = await useEntra(t, {}, true, (url, init) => {
    const headers = new Headers(init.headers);
    if (url.pathname === '/graph/nodes') {
      assert.equal(headers.get('x-viewing-as'), '1');
      assert.equal(headers.get('x-user-id'), targetAuthUserId);
      return Response.json([]);
    }
    assert.ok(url.pathname.startsWith(prefix));
    assert.equal(headers.has('x-user-id'), false);
    assert.equal(init.cache, 'no-store');
    assert.equal(init.redirect, 'error');
    const path = url.pathname.slice(prefix.length);
    if (path === 'employee-by-id/' + target.id) {
      return target.disabledAt ? new Response(null, { status: 403 }) : Response.json(target);
    }
    if (path === 'employee-by-id/' + roster.employee.id) {
      return Response.json({ ...roster.employee, authUserId: roster.identity.authUserId });
    }
    if (path === 'employees') {
      return url.searchParams.get('active') === 'true'
        ? Response.json({ employees: [{ id: target.id, hasLogin: true }] })
        : Response.json({ employees: [target], departmentOptions });
    }
    if (path === 'impersonation-audit') {
      assert.equal(init.method, 'POST');
      audit.push(JSON.parse(String(init.body)));
    } else {
      assert.ok(path.startsWith('admin/employees'));
      writes.push({ path, method: init.method, body: JSON.parse(String(init.body)) });
    }
    return new Response(null, { status: 204 });
  });
  assert.ok(session);
  const me = roster.employee.id;
  roster.employee.isAdmin = true;
  request.cookies.set(SESSION_COOKIE, session);
  t.after(() => {
    roster.employee.isAdmin = false;
    request.cookies.clear();
    request.headers.delete(VIEW_AS_HEADER);
  });

  assert.equal(impersonationSecret(), config.sessionSecret);
  assert.equal((await getViewContext())?.effective.id, me);
  assert.equal((await employeeById(target.id))?.lastLoginAt?.toISOString(), '2026-01-02T00:00:00.000Z');
  assert.equal(await authUserIdForEmployee(target.id), targetAuthUserId);
  assert.deepEqual(await listEntraViewAsEmployees(), [{ id: target.id, hasLogin: true }]);
  assert.deepEqual((await getEntraEmployeeRoster()).departmentOptions, departmentOptions);

  const makeForm = (values: Record<string, string>) => {
    const form = new FormData();
    for (const [key, value] of Object.entries(values)) form.set(key, value);
    return form;
  };
  const post = (path: string, form?: FormData) => new NextRequest(origin + path, {
    method: 'POST', body: form,
  });
  const start = (id: string) => startViewAs(post('/impersonate/start', makeForm({ employeeId: id })));
  assert.match(decodeURIComponent((await start(me)).headers.get('location')!), /already yourself/);
  target.disabledAt = new Date();
  assert.match(decodeURIComponent((await start(target.id)).headers.get('location')!), /not active/);
  target.disabledAt = null;
  target.authUserId = null;
  assert.match(decodeURIComponent((await start(target.id)).headers.get('location')!), /never signed in/);
  target.authUserId = targetAuthUserId;
  assert.deepEqual(audit, []);

  const result = await start(target.id);
  const preview = result.cookies.get(IMPERSONATION_COOKIE);
  assert.ok(preview?.httpOnly);
  request.cookies.set(IMPERSONATION_COOKIE, preview);
  const ctx = await getViewContext();
  assert.equal(ctx?.impersonating, true);
  assert.equal(ctx.real.id, me);
  assert.equal(ctx.effective.id, target.id);
  assert.equal(ctx.effectiveAuthUserId, targetAuthUserId);
  request.headers.set(VIEW_AS_HEADER, 'wrong');
  assert.equal(await getViewContext(), null);
  request.headers.set(VIEW_AS_HEADER, ctx.previewMarker!);

  const actionState = { ok: false };
  await assert.rejects(updateEmployeeAccess(actionState, makeForm({ employeeId: target.id, action: 'disable' })),
    /Read-only while viewing as another employee/);
  assert.equal((await proxyGet(new NextRequest(origin + '/api/brain/graph/nodes'), {
    params: Promise.resolve({ path: ['graph', 'nodes'] }),
  })).status, 200);
  assert.equal((await proxyPost(post('/api/brain/graph/nodes'), {
    params: Promise.resolve({ path: ['graph', 'nodes'] }),
  })).status, 403);
  assert.equal((await proxyPost(post('/api/brain/internal/auth/entra/link'), {
    params: Promise.resolve({ path: ['internal', 'auth', 'entra', 'link'] }),
  })).status, 404);
  assert.deepEqual(writes, []);
  assert.equal((await stopViewAs(post('/impersonate/stop'))).cookies.get(IMPERSONATION_COOKIE)?.maxAge, 0);
  assert.equal(await auditImpersonation(me, target.id, 'stop', '/test'), true);
  assert.deepEqual(audit, [
    { adminEmployeeId: me, targetEmployeeId: target.id, action: 'start', path: null },
    { adminEmployeeId: me, targetEmployeeId: target.id, action: 'blocked_write', path: 'admin action' },
    { adminEmployeeId: me, targetEmployeeId: target.id, action: 'blocked_write', path: 'POST /graph/nodes' },
    { adminEmployeeId: me, targetEmployeeId: target.id, action: 'stop', path: null },
    { adminEmployeeId: me, targetEmployeeId: target.id, action: 'stop', path: '/test' },
  ]);

  request.cookies.delete(IMPERSONATION_COOKIE);
  request.headers.delete(VIEW_AS_HEADER);
  const add = { name: 'Test New Employee', role: 'Employee', email: 'new@staff.example.test' };
  assert.deepEqual(await addEmployee(actionState, makeForm({ ...add, departmentIds: 'design' })), { ok: true });
  assert.deepEqual(await updateEmployeeDepartments(actionState,
    makeForm({ employeeId: target.id, departmentIds: 'design' })), { ok: true });
  assert.deepEqual(await updateEmployeeAccess(actionState,
    makeForm({ employeeId: target.id, action: 'disable' })), { ok: true });
  assert.deepEqual(await updateEmployeeLocale(actionState,
    makeForm({ employeeId: target.id, locale: 'zh-CN' })), { ok: true });
  const adminPath = `admin/employees/${target.id}`;
  assert.deepEqual(writes, [
    { path: 'admin/employees', method: 'POST', body: { ...add, departmentIds: ['design'], isAdmin: false } },
    { path: adminPath + '/departments', method: 'PATCH', body: { departmentIds: ['design'] } },
    { path: adminPath + '/access', method: 'PATCH', body: { action: 'disable' } },
    { path: adminPath + '/locale', method: 'PATCH', body: { locale: 'zh-CN' } },
  ]);

  roster.employee.disabledAt = new Date();
  t.after(() => { roster.employee.disabledAt = null; });
  assert.equal(await getViewContext(), null);
});

test('Entra start validates return_to and sign-out expires browser credentials', async (t) => {
  const { session } = await useEntra(t);
  assert.ok(session);
  const open = (target: string) => startLogin(new NextRequest(
    origin + '/auth/entra?' + new URLSearchParams({ return_to: target }),
  ));
  const target = '/map/ops?view=proof#results';
  const safe = open(target);
  const unsafe = open('//other.example.test');
  assert.equal(safe.status, 307);
  assert.equal(readCookie(FLOW_COOKIE, safe.cookies.get(FLOW_COOKIE)?.value, config.sessionSecret)?.next, target);
  assert.equal(readCookie(FLOW_COOKIE, unsafe.cookies.get(FLOW_COOKIE)?.value, config.sessionSecret)?.next, null);
  const logout = await signOut(new NextRequest(origin + '/auth/signout', {
    method: 'POST', headers: {
      cookie: SESSION_COOKIE + '=' + session.value + '; sb-example-auth-token.0=legacy; unrelated=keep',
    },
  }));
  assert.equal(logout.status, 303);
  assert.equal(logout.headers.get('location'), origin + '/');
  assert.equal(logout.headers.get('cache-control'), 'no-store');
  for (const name of [SESSION_COOKIE, FLOW_COOKIE, IMPERSONATION_COOKIE, 'sb-example-auth-token.0']) {
    assert.equal(logout.cookies.get(name)?.maxAge, 0);
  }
  assert.equal(logout.cookies.get('unrelated'), undefined);
});

test('an identity-link service failure clears the flow and returns a terminal error', async (t) => {
  const { result, session } = await useEntra(t, {}, true, undefined, 503);
  assert.ok(result.status >= 500);
  assert.equal(result.headers.get('location'), null);
  assert.equal(result.headers.get('cache-control'), 'no-store');
  assert.equal(result.cookies.get(FLOW_COOKIE)?.maxAge, 0);
  assert.equal(session, undefined);
  assert.equal(await result.text(), 'Microsoft sign-in failed.');
});
