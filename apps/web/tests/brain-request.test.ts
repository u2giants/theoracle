import assert from 'node:assert/strict';
import { afterEach, mock, test } from 'node:test';
import { brainRequest } from '../lib/brain-request.ts';

type Call = { url: string; init: RequestInit };

function reply(body: string, status = 200): Call[] {
  const calls: Call[] = [];
  mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    return new Response(body, { status });
  });
  return calls;
}

afterEach(() => mock.restoreAll());

test('prefers detail over error', async () => {
  reply(JSON.stringify({ detail: 'the real reason', error: 'generic' }), 409);
  await assert.rejects(brainRequest('sources'), { message: 'the real reason' });
});

test('uses error when there is no detail', async () => {
  reply(JSON.stringify({ error: 'brain unreachable' }), 502);
  await assert.rejects(brainRequest('sources'), { message: 'brain unreachable' });
});

test('a rejected field shows its message, not an object', async () => {
  reply(JSON.stringify({ detail: [{ loc: ['body', 'name'], msg: 'Field required' }] }), 422);
  await assert.rejects(brainRequest('functions', { method: 'POST', json: {} }), {
    message: 'Field required',
  });
});

test('falls back to status number', async () => {
  reply('{}', 500);
  await assert.rejects(brainRequest('sources'), { message: 'request failed (500)' });
});

test('reply that is not JSON still gives a message', async () => {
  reply('<html>Bad gateway</html>', 502);
  await assert.rejects(brainRequest('sources'), { message: 'request failed (502)' });
});

test('upload sets no content type', async () => {
  const calls = reply('{"duplicate":false}');
  const form = new FormData();
  form.append('file', new Blob(['hello']), 'example.txt');
  assert.deepEqual(await brainRequest('sources', { method: 'POST', form }), { duplicate: false });
  assert.equal(calls[0].init.headers, undefined);
  assert.equal(calls[0].init.body, form);
});

test('path is not doubled when it starts with a slash', async () => {
  const calls = reply('{}');
  await brainRequest('/sources/health');
  assert.equal(calls[0].url, '/api/brain/sources/health');
  assert.equal(calls[0].init.cache, 'no-store');
});

test('sends JSON with its content type', async () => {
  const calls = reply('{}');
  await brainRequest('functions/1', { method: 'PATCH', json: { sort: 2 } });
  assert.equal(calls[0].init.method, 'PATCH');
  assert.deepEqual(calls[0].init.headers, { 'content-type': 'application/json' });
  assert.equal(calls[0].init.body, '{"sort":2}');
});

test('forwards AbortSignal to fetch and preserves AbortError', async () => {
  const controller = new AbortController();
  const calls: Call[] = [];
  mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    if (init.signal?.aborted) {
      throw new DOMException('The operation was aborted.', 'AbortError');
    }
    return new Response('{"entities":[]}', { status: 200 });
  });

  await brainRequest('search?q=abc&scope=entities', { signal: controller.signal });
  assert.equal(calls[0].init.signal, controller.signal);

  controller.abort();
  await assert.rejects(
    brainRequest('search?q=abcd&scope=entities', { signal: controller.signal }),
    (err: unknown) => err instanceof Error && err.name === 'AbortError',
  );
});
