import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import { dispatchOpsMcp, opsTools } from '../lib/mcp/ops.ts';

registerHooks({
  resolve(specifier, context, next) {
    if (specifier === 'next/server') return next('next/server.js', context);
    if (specifier === '@/lib/mcp/ops') return next(new URL('../lib/mcp/ops.ts', import.meta.url).href, context);
    return next(specifier, context);
  },
});

const { NextRequest } = await import('next/server');
const { GET, POST } = await import('../app/api/mcp/[transport]/route.ts');

test('public MCP forwards the entire question and preserves protocol errors and transport statuses', async (t) => {
  const origin = 'https://oracle.example.test/api/mcp/';
  const question = 'x'.repeat(2_000) + ' The text past the old cutoff.';
  const args = { question, valid_as_of: '2026-12-10T12:00:00Z', known_as_of: '2026-12-15T12:00:00Z' };
  const request = { jsonrpc: '2.0', id: 1, method: 'tools/call', params: {
    name: 'invoke_tool', arguments: { name: 'search_business_knowledge', arguments: args },
  } };
  const body = JSON.stringify(request);
  const ctx = (transport = 'mcp') => ({ params: Promise.resolve({ transport }) });
  const savedBase = process.env.BRAIN_BASE_URL;
  process.env.BRAIN_BASE_URL = 'https://brain.example.test/';
  t.after(() => {
    if (savedBase === undefined) delete process.env.BRAIN_BASE_URL;
    else process.env.BRAIN_BASE_URL = savedBase;
  });

  const forwarded = t.mock.method(globalThis, 'fetch', async (_url: string, init?: RequestInit) => {
    assert.equal(_url, 'https://brain.example.test/mcp');
    const headers = new Headers(init?.headers);
    assert.equal(headers.get('x-user-id'), null);
    assert.equal(headers.get('x-brain-token'), null);
    if (!headers.has('authorization')) return Response.json({ detail: 'Unauthorized' }, {
      status: 401, headers: { 'www-authenticate': 'Bearer' },
    });
    assert.equal(headers.get('authorization'), 'Bearer fixture-token');
    assert.equal(init?.body, body);
    return Response.json({ jsonrpc: '2.0', id: 1, error: { code: -32002, message: 'question exceeds 2000 characters' } });
  });

  assert.equal((await GET(new NextRequest(origin + 'legacy'), ctx('legacy'))).status, 404);
  assert.equal(forwarded.mock.callCount(), 0);
  const unauthorized = await GET(new NextRequest(origin + 'mcp', {
    headers: { 'x-brain-token': 'untrusted', 'x-user-id': 'untrusted' },
  }), ctx());
  assert.equal(unauthorized.status, 401);
  assert.equal(unauthorized.headers.get('www-authenticate'), 'Bearer');

  const result = await POST(new NextRequest(origin + 'mcp', {
    method: 'POST', headers: { authorization: 'Bearer fixture-token' }, body,
  }), ctx());
  assert.equal((await result.json()).error.code, -32002);
  assert.equal(forwarded.mock.callCount(), 2);

  const tools = opsTools({ answer: (value) => value, followWork: (code) => code, patterns: () => null });
  assert.deepEqual(tools.search_business_knowledge(args), args);
  const batch = JSON.stringify([request, { jsonrpc: '2.0', id: 2, method: 'tools/list' }]);
  await dispatchOpsMcp(batch, async (value) => {
    assert.equal(value, batch);
    return Response.json([]);
  });
});
