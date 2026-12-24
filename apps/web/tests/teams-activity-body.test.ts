import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MAX_TEAMS_ACTIVITY_BYTES, readActivityBody } from '../lib/teams-activity-body.ts';

const post = (body: string, headers: Record<string, string> = {}) =>
  new Request('https://oracle.test/api/teams/bot/messages', { method: 'POST', body, headers });

test('an ordinary and a near-maximum Teams message are read unchanged', async () => {
  for (const text of ['hello 你好', 'x'.repeat(100 * 1024)]) {
    const result = await readActivityBody(post(JSON.stringify({ type: 'message', text })));
    assert.deepEqual(result, { ok: true, body: { type: 'message', text } });
  }
});

test('an oversized message is refused, with or without an honest length header', async () => {
  const huge = `{"entities":[${'1,'.repeat(MAX_TEAMS_ACTIVITY_BYTES / 2)}1]}`;
  assert.deepEqual(await readActivityBody(post(huge)), { ok: false, error: 'too_large', status: 413 });
  assert.deepEqual(
    await readActivityBody(post('{}', { 'content-length': String(5_000_000) })),
    { ok: false, error: 'too_large', status: 413 },
  );
});

test('broken JSON is still a bad request', async () => {
  assert.deepEqual(await readActivityBody(post('{')), { ok: false, error: 'bad_json', status: 400 });
});
