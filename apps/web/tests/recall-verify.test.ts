// Recorder messages count only when they are fresh (#2085). The secret is made up here.
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { test } from 'node:test';
import { verifyRecallRequest } from '../lib/recall.ts';

const key = crypto.randomBytes(32);
const secret = `whsec_${key.toString('base64')}`;
const payload = '{"event":"transcript.done"}';
const now = () => Math.floor(Date.now() / 1000);

function signed(timestamp: string, prefix = 'webhook'): Headers {
  const signature = crypto
    .createHmac('sha256', key)
    .update(`msg_test.${timestamp}.${payload}`)
    .digest('base64');
  return new Headers({
    [`${prefix}-id`]: 'msg_test',
    [`${prefix}-timestamp`]: timestamp,
    [`${prefix}-signature`]: `v1,${signature}`,
  });
}

const verify = (headers: Headers) => verifyRecallRequest({ secret, headers, payload });

test('recall accepts a fresh message', () => {
  for (const prefix of ['webhook', 'svix']) {
    verify(signed(String(now()), prefix));
    verify(signed(String(now() - 290), prefix));
    verify(signed(String(now() + 290), prefix));
  }
});

test('recall refuses an old message', () => {
  for (const prefix of ['webhook', 'svix']) {
    assert.throws(() => verify(signed(String(now() - 3600), prefix)), /too old/);
    assert.throws(() => verify(signed(String(now() - 310), prefix)), /too old/);
  }
});

test('recall refuses a future message', () => {
  assert.throws(() => verify(signed(String(now() + 3600))), /too old/);
});

test('recall refuses a bad timestamp', () => {
  for (const bad of ['soon', '', '-1', `${now()}.5`, '1e9', '0x10', `${now()}000`]) {
    assert.throws(() => verify(signed(bad)), /bad timestamp|Missing/);
  }
});

test('recall refuses a changed timestamp', () => {
  const headers = signed(String(now() - 3600));
  headers.set('webhook-timestamp', String(now()));
  assert.throws(() => verify(headers), /No matching/);
});
