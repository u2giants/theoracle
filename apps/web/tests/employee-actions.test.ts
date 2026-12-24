// Every employee server action must refuse a signed-in non-admin before it
// touches the database. Runs the real actions and the real auth guard; only
// the session, the database client and Next's request helpers are stand-ins.
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { existsSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const state = { isAdmin: false, signedIn: true, writeDbOpened: 0 };
(globalThis as Record<string, unknown>).__employeeActionsTest = state;

const S = 'const s = globalThis.__employeeActionsTest;';
const stubs: Record<string, string> = {
  'next/cache': 'export const revalidatePath = () => {};',
  'next/navigation': 'export const redirect = (to) => { throw new Error(`REDIRECT ${to}`); };',
  'next/headers':
    'export const headers = async () => new Headers(); export const cookies = async () => ({ get: () => undefined });',
  '@/lib/supabase/server': `${S}
    export const getServerSupabase = async () => ({
      auth: { getUser: async () => ({ data: { user: s.signedIn ? { id: 'login-1' } : null } }) },
    });
    export const getServiceRoleSupabase = () => { throw new Error('service role used'); };`,
  '@oracle/db/client': `${S}
    export const getPooledDb = () => {
      const q = { from: () => q, innerJoin: () => q, where: () => q,
        limit: async () => [{ employee: { id: 'e1', isAdmin: s.isAdmin, disabledAt: null } }] };
      return { select: () => q };
    };
    export const getDirectDb = () => { s.writeDbOpened += 1; return {}; };`,
};

const webRoot = new URL('../', import.meta.url);
registerHooks({
  resolve(specifier, context, next) {
    if (specifier in stubs) return { url: `stub:${specifier}`, shortCircuit: true };
    if (specifier.startsWith('@/')) return next(new URL(`${specifier.slice(2)}.ts`, webRoot).href, context);
    // Workspace sources import siblings without a file extension.
    if (/^\.\.?\//.test(specifier) && context.parentURL?.startsWith('file:')) {
      for (const suffix of ['.ts', '/index.ts']) {
        const url = new URL(specifier + suffix, context.parentURL);
        if (existsSync(fileURLToPath(url))) return next(url.href, context);
      }
    }
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url.startsWith('stub:')) {
      return { format: 'module', source: stubs[url.slice(5)], shortCircuit: true };
    }
    return next(url, context);
  },
});

type Action = (prev: { ok: boolean }, form: FormData) => Promise<{ ok: boolean }>;
const actions = Object.entries(
  (await import('../app/admin/employees/_actions.ts')) as Record<string, unknown>,
).filter((entry): entry is [string, Action] => typeof entry[1] === 'function');

test('employee actions refuse non-admins', async () => {
  assert.ok(actions.length >= 5, 'expected the exported employee actions');
  for (const [name, action] of actions) {
    state.isAdmin = false;
    state.signedIn = true;
    await assert.rejects(action({ ok: false }, new FormData()), /REDIRECT \/map/, name);
    state.signedIn = false;
    await assert.rejects(action({ ok: false }, new FormData()), /REDIRECT \/$/, name);
  }
  assert.equal(state.writeDbOpened, 0);
});

test('employee actions let an admin through to validation', async () => {
  state.isAdmin = true;
  state.signedIn = true;
  for (const [name, action] of actions) {
    assert.equal((await action({ ok: false }, new FormData())).ok, false, name);
  }
  assert.equal(state.writeDbOpened, actions.length);
});
